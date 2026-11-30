from datetime import datetime, timezone
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError
from supabase_auth.errors import AuthApiError

from app.core.config import settings
from app.core.exceptions import AppError, BadRequestError, ConflictError, NotFoundError, PermissionDeniedError
from app.schemas.models import TokenPayload, UserRole, WorkerStatus
from app.schemas.workers.models import WorkerContactMatch, WorkerCreate, WorkerImportRow, WorkerUpdate
from app.service.workers.service import WorkerService
from tests.unit.services.conftest import (
    make_assignment,
    make_department,
    make_department_role,
    make_subteam,
    make_worker,
)


def _token(role: UserRole = UserRole.HOD, email: str | None = "manager@example.com") -> TokenPayload:
    return TokenPayload(sub=str(uuid4()), role=role, email=email)


@pytest.fixture
def service(
    mock_worker_repo,
    mock_department_repo,
    mock_schedule_repo,
    mock_supabase_client,
    mock_department_role_repo,
    mock_subteam_repo,
):
    # No roles or subteams by default, so a file without those columns imports as it always did.
    mock_department_role_repo.get_by_department.return_value = []
    mock_subteam_repo.get_by_department.return_value = []
    return WorkerService(
        worker_repo=mock_worker_repo,
        department_repo=mock_department_repo,
        schedule_repo=mock_schedule_repo,
        client=mock_supabase_client,
        department_role_repo=mock_department_role_repo,
        subteam_repo=mock_subteam_repo,
    )


class TestGetWorker:
    def test_returns_worker_when_found(self, service, mock_worker_repo):
        worker = make_worker()
        mock_worker_repo.get_by_id.return_value = worker
        result = service.get_worker(worker.id)
        assert result == worker
        mock_worker_repo.get_by_id.assert_called_once_with(worker.id)

    def test_raises_when_not_found(self, service, mock_worker_repo):
        mock_worker_repo.get_by_id.return_value = None
        with pytest.raises(NotFoundError, match="not found"):
            service.get_worker(uuid4())


class TestCreateWorker:
    def test_creates_worker_successfully(self, service, mock_worker_repo):
        worker = make_worker()
        mock_worker_repo.get_by_email.return_value = None
        mock_worker_repo.get_by_phone.return_value = None
        mock_worker_repo.create.return_value = worker

        data = WorkerCreate(
            first_name="John",
            last_name="Doe",
            email="john.doe@example.com",
            phone="+14165550101",
        )
        result = service.create_worker(data)
        assert result == worker
        mock_worker_repo.create.assert_called_once()

    def test_raises_on_duplicate_email(self, service, mock_worker_repo):
        existing = make_worker(email="john.doe@example.com")
        mock_worker_repo.get_by_email.return_value = existing

        data = WorkerCreate(
            first_name="John",
            last_name="Doe",
            email="john.doe@example.com",
            phone="+14165550101",
        )
        with pytest.raises(ConflictError, match="already exists"):
            service.create_worker(data)
        mock_worker_repo.create.assert_not_called()

    def test_raises_on_duplicate_phone(self, service, mock_worker_repo):
        # Phone is the SMS reminder key, so it is checked even when the email is free. Regression
        # test: this branch used to be unreachable whenever an email was supplied.
        mock_worker_repo.get_by_email.return_value = None
        mock_worker_repo.get_by_phone.return_value = make_worker(phone="+14165550101")

        data = WorkerCreate(
            first_name="John",
            last_name="Doe",
            email="fresh@example.com",
            phone="+14165550101",
        )
        with pytest.raises(ConflictError, match="phone number"):
            service.create_worker(data)
        mock_worker_repo.create.assert_not_called()

    def test_normalizes_email_and_phone_before_saving(self, service, mock_worker_repo):
        mock_worker_repo.get_by_email.return_value = None
        mock_worker_repo.get_by_phone.return_value = None
        mock_worker_repo.create.return_value = make_worker()

        data = WorkerCreate(
            first_name="  John  ",
            last_name="Doe",
            email="John.Doe@Example.com",
            phone="(416) 555-0101",
        )
        service.create_worker(data)

        saved = mock_worker_repo.create.call_args.args[0]
        assert saved["email"] == "john.doe@example.com"
        assert saved["phone"] == "+14165550101"
        assert saved["first_name"] == "John"


class TestUpdateWorker:
    def test_updates_worker_successfully(self, service, mock_worker_repo):
        worker = make_worker()
        updated = make_worker(first_name="Jane")
        mock_worker_repo.get_by_id.return_value = worker
        mock_worker_repo.update.return_value = updated

        result = service.update_worker(worker.id, WorkerUpdate(first_name="Jane"))
        assert result.first_name == "Jane"

    def test_raises_when_worker_not_found(self, service, mock_worker_repo):
        mock_worker_repo.get_by_id.return_value = None
        with pytest.raises(NotFoundError, match="not found"):
            service.update_worker(uuid4(), WorkerUpdate(first_name="Jane"))

    def test_saving_a_phone_clears_a_text_block(self, service, mock_worker_repo):
        # How a head says "try them again": they fixed the number, or the person texted START.
        worker = make_worker(sms_blocked_at=datetime(2026, 10, 30, tzinfo=timezone.utc), sms_error_code=21610)
        mock_worker_repo.get_by_id.return_value = worker

        service.update_worker(worker.id, WorkerUpdate(phone="+14165550101"))

        fields = mock_worker_repo.update.call_args.args[1]
        assert fields["sms_blocked_at"] is None
        assert fields["sms_error_code"] is None

    def test_an_edit_without_a_phone_leaves_a_text_block_alone(self, service, mock_worker_repo):
        worker = make_worker(sms_blocked_at=datetime(2026, 10, 30, tzinfo=timezone.utc), sms_error_code=21610)
        mock_worker_repo.get_by_id.return_value = worker

        service.update_worker(worker.id, WorkerUpdate(first_name="Jane"))

        assert "sms_blocked_at" not in mock_worker_repo.update.call_args.args[1]

    def test_role_change_syncs_highest_role_to_auth(self, service, mock_worker_repo, mock_supabase_client):
        auth_user_id = uuid4()
        worker = make_worker(auth_user_id=auth_user_id)
        mock_worker_repo.get_by_id.return_value = worker
        # Worker ends up with both worker and admin roles; the JWT must reflect admin.
        mock_worker_repo.get_worker_roles.return_value = [UserRole.WORKER, UserRole.ADMIN]

        service.update_worker(worker.id, WorkerUpdate(roles=[UserRole.WORKER, UserRole.ADMIN]))

        mock_worker_repo.replace_worker_roles.assert_called_once_with(worker.id, [UserRole.WORKER, UserRole.ADMIN])
        mock_supabase_client.auth.admin.update_user_by_id.assert_called_once_with(
            str(auth_user_id), {"app_metadata": {"role": UserRole.ADMIN}}
        )

    def test_role_change_skips_auth_sync_without_account(self, service, mock_worker_repo, mock_supabase_client):
        worker = make_worker(auth_user_id=None)
        mock_worker_repo.get_by_id.return_value = worker
        mock_worker_repo.get_worker_roles.return_value = [UserRole.ADMIN]

        service.update_worker(worker.id, WorkerUpdate(roles=[UserRole.ADMIN]))

        mock_worker_repo.replace_worker_roles.assert_called_once()
        mock_supabase_client.auth.admin.update_user_by_id.assert_not_called()

    def test_demotion_syncs_new_highest_role(self, service, mock_worker_repo, mock_supabase_client):
        auth_user_id = uuid4()
        worker = make_worker(auth_user_id=auth_user_id)
        mock_worker_repo.get_by_id.return_value = worker
        # Admin removed; only worker remains.
        mock_worker_repo.get_worker_roles.return_value = [UserRole.WORKER]

        service.update_worker(worker.id, WorkerUpdate(roles=[UserRole.WORKER]))

        mock_supabase_client.auth.admin.update_user_by_id.assert_called_once_with(
            str(auth_user_id), {"app_metadata": {"role": UserRole.WORKER}}
        )

    def test_profile_only_update_does_not_sync_auth(self, service, mock_worker_repo, mock_supabase_client):
        worker = make_worker(auth_user_id=uuid4())
        mock_worker_repo.get_by_id.return_value = worker
        mock_worker_repo.update.return_value = make_worker(first_name="Jane")
        mock_worker_repo.get_worker_roles.return_value = [UserRole.WORKER]

        service.update_worker(worker.id, WorkerUpdate(first_name="Jane"))

        mock_worker_repo.replace_worker_roles.assert_not_called()
        mock_supabase_client.auth.admin.update_user_by_id.assert_not_called()


class TestDeactivateWorker:
    def test_deactivates_successfully(self, service, mock_worker_repo):
        worker = make_worker()
        deactivated = make_worker(is_active=False)
        mock_worker_repo.get_by_id.return_value = worker
        mock_worker_repo.update.return_value = deactivated

        result = service.deactivate_worker(worker.id)
        assert result.is_active is False

    def test_raises_when_not_found(self, service, mock_worker_repo):
        mock_worker_repo.get_by_id.return_value = None
        with pytest.raises(NotFoundError, match="not found"):
            service.deactivate_worker(uuid4())

    def test_bans_the_login_before_deactivating(self, service, mock_worker_repo, mock_supabase_client):
        auth_user_id = uuid4()
        worker = make_worker(auth_user_id=auth_user_id)
        mock_worker_repo.get_by_id.return_value = worker
        calls: list[str] = []
        mock_supabase_client.auth.admin.update_user_by_id.side_effect = lambda *a: calls.append("ban")
        mock_worker_repo.update.side_effect = lambda *a: calls.append("deactivate") or make_worker(is_active=False)

        service.deactivate_worker(worker.id)

        mock_supabase_client.auth.admin.update_user_by_id.assert_called_once_with(
            str(auth_user_id), {"ban_duration": "876000h"}
        )
        assert calls == ["ban", "deactivate"]

    def test_leaves_the_worker_active_when_the_ban_fails(self, service, mock_worker_repo, mock_supabase_client):
        # Showing somebody as deactivated who can still sign in is worse than a retry.
        mock_worker_repo.get_by_id.return_value = make_worker(auth_user_id=uuid4())
        mock_supabase_client.auth.admin.update_user_by_id.side_effect = AuthApiError(
            message="boom", status=500, code=None
        )

        with pytest.raises(AppError, match="revoke their login"):
            service.deactivate_worker(uuid4())
        mock_worker_repo.update.assert_not_called()

    def test_skips_the_ban_for_a_worker_with_no_login(self, service, mock_worker_repo, mock_supabase_client):
        mock_worker_repo.get_by_id.return_value = make_worker(auth_user_id=None)
        mock_worker_repo.update.return_value = make_worker(is_active=False)

        service.deactivate_worker(uuid4())

        mock_supabase_client.auth.admin.update_user_by_id.assert_not_called()


def _setup_deletable(mock_worker_repo, mock_department_repo, mock_schedule_repo, **worker_kwargs):
    """Configure mocks so delete_worker passes every guard, returning the worker."""
    worker = make_worker(is_active=False, **worker_kwargs)
    mock_worker_repo.get_by_id.return_value = worker
    mock_worker_repo.delete.return_value = True
    mock_schedule_repo.get_upcoming_assignments_for_worker.return_value = []
    mock_department_repo.get_departments_by_hod.return_value = []
    return worker


class TestDeleteWorker:
    def test_deletes_inactive_worker(self, service, mock_worker_repo, mock_department_repo, mock_schedule_repo):
        worker = _setup_deletable(mock_worker_repo, mock_department_repo, mock_schedule_repo)

        service.delete_worker(worker.id)

        mock_worker_repo.delete.assert_called_once_with(worker.id)

    def test_raises_when_not_found(self, service, mock_worker_repo):
        mock_worker_repo.get_by_id.return_value = None
        with pytest.raises(NotFoundError, match="not found"):
            service.delete_worker(uuid4())

    def test_rejects_active_worker(self, service, mock_worker_repo):
        worker = make_worker(is_active=True)
        mock_worker_repo.get_by_id.return_value = worker

        with pytest.raises(BadRequestError, match="Deactivate"):
            service.delete_worker(worker.id)
        mock_worker_repo.delete.assert_not_called()

    def test_rejects_worker_with_upcoming_assignments(
        self, service, mock_worker_repo, mock_department_repo, mock_schedule_repo
    ):
        worker = _setup_deletable(mock_worker_repo, mock_department_repo, mock_schedule_repo)
        mock_schedule_repo.get_upcoming_assignments_for_worker.return_value = [make_assignment(), make_assignment()]

        with pytest.raises(ConflictError, match="2 upcoming schedule assignments"):
            service.delete_worker(worker.id)
        mock_worker_repo.delete.assert_not_called()

    def test_pluralises_a_single_upcoming_assignment(
        self, service, mock_worker_repo, mock_department_repo, mock_schedule_repo
    ):
        worker = _setup_deletable(mock_worker_repo, mock_department_repo, mock_schedule_repo)
        mock_schedule_repo.get_upcoming_assignments_for_worker.return_value = [make_assignment()]

        with pytest.raises(ConflictError, match="1 upcoming schedule assignment\\."):
            service.delete_worker(worker.id)

    def test_rejects_department_head(self, service, mock_worker_repo, mock_department_repo, mock_schedule_repo):
        worker = _setup_deletable(mock_worker_repo, mock_department_repo, mock_schedule_repo)
        mock_department_repo.get_departments_by_hod.return_value = [make_department(name="Ushers")]

        with pytest.raises(ConflictError, match="head of Ushers"):
            service.delete_worker(worker.id)
        mock_worker_repo.delete.assert_not_called()

    def test_revokes_login_before_deleting_row(
        self, service, mock_worker_repo, mock_department_repo, mock_schedule_repo, mock_supabase_client
    ):
        auth_user_id = uuid4()
        worker = _setup_deletable(mock_worker_repo, mock_department_repo, mock_schedule_repo, auth_user_id=auth_user_id)

        service.delete_worker(worker.id)

        mock_supabase_client.auth.admin.delete_user.assert_called_once_with(str(auth_user_id))

    def test_skips_login_revocation_without_an_account(
        self, service, mock_worker_repo, mock_department_repo, mock_schedule_repo, mock_supabase_client
    ):
        worker = _setup_deletable(mock_worker_repo, mock_department_repo, mock_schedule_repo, auth_user_id=None)

        service.delete_worker(worker.id)

        mock_supabase_client.auth.admin.delete_user.assert_not_called()
        mock_worker_repo.delete.assert_called_once_with(worker.id)

    def test_does_not_delete_row_when_login_revocation_fails(
        self, service, mock_worker_repo, mock_department_repo, mock_schedule_repo, mock_supabase_client
    ):
        worker = _setup_deletable(mock_worker_repo, mock_department_repo, mock_schedule_repo, auth_user_id=uuid4())
        mock_supabase_client.auth.admin.delete_user.side_effect = AuthApiError("boom", 500, "500")

        with pytest.raises(AppError, match="revoke"):
            service.delete_worker(worker.id)
        mock_worker_repo.delete.assert_not_called()

    def test_raises_when_row_delete_reports_no_rows(
        self, service, mock_worker_repo, mock_department_repo, mock_schedule_repo
    ):
        worker = _setup_deletable(mock_worker_repo, mock_department_repo, mock_schedule_repo)
        mock_worker_repo.delete.return_value = False

        with pytest.raises(AppError, match="Failed to delete worker"):
            service.delete_worker(worker.id)


class TestUpdateWorkerAssistantHodDepartments:
    """Regression tests for the assistant_hod department diff in update_worker.

    The diff compares department IDs (UUIDs) returned by
    department_repo.get_assistant_hod_department_ids against the requested UUID list. A previous
    bug compared DepartmentResponse objects against UUIDs, which both raised TypeError (unhashable
    models) and never matched, so existing assignments were wrongly removed and re-added.
    """

    def test_assigns_new_departments_when_none_exist(self, service, mock_worker_repo, mock_department_repo):
        worker = make_worker()
        mock_worker_repo.get_by_id.return_value = worker
        mock_worker_repo.get_worker_roles.return_value = []
        mock_department_repo.get_assistant_hod_department_ids.return_value = []
        dept1, dept2 = uuid4(), uuid4()

        service.update_worker(worker.id, WorkerUpdate(assistant_hod_departments=[dept1, dept2]))

        assert mock_department_repo.assign_assistant_hod.call_count == 2
        mock_department_repo.assign_assistant_hod.assert_any_call(worker.id, dept1)
        mock_department_repo.assign_assistant_hod.assert_any_call(worker.id, dept2)
        mock_department_repo.remove_assistant_hod.assert_not_called()

    def test_removes_only_dropped_department(self, service, mock_worker_repo, mock_department_repo):
        worker = make_worker()
        mock_worker_repo.get_by_id.return_value = worker
        mock_worker_repo.get_worker_roles.return_value = []
        dept1, dept2, dept3 = uuid4(), uuid4(), uuid4()
        mock_department_repo.get_assistant_hod_department_ids.return_value = [dept1, dept2, dept3]

        # Keep dept1 and dept2, drop dept3
        service.update_worker(worker.id, WorkerUpdate(assistant_hod_departments=[dept1, dept2]))

        mock_department_repo.remove_assistant_hod.assert_called_once_with(worker.id, dept3)
        mock_department_repo.assign_assistant_hod.assert_not_called()

    def test_no_change_when_departments_identical(self, service, mock_worker_repo, mock_department_repo):
        worker = make_worker()
        mock_worker_repo.get_by_id.return_value = worker
        mock_worker_repo.get_worker_roles.return_value = []
        dept1, dept2 = uuid4(), uuid4()
        mock_department_repo.get_assistant_hod_department_ids.return_value = [dept1, dept2]

        service.update_worker(worker.id, WorkerUpdate(assistant_hod_departments=[dept1, dept2]))

        mock_department_repo.assign_assistant_hod.assert_not_called()
        mock_department_repo.remove_assistant_hod.assert_not_called()


class TestCanManageWorker:
    def test_true_when_managed_and_worker_departments_overlap(self, service, mock_department_repo):
        manager_id, worker_id = uuid4(), uuid4()
        hod_dept = make_department()
        shared_dept = make_department()
        mock_department_repo.get_departments_by_hod.return_value = [hod_dept]
        mock_department_repo.get_assistant_hod_department_ids.return_value = [shared_dept.id]
        mock_department_repo.get_departments_for_worker.return_value = [shared_dept]

        assert service.can_manage_worker(manager_id, worker_id) is True
        # The overlap is computed from IDs directly — no per-department re-fetch.
        mock_department_repo.get_by_id.assert_not_called()

    def test_false_when_no_overlap(self, service, mock_department_repo):
        manager_id, worker_id = uuid4(), uuid4()
        mock_department_repo.get_departments_by_hod.return_value = [make_department()]
        mock_department_repo.get_assistant_hod_department_ids.return_value = [uuid4()]
        mock_department_repo.get_departments_for_worker.return_value = [make_department()]

        assert service.can_manage_worker(manager_id, worker_id) is False

    def test_false_when_manager_has_no_departments(self, service, mock_department_repo):
        manager_id, worker_id = uuid4(), uuid4()
        mock_department_repo.get_departments_by_hod.return_value = []
        mock_department_repo.get_assistant_hod_department_ids.return_value = []

        assert service.can_manage_worker(manager_id, worker_id) is False
        mock_department_repo.get_departments_for_worker.assert_not_called()


class TestActorId:
    """Who to record as having done something: the caller's worker, or nobody for an admin."""

    def test_an_admin_is_recorded_as_nobody(self, service, mock_worker_repo):
        # An admin need not have a worker profile; resolving one would fail rather than help.
        assert service.actor_id(_token(role=UserRole.ADMIN)) is None
        mock_worker_repo.get_by_auth_user_id.assert_not_called()

    def test_a_head_is_recorded_as_their_worker(self, service, mock_worker_repo):
        worker = make_worker()
        mock_worker_repo.get_by_auth_user_id.return_value = worker

        assert service.actor_id(_token(role=UserRole.HOD)) == worker.id


class TestGetWorkerForToken:
    def test_returns_the_worker_linked_to_the_login(self, service, mock_worker_repo):
        worker = make_worker()
        mock_worker_repo.get_by_auth_user_id.return_value = worker
        token = _token()

        assert service.get_worker_for_token(token) == worker
        mock_worker_repo.get_by_auth_user_id.assert_called_once_with(UUID(token.sub))

    def test_does_not_match_on_email(self, service, mock_worker_repo):
        # A login registered under a worker's address, or a worker whose email a head edited,
        # must not become that worker: only the admin-written auth_user_id link counts.
        mock_worker_repo.get_by_auth_user_id.return_value = None
        mock_worker_repo.get_by_email.return_value = make_worker()

        with pytest.raises(NotFoundError):
            service.get_worker_for_token(_token())
        mock_worker_repo.get_by_email.assert_not_called()

    def test_does_not_need_an_email_on_the_token(self, service, mock_worker_repo):
        mock_worker_repo.get_by_auth_user_id.return_value = make_worker()
        service.get_worker_for_token(_token(email=None))  # no raise

    def test_raises_bad_request_for_a_subject_that_is_not_a_login_id(self, service):
        with pytest.raises(BadRequestError, match="Invalid user id"):
            service.get_worker_for_token(TokenPayload(sub="not-a-uuid", role=UserRole.HOD, email="x@example.com"))

    def test_raises_not_found_when_no_profile(self, service, mock_worker_repo):
        mock_worker_repo.get_by_auth_user_id.return_value = None
        with pytest.raises(NotFoundError, match="Worker profile not found"):
            service.get_worker_for_token(_token())

    def test_refuses_a_deactivated_worker(self, service, mock_worker_repo):
        # Their login is banned on deactivation, but a token issued before it lives out its hour.
        mock_worker_repo.get_by_auth_user_id.return_value = make_worker(is_active=False)
        with pytest.raises(PermissionDeniedError, match="deactivated"):
            service.get_worker_for_token(_token())


class TestGetManagedDepartmentIds:
    def test_unions_hod_and_assistant_hod_departments(self, service, mock_department_repo):
        hod_dept = make_department()
        assistant_dept_id = make_department().id
        mock_department_repo.get_departments_by_hod.return_value = [hod_dept]
        mock_department_repo.get_assistant_hod_department_ids.return_value = [assistant_dept_id]

        result = service.get_managed_department_ids(uuid4())
        assert result == {hod_dept.id, assistant_dept_id}


def _setup_can_manage(mock_worker_repo, mock_department_repo, *, overlap: bool):
    """Configure mocks so can_manage_worker resolves to the requested overlap result."""
    actor = make_worker()
    managed_dept = make_department()
    mock_worker_repo.get_by_auth_user_id.return_value = actor
    mock_department_repo.get_departments_by_hod.return_value = [managed_dept]
    mock_department_repo.get_assistant_hod_department_ids.return_value = []
    worker_dept = managed_dept if overlap else make_department()
    mock_department_repo.get_departments_for_worker.return_value = [worker_dept]
    return actor, managed_dept


class TestAuthorizeManageWorker:
    def test_admin_bypasses_lookup(self, service, mock_worker_repo):
        service.authorize_manage_worker(_token(role=UserRole.ADMIN), uuid4())
        mock_worker_repo.get_by_auth_user_id.assert_not_called()

    def test_allows_when_manager_oversees_worker(self, service, mock_worker_repo, mock_department_repo):
        _setup_can_manage(mock_worker_repo, mock_department_repo, overlap=True)
        service.authorize_manage_worker(_token(), uuid4())  # no raise

    def test_denies_when_not_manager(self, service, mock_worker_repo, mock_department_repo):
        _setup_can_manage(mock_worker_repo, mock_department_repo, overlap=False)
        with pytest.raises(PermissionDeniedError):
            service.authorize_manage_worker(_token(), uuid4())

    @pytest.mark.parametrize("held", [UserRole.ADMIN, UserRole.HOD])
    def test_protect_heads_refuses_a_head_acting_on_an_admin_or_hod(
        self, service, mock_worker_repo, mock_department_repo, held
    ):
        # Deactivate and delete pass protect_heads: sharing a department with the church admin
        # must not let its head remove them.
        _setup_can_manage(mock_worker_repo, mock_department_repo, overlap=True)
        mock_worker_repo.get_worker_roles.return_value = [UserRole.WORKER, held]
        with pytest.raises(PermissionDeniedError, match="Only an administrator"):
            service.authorize_manage_worker(_token(), uuid4(), protect_heads=True)

    def test_protect_heads_still_allows_acting_on_ordinary_members(
        self, service, mock_worker_repo, mock_department_repo
    ):
        _setup_can_manage(mock_worker_repo, mock_department_repo, overlap=True)
        mock_worker_repo.get_worker_roles.return_value = [UserRole.WORKER, UserRole.ASSISTANT_HOD]
        service.authorize_manage_worker(_token(), uuid4(), protect_heads=True)  # no raise

    def test_without_protect_heads_a_head_can_still_manage_a_fellow_head(
        self, service, mock_worker_repo, mock_department_repo
    ):
        # Everyday actions — recording leave for a fellow head who sings in the choir — are unchanged.
        _setup_can_manage(mock_worker_repo, mock_department_repo, overlap=True)
        mock_worker_repo.get_worker_roles.return_value = [UserRole.HOD]
        service.authorize_manage_worker(_token(), uuid4())  # no raise
        mock_worker_repo.get_worker_roles.assert_not_called()


class TestAuthorizeUpdateWorker:
    def test_admin_bypasses(self, service, mock_worker_repo):
        service.authorize_update_worker(_token(role=UserRole.ADMIN), uuid4(), WorkerUpdate(first_name="J"))
        mock_worker_repo.get_by_auth_user_id.assert_not_called()

    def test_denies_assigning_restricted_role(self, service, mock_worker_repo, mock_department_repo):
        _setup_can_manage(mock_worker_repo, mock_department_repo, overlap=True)
        with pytest.raises(PermissionDeniedError, match="worker and assistant_hod"):
            service.authorize_update_worker(_token(), uuid4(), WorkerUpdate(roles=[UserRole.ADMIN]))

    @pytest.mark.parametrize("held", [UserRole.ADMIN, UserRole.HOD])
    def test_denies_changing_the_roles_of_an_admin_or_hod(self, service, mock_worker_repo, mock_department_repo, held):
        # Granting admin/hod was always blocked; removing it was not, so a head could demote an
        # admin who served in their department.
        _setup_can_manage(mock_worker_repo, mock_department_repo, overlap=True)
        mock_worker_repo.get_worker_roles.return_value = [held]
        with pytest.raises(PermissionDeniedError, match="Only an administrator"):
            service.authorize_update_worker(_token(), uuid4(), WorkerUpdate(roles=[UserRole.WORKER]))

    def test_other_fields_of_a_head_can_still_be_edited(self, service, mock_worker_repo, mock_department_repo):
        _setup_can_manage(mock_worker_repo, mock_department_repo, overlap=True)
        mock_worker_repo.get_worker_roles.return_value = [UserRole.HOD]
        service.authorize_update_worker(_token(), uuid4(), WorkerUpdate(first_name="J"))  # no raise

    def test_denies_assistant_hod_for_unmanaged_department(self, service, mock_worker_repo, mock_department_repo):
        _setup_can_manage(mock_worker_repo, mock_department_repo, overlap=True)
        with pytest.raises(PermissionDeniedError, match="departments you manage"):
            service.authorize_update_worker(_token(), uuid4(), WorkerUpdate(assistant_hod_departments=[uuid4()]))

    def test_allows_permitted_update(self, service, mock_worker_repo, mock_department_repo):
        _, managed_dept = _setup_can_manage(mock_worker_repo, mock_department_repo, overlap=True)
        service.authorize_update_worker(
            _token(),
            uuid4(),
            WorkerUpdate(roles=[UserRole.WORKER], assistant_hod_departments=[managed_dept.id]),
        )  # no raise


class TestAuthorizeCreateAssignment:
    def test_admin_bypasses(self, service, mock_worker_repo):
        service.authorize_create_assignment(_token(role=UserRole.ADMIN), uuid4())
        mock_worker_repo.get_by_auth_user_id.assert_not_called()

    def test_allows_managed_department(self, service, mock_worker_repo, mock_department_repo):
        actor = make_worker()
        managed_dept = make_department()
        mock_worker_repo.get_by_auth_user_id.return_value = actor
        mock_department_repo.get_departments_by_hod.return_value = [managed_dept]
        mock_department_repo.get_assistant_hod_department_ids.return_value = []
        service.authorize_create_assignment(_token(), managed_dept.id)  # no raise

    def test_denies_unmanaged_department(self, service, mock_worker_repo, mock_department_repo):
        mock_worker_repo.get_by_auth_user_id.return_value = make_worker()
        mock_department_repo.get_departments_by_hod.return_value = []
        mock_department_repo.get_assistant_hod_department_ids.return_value = []
        with pytest.raises(PermissionDeniedError):
            service.authorize_create_assignment(_token(), uuid4())


class TestListVisibleWorkers:
    def test_loads_every_workers_roles_in_one_batch(self, service, mock_worker_repo):
        # One roles query for the page, not one per worker.
        w1, w2 = make_worker(), make_worker()
        mock_worker_repo.search.return_value = ([w1, w2], 2)
        mock_worker_repo.get_roles_for_workers.return_value = {w1.id: [UserRole.HOD]}

        result, _ = service.list_visible_workers(_token(role=UserRole.ADMIN))

        mock_worker_repo.get_roles_for_workers.assert_called_once_with([w1.id, w2.id])
        assert [w.roles for w in result] == [[UserRole.HOD], []]

    def test_admin_sees_all(self, service, mock_worker_repo):
        mock_worker_repo.search.return_value = ([make_worker(), make_worker()], 7)
        mock_worker_repo.get_roles_for_workers.return_value = {}
        result, total = service.list_visible_workers(_token(role=UserRole.ADMIN))
        assert len(result) == 2
        assert total == 7
        assert mock_worker_repo.search.call_args.kwargs["department_ids"] is None

    def test_admin_filters_are_forwarded_together(self, service, mock_worker_repo):
        # search and active_only used to be mutually exclusive: a search silently dropped the
        # active filter. Every filter now reaches the one query.
        dept_id = uuid4()
        mock_worker_repo.search.return_value = ([], 0)
        service.list_visible_workers(
            _token(role=UserRole.ADMIN),
            search="jo",
            active_only=True,
            department_id=dept_id,
            role=UserRole.HOD,
            limit=25,
            offset=50,
        )
        args, kwargs = mock_worker_repo.search.call_args
        assert args == ("jo",)
        assert kwargs["department_ids"] == [dept_id]
        assert kwargs["role"] == UserRole.HOD
        assert kwargs["status"] == WorkerStatus.ACTIVE
        assert (kwargs["limit"], kwargs["offset"]) == (25, 50)

    def test_status_overrides_active_only(self, service, mock_worker_repo):
        mock_worker_repo.search.return_value = ([], 0)
        service.list_visible_workers(_token(role=UserRole.ADMIN), active_only=True, status=WorkerStatus.ON_LEAVE)
        assert mock_worker_repo.search.call_args.kwargs["status"] == WorkerStatus.ON_LEAVE

    def test_hod_sees_only_managed_department_workers(self, service, mock_worker_repo, mock_department_repo):
        actor = make_worker()
        managed_dept = make_department()
        w1, w2 = make_worker(), make_worker()
        mock_worker_repo.get_by_auth_user_id.return_value = actor
        mock_department_repo.get_departments_by_hod.return_value = [managed_dept]
        mock_department_repo.get_assistant_hod_department_ids.return_value = []
        mock_worker_repo.search.return_value = ([w1, w2], 2)
        mock_worker_repo.get_roles_for_workers.return_value = {w1.id: [UserRole.WORKER]}

        result, total = service.list_visible_workers(_token(role=UserRole.HOD))

        assert {w.id for w in result} == {w1.id, w2.id}
        assert total == 2
        assert mock_worker_repo.search.call_args.kwargs["department_ids"] == [managed_dept.id]
        # The old per-department loop never attached roles, so a HOD saw every role column empty.
        assert result[0].roles == [UserRole.WORKER]

    def test_hod_department_filter_narrows_to_a_managed_department(
        self, service, mock_worker_repo, mock_department_repo
    ):
        headed, assisted = make_department(), uuid4()
        mock_worker_repo.get_by_auth_user_id.return_value = make_worker()
        mock_department_repo.get_departments_by_hod.return_value = [headed]
        mock_department_repo.get_assistant_hod_department_ids.return_value = [assisted]
        mock_worker_repo.search.return_value = ([], 0)

        service.list_visible_workers(_token(role=UserRole.HOD), department_id=assisted)

        assert mock_worker_repo.search.call_args.kwargs["department_ids"] == [assisted]

    def test_hod_filtering_by_unmanaged_department_sees_none(self, service, mock_worker_repo, mock_department_repo):
        mock_worker_repo.get_by_auth_user_id.return_value = make_worker()
        mock_department_repo.get_departments_by_hod.return_value = [make_department()]
        mock_department_repo.get_assistant_hod_department_ids.return_value = []

        assert service.list_visible_workers(_token(role=UserRole.HOD), department_id=uuid4()) == ([], 0)
        mock_worker_repo.search.assert_not_called()

    def test_hod_with_no_departments_sees_none(self, service, mock_worker_repo, mock_department_repo):
        mock_worker_repo.get_by_auth_user_id.return_value = make_worker()
        mock_department_repo.get_departments_by_hod.return_value = []
        mock_department_repo.get_assistant_hod_department_ids.return_value = []
        assert service.list_visible_workers(_token(role=UserRole.HOD)) == ([], 0)
        mock_worker_repo.search.assert_not_called()

    def test_worker_sees_only_self(self, service, mock_worker_repo):
        me = make_worker()
        mock_worker_repo.get_by_auth_user_id.return_value = me
        mock_worker_repo.get_roles_for_workers.return_value = {me.id: [UserRole.WORKER]}

        result, total = service.list_visible_workers(_token(role=UserRole.WORKER))

        assert [w.id for w in result] == [me.id]
        assert total == 1
        # A regular worker never enumerates the full table.
        mock_worker_repo.get_all.assert_not_called()
        mock_worker_repo.search.assert_not_called()


class TestAuthorizeViewWorker:
    def test_admin_bypasses_lookup(self, service, mock_worker_repo):
        service.authorize_view_worker(_token(role=UserRole.ADMIN), uuid4())  # no raise
        mock_worker_repo.get_by_auth_user_id.assert_not_called()

    def test_manager_allowed_for_managed_worker(self, service, mock_worker_repo, mock_department_repo):
        _setup_can_manage(mock_worker_repo, mock_department_repo, overlap=True)
        service.authorize_view_worker(_token(role=UserRole.HOD), uuid4())  # no raise

    def test_manager_denied_for_unmanaged_worker(self, service, mock_worker_repo, mock_department_repo):
        _setup_can_manage(mock_worker_repo, mock_department_repo, overlap=False)
        with pytest.raises(PermissionDeniedError, match="departments you manage"):
            service.authorize_view_worker(_token(role=UserRole.HOD), uuid4())

    def test_worker_allowed_for_own_record(self, service, mock_worker_repo):
        me = make_worker()
        mock_worker_repo.get_by_auth_user_id.return_value = me
        service.authorize_view_worker(_token(role=UserRole.WORKER), me.id)  # no raise

    def test_worker_denied_for_other_record(self, service, mock_worker_repo):
        mock_worker_repo.get_by_auth_user_id.return_value = make_worker()
        with pytest.raises(PermissionDeniedError, match="your own worker record"):
            service.authorize_view_worker(_token(role=UserRole.WORKER), uuid4())

    def test_manager_allowed_for_own_record(self, service, mock_worker_repo, mock_department_repo):
        # Routed through the department branch an HOD fails can_manage_worker(self, self) unless
        # they also happen to be a member of a department they lead — refused on their own record.
        # overlap=False means can_manage_worker would say no; the self-check must short-circuit
        # before it is ever consulted.
        actor, _ = _setup_can_manage(mock_worker_repo, mock_department_repo, overlap=False)

        service.authorize_view_worker(_token(role=UserRole.HOD), actor.id)  # no raise
        mock_department_repo.get_departments_for_worker.assert_not_called()


class TestAuthorizeManageAvailability:
    """Until now the availability router had no authorization at all: any logged-in worker could
    overwrite anyone else's availability, despite a docstring claiming otherwise."""

    def test_admin_bypasses_lookup(self, service, mock_worker_repo):
        service.authorize_manage_availability(_token(role=UserRole.ADMIN), uuid4())  # no raise
        mock_worker_repo.get_by_auth_user_id.assert_not_called()

    def test_manager_allowed_for_managed_worker(self, service, mock_worker_repo, mock_department_repo):
        _setup_can_manage(mock_worker_repo, mock_department_repo, overlap=True)
        service.authorize_manage_availability(_token(role=UserRole.HOD), uuid4())  # no raise

    def test_manager_denied_for_unmanaged_worker(self, service, mock_worker_repo, mock_department_repo):
        _setup_can_manage(mock_worker_repo, mock_department_repo, overlap=False)
        with pytest.raises(PermissionDeniedError, match="departments you manage"):
            service.authorize_manage_availability(_token(role=UserRole.HOD), uuid4())

    def test_worker_allowed_for_own_availability(self, service, mock_worker_repo):
        me = make_worker()
        mock_worker_repo.get_by_auth_user_id.return_value = me
        service.authorize_manage_availability(_token(role=UserRole.WORKER), me.id)  # no raise

    def test_worker_denied_for_someone_elses_availability(self, service, mock_worker_repo):
        mock_worker_repo.get_by_auth_user_id.return_value = make_worker()
        with pytest.raises(PermissionDeniedError, match="your own availability"):
            service.authorize_manage_availability(_token(role=UserRole.WORKER), uuid4())


class TestUpdateWorkerRoles:
    def test_update_worker_replaces_roles_atomically(self, service, mock_worker_repo):
        worker = make_worker()
        mock_worker_repo.get_by_id.return_value = worker
        mock_worker_repo.get_worker_roles.return_value = []

        service.update_worker(worker.id, WorkerUpdate(roles=[UserRole.WORKER, UserRole.HOD]))

        mock_worker_repo.replace_worker_roles.assert_called_once_with(worker.id, [UserRole.WORKER, UserRole.HOD])


def _csv(rows: str) -> bytes:
    """Build CSV bytes with the standard header plus the given data rows."""
    return f"first_name,last_name,email,phone\n{rows}".encode()


def _csv_with_placement(rows: str) -> bytes:
    """Build CSV bytes with the optional role and subteam columns."""
    return f"first_name,last_name,email,phone,role,subteam\n{rows}".encode()


def _contact(worker) -> WorkerContactMatch:
    """Build the contact-index entry the repository would return for an existing worker."""
    return WorkerContactMatch(worker_id=worker.id, is_active=worker.is_active)


class TestImportWorkers:
    @pytest.fixture(autouse=True)
    def _department_exists(self, mock_department_repo):
        # Every import targets an existing department unless a test overrides this.
        mock_department_repo.get_by_id.return_value = make_department()

    @pytest.fixture(autouse=True)
    def _no_existing_workers(self, mock_worker_repo):
        # Empty contact index means nothing in the CSV collides with an existing worker.
        mock_worker_repo.get_contact_index.return_value = {}

    def test_creates_and_assigns_valid_rows(self, service, mock_worker_repo, mock_department_repo):
        dept_id = uuid4()
        created = [make_worker(email="a@example.com"), make_worker(email="b@example.com")]
        mock_worker_repo.create_many.return_value = created

        csv_bytes = _csv("Ann,Lee,a@example.com,+14165550111\nBob,Kim,b@example.com,+14165550112")
        result = service.import_workers(csv_bytes, dept_id, dry_run=False)

        assert result.ok is True
        assert result.total_rows == 2
        assert result.created == 2
        assert result.errors == 0
        assert all(r.status == "created" for r in result.results)
        assert [r.worker_id for r in result.results] == [w.id for w in created]
        # Two batched statements for the whole file, not two per row.
        mock_worker_repo.create_many.assert_called_once()
        # No role or subteam columns, so every membership lands with neither.
        mock_department_repo.assign_workers.assert_called_once_with(
            dept_id, [w.id for w in created], placements={w.id: (None, None) for w in created}
        )

    def test_a_long_name_uses_the_volunteer_wording(self, service):
        # _VALIDATION_MESSAGES is keyed on Pydantic's error type, so the type must stay
        # string_too_long or the spreadsheet user sees Pydantic's own text instead of this.
        result = service.import_workers(_csv(f"{'x' * 101},Lee,a@example.com,+14165550111"), uuid4(), dry_run=True)

        [row] = result.results
        assert (row.status, row.field, row.error) == ("error", "first_name", "Is too long (maximum 100 characters)")

    @pytest.mark.parametrize("first_name,error_type", [("   ", "string_too_short"), ("x" * 101, "string_too_long")])
    def test_name_errors_keep_the_types_the_message_map_knows(self, first_name, error_type):
        # A BeforeValidator beside Field(min_length) turns these into a generic too_short /
        # too_long that _VALIDATION_MESSAGES does not map.
        with pytest.raises(ValidationError) as caught:
            WorkerImportRow(first_name=first_name, last_name="Lee", email="a@example.com", phone="4165550111")
        assert [e["type"] for e in caught.value.errors()] == [error_type]

    def test_reports_spreadsheet_line_numbers(self, service, mock_worker_repo):
        # The header is line 1, so the first data row must report as line 2 — otherwise the user is
        # sent to the wrong row of their spreadsheet.
        mock_worker_repo.create_many.return_value = [make_worker(email="a@example.com")]

        result = service.import_workers(_csv("Ann,Lee,a@example.com,+14165550111"), uuid4(), dry_run=True)

        assert result.results[0].line_number == 2

    def test_dry_run_performs_no_writes(self, service, mock_worker_repo, mock_department_repo):
        csv_bytes = _csv("Ann,Lee,a@example.com,+14165550111")
        result = service.import_workers(csv_bytes, uuid4(), dry_run=True)

        assert result.dry_run is True
        assert result.ok is True
        assert result.valid == 1
        assert result.created == 0
        assert result.results[0].status == "valid"
        mock_worker_repo.create_many.assert_not_called()
        mock_department_repo.assign_workers.assert_not_called()

    def test_normalizes_phone_numbers(self, service, mock_worker_repo):
        mock_worker_repo.create_many.return_value = [make_worker(email="a@example.com")]

        csv_bytes = _csv("Ann,Lee,a@example.com,(416) 555-0111")
        service.import_workers(csv_bytes, uuid4(), dry_run=False)

        saved = mock_worker_repo.create_many.call_args.args[0]
        assert saved[0]["phone"] == "+14165550111"

    def test_rejects_whole_file_on_one_invalid_email(self, service, mock_worker_repo, mock_department_repo):
        # All-or-nothing: the valid second row must not be created either.
        csv_bytes = _csv("Ann,Lee,banana,+14165550111\nBob,Kim,b@example.com,+14165550112")
        result = service.import_workers(csv_bytes, uuid4(), dry_run=False)

        assert result.ok is False
        assert result.errors == 1
        assert result.results[0].status == "error"
        assert result.results[0].field == "email"
        assert result.results[0].value == "banana"
        assert result.results[1].status == "valid"
        mock_worker_repo.create_many.assert_not_called()
        mock_department_repo.assign_workers.assert_not_called()

    def test_rejects_whole_file_on_invalid_phone(self, service, mock_worker_repo):
        result = service.import_workers(_csv("Ann,Lee,a@example.com,555"), uuid4(), dry_run=False)

        assert result.ok is False
        assert result.results[0].status == "error"
        assert result.results[0].field == "phone"
        mock_worker_repo.create_many.assert_not_called()

    def test_reports_blank_cells_without_leaking_pydantic_text(self, service, mock_worker_repo):
        result = service.import_workers(_csv("Ann,Lee,,+14165550111"), uuid4(), dry_run=False)

        assert result.ok is False
        assert result.results[0].status == "error"
        assert result.results[0].error == "Missing value for: email"
        mock_worker_repo.create_many.assert_not_called()

    def test_matches_existing_worker_case_insensitively(self, service, mock_worker_repo):
        # Regression: workers.email is a case-sensitive unique index, so "A@example.com" against an
        # existing "a@example.com" used to sail past both checks and create a second profile.
        existing = make_worker(email="a@example.com")
        mock_worker_repo.get_contact_index.return_value = {"a@example.com": _contact(existing)}

        result = service.import_workers(_csv("Ann,Lee,A@example.com,+14165550111"), uuid4(), dry_run=False)

        assert result.ok is False
        assert result.duplicates == 1
        assert result.results[0].status == "duplicate"
        assert result.results[0].worker_id == existing.id
        mock_worker_repo.create_many.assert_not_called()

    def test_matches_existing_worker_by_phone(self, service, mock_worker_repo):
        existing = make_worker(email="other@example.com")
        mock_worker_repo.get_contact_index.return_value = {"+14165550111": _contact(existing)}

        result = service.import_workers(_csv("Ann,Lee,a@example.com,(416) 555-0111"), uuid4(), dry_run=False)

        assert result.duplicates == 1
        assert result.results[0].status == "duplicate"

    def test_flags_deactivated_worker_distinctly(self, service, mock_worker_repo):
        existing = make_worker(email="a@example.com", is_active=False)
        mock_worker_repo.get_contact_index.return_value = {"a@example.com": _contact(existing)}

        result = service.import_workers(_csv("Ann,Lee,a@example.com,+14165550111"), uuid4(), dry_run=True)

        assert result.ok is False
        assert result.duplicates_inactive == 1
        assert result.results[0].status == "duplicate_inactive"
        assert "reactivate" in (result.results[0].error or "")

    def test_skip_duplicates_imports_the_remainder(self, service, mock_worker_repo, mock_department_repo):
        existing = make_worker(email="a@example.com")
        mock_worker_repo.get_contact_index.return_value = {"a@example.com": _contact(existing)}
        fresh = make_worker(email="b@example.com")
        mock_worker_repo.create_many.return_value = [fresh]

        csv_bytes = _csv("Ann,Lee,a@example.com,+14165550111\nBob,Kim,b@example.com,+14165550112")
        result = service.import_workers(csv_bytes, uuid4(), dry_run=False, skip_duplicates=True)

        assert result.ok is True
        assert result.created == 1
        assert result.duplicates == 1
        assert result.results[0].status == "duplicate"
        assert result.results[1].status == "created"
        assert len(mock_worker_repo.create_many.call_args.args[0]) == 1

    def test_skip_duplicates_does_not_override_validation_errors(self, service, mock_worker_repo):
        csv_bytes = _csv("Ann,Lee,banana,+14165550111\nBob,Kim,b@example.com,+14165550112")
        result = service.import_workers(csv_bytes, uuid4(), dry_run=False, skip_duplicates=True)

        assert result.ok is False
        mock_worker_repo.create_many.assert_not_called()

    def test_duplicate_email_within_file_is_an_error(self, service, mock_worker_repo):
        # A repeat inside the file is the user's mistake to fix, not an already-imported worker, so
        # it blocks the import outright rather than being skippable.
        csv_bytes = _csv("Ann,Lee,a@example.com,+14165550111\nAnna,Lee,A@example.com,+14165550112")
        result = service.import_workers(csv_bytes, uuid4(), dry_run=False, skip_duplicates=True)

        assert result.ok is False
        assert result.errors == 1
        assert result.results[1].status == "error"
        assert "line 2" in (result.results[1].error or "")
        mock_worker_repo.create_many.assert_not_called()

    def test_duplicate_phone_within_file_is_an_error(self, service, mock_worker_repo):
        csv_bytes = _csv("Ann,Lee,a@example.com,+14165550111\nBob,Kim,b@example.com,416-555-0111")
        result = service.import_workers(csv_bytes, uuid4(), dry_run=False)

        assert result.ok is False
        assert result.results[1].status == "error"
        assert result.results[1].field == "phone"
        mock_worker_repo.create_many.assert_not_called()

    def test_rolls_back_created_workers_when_assignment_fails(self, service, mock_worker_repo, mock_department_repo):
        # The two halves are separate statements, so a failed assignment must not leave workers who
        # belong to no department — no HOD would ever see them.
        created = [make_worker(email="a@example.com")]
        mock_worker_repo.create_many.return_value = created
        mock_department_repo.assign_workers.side_effect = Exception("DB error")

        with pytest.raises(AppError, match="no changes were saved"):
            service.import_workers(_csv("Ann,Lee,a@example.com,+14165550111"), uuid4(), dry_run=False)

        mock_worker_repo.delete_many.assert_called_once_with([created[0].id])

    def test_raises_on_missing_required_column(self, service):
        csv_bytes = b"first_name,last_name,email\nAnn,Lee,a@example.com"
        with pytest.raises(BadRequestError, match="missing required column"):
            service.import_workers(csv_bytes, uuid4(), dry_run=False)

    def test_raises_when_header_has_no_rows(self, service):
        with pytest.raises(BadRequestError, match="no workers"):
            service.import_workers(b"first_name,last_name,email,phone\n", uuid4(), dry_run=False)

    def test_raises_when_file_exceeds_size_limit(self, service, monkeypatch):
        monkeypatch.setattr(settings, "max_import_file_bytes", 10)
        with pytest.raises(BadRequestError, match="too large"):
            service.import_workers(_csv("Ann,Lee,a@example.com,+14165550111"), uuid4(), dry_run=False)

    def test_raises_when_row_count_exceeds_limit(self, service, monkeypatch):
        monkeypatch.setattr(settings, "max_import_rows", 1)
        csv_bytes = _csv("Ann,Lee,a@example.com,+14165550111\nBob,Kim,b@example.com,+14165550112")
        with pytest.raises(BadRequestError, match="the limit is 1"):
            service.import_workers(csv_bytes, uuid4(), dry_run=False)

    def test_raises_when_department_not_found(self, service, mock_department_repo):
        mock_department_repo.get_by_id.return_value = None
        csv_bytes = _csv("Ann,Lee,a@example.com,+14165550111")
        with pytest.raises(NotFoundError, match="not found"):
            service.import_workers(csv_bytes, uuid4(), dry_run=False)


class TestImportRoleAndSubteam:
    """The optional role and subteam columns, matched against the department's own by name."""

    @pytest.fixture(autouse=True)
    def _department(
        self, service, mock_department_repo, mock_worker_repo, mock_department_role_repo, mock_subteam_repo
    ):
        # Takes `service` so it runs after that fixture's empty-roles default, not before it.
        self.dept = make_department(name="Ushers")
        mock_department_repo.get_by_id.return_value = self.dept
        mock_worker_repo.get_contact_index.return_value = {}
        self.head = make_department_role(name="Head Usher", department_id=self.dept.id)
        self.door = make_department_role(name="Door Usher", department_id=self.dept.id)
        self.team_a = make_subteam(name="Team A", department_id=self.dept.id)
        mock_department_role_repo.get_by_department.return_value = [self.head, self.door]
        mock_subteam_repo.get_by_department.return_value = [self.team_a]

    def test_matches_names_loosely_and_writes_ids_in_the_one_membership_insert(
        self, service, mock_worker_repo, mock_department_repo
    ):
        ann, bob = make_worker(email="a@example.com"), make_worker(email="b@example.com")
        mock_worker_repo.create_many.return_value = [ann, bob]

        csv_bytes = _csv_with_placement(
            "Ann,Lee,a@example.com,+14165550111,  head usher ,TEAM A\nBob,Kim,b@example.com,+14165550112,,"
        )
        result = service.import_workers(csv_bytes, self.dept.id, dry_run=False)

        assert result.ok is True
        # The preview shows the department's spelling, not the spreadsheet's.
        assert (result.results[0].role, result.results[0].subteam) == ("Head Usher", "Team A")
        assert (result.results[1].role, result.results[1].subteam) == (None, None)
        mock_department_repo.assign_workers.assert_called_once_with(
            self.dept.id,
            [ann.id, bob.id],
            placements={ann.id: (self.head.id, self.team_a.id), bob.id: (None, None)},
        )

    def test_dry_run_previews_the_placement(self, service, mock_department_repo):
        csv_bytes = _csv_with_placement("Ann,Lee,a@example.com,+14165550111,Door Usher,")
        result = service.import_workers(csv_bytes, self.dept.id, dry_run=True)

        assert result.results[0].status == "valid"
        assert result.results[0].role == "Door Usher"
        mock_department_repo.assign_workers.assert_not_called()

    def test_an_unknown_role_rejects_the_file_and_lists_the_real_ones(
        self, service, mock_worker_repo, mock_department_repo
    ):
        csv_bytes = _csv_with_placement(
            "Ann,Lee,a@example.com,+14165550111,Head Ushr,\nBob,Kim,b@example.com,+14165550112,Door Usher,"
        )
        result = service.import_workers(csv_bytes, self.dept.id, dry_run=False)

        assert result.ok is False
        bad = result.results[0]
        assert (bad.status, bad.field, bad.value) == ("error", "role", "Head Ushr")
        assert bad.error == 'No role called "Head Ushr" in Ushers. Roles: Door Usher, Head Usher'
        assert result.results[1].status == "valid"
        mock_worker_repo.create_many.assert_not_called()
        mock_department_repo.assign_workers.assert_not_called()

    def test_an_unknown_subteam_rejects_the_file(self, service, mock_worker_repo):
        csv_bytes = _csv_with_placement("Ann,Lee,a@example.com,+14165550111,,Team B")
        result = service.import_workers(csv_bytes, self.dept.id, dry_run=False)

        assert result.ok is False
        assert result.results[0].field == "subteam"
        assert result.results[0].error == 'No subteam called "Team B" in Ushers. Subteams: Team A'
        mock_worker_repo.create_many.assert_not_called()

    def test_a_department_without_roles_says_where_to_add_them(self, service, mock_department_role_repo):
        mock_department_role_repo.get_by_department.return_value = []
        csv_bytes = _csv_with_placement("Ann,Lee,a@example.com,+14165550111,Head Usher,")

        result = service.import_workers(csv_bytes, self.dept.id, dry_run=True)

        assert result.results[0].error == (
            "Ushers has no roles yet. Add them on the Roles tab first, or leave this blank"
        )

    def test_a_file_without_the_columns_still_imports(self, service, mock_worker_repo, mock_department_repo):
        ann = make_worker(email="a@example.com")
        mock_worker_repo.create_many.return_value = [ann]

        result = service.import_workers(_csv("Ann,Lee,a@example.com,+14165550111"), self.dept.id, dry_run=False)

        assert result.ok is True
        assert mock_department_repo.assign_workers.call_args.kwargs["placements"] == {ann.id: (None, None)}

    def test_duplicates_keep_their_existing_placement(self, service, mock_worker_repo, mock_department_repo):
        # Skipped rows are not touched at all: changing an existing member's role is the Members
        # tab's job, not something a re-uploaded roster should do behind the head's back.
        existing = make_worker(email="a@example.com")
        mock_worker_repo.get_contact_index.return_value = {"a@example.com": _contact(existing)}
        bob = make_worker(email="b@example.com")
        mock_worker_repo.create_many.return_value = [bob]

        csv_bytes = _csv_with_placement(
            "Ann,Lee,a@example.com,+14165550111,Head Usher,Team A\nBob,Kim,b@example.com,+14165550112,Door Usher,"
        )
        result = service.import_workers(csv_bytes, self.dept.id, dry_run=False, skip_duplicates=True)

        assert result.results[0].status == "duplicate"
        mock_department_repo.assign_workers.assert_called_once_with(
            self.dept.id, [bob.id], placements={bob.id: (self.door.id, None)}
        )
