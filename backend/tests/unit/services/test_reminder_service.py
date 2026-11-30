from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest

from app.core.config import settings
from app.core.exceptions import BadRequestError, TooManyRequestsError
from app.repository.schedules.repository import ScheduleRepository
from app.repository.workers.repository import WorkerRepository
from app.schemas.departments.models import DepartmentResponse
from app.schemas.schedules.models import AssignmentResponse, DueReminder, ScheduleResponse
from app.schemas.subteams.models import SubteamResponse
from app.schemas.workers.models import WorkerResponse
from app.service.reminders.service import ReminderService
from app.service.sms.service import SMSService


def make_department(department_id, name: str) -> DepartmentResponse:
    """A department as the repository returns it."""
    return DepartmentResponse(
        id=department_id,
        name=name,
        min_workers_per_slot=1,
        max_workers_per_slot=1,
        created_at="2026-01-01T08:00:00Z",
    )


def make_due_assignment(**kwargs) -> AssignmentResponse:
    """Builds an assignment with worker and schedule embedded, as the notice RPC returns it.

    Pass `department_name` to also embed the department, as a plain PostgREST select does; the
    notice RPC returns row_to_json(s) and so cannot carry an embed, hence it is off by default.
    """
    worker_id = kwargs.get("worker_id", uuid4())
    schedule_id = kwargs.get("schedule_id", uuid4())
    department_id = kwargs.get("department_id", uuid4())
    department_name = kwargs.get("department_name")
    return AssignmentResponse(
        id=kwargs.get("id", uuid4()),
        schedule_id=schedule_id,
        worker_id=worker_id,
        department_role_id=kwargs.get("department_role_id"),
        subteam_id=kwargs.get("subteam_id"),
        notice_sent_at=kwargs.get("notice_sent_at"),
        workers=WorkerResponse(
            id=worker_id,
            first_name=kwargs.get("first_name", "John"),
            last_name=kwargs.get("last_name", "Doe"),
            email=kwargs.get("email", "john.doe@example.com"),
            phone=kwargs.get("phone", "+14165550101"),
            sms_blocked_at=kwargs.get("sms_blocked_at"),
            is_active=True,
            created_at=kwargs.get("worker_created_at", "2026-01-01T08:00:00Z"),
        ),
        schedules=ScheduleResponse(
            id=schedule_id,
            department_id=department_id,
            departments=make_department(department_id, department_name) if department_name else None,
            subteam_id=kwargs.get("subteam_id"),
            title=kwargs.get("title", "Sunday Service"),
            scheduled_date=kwargs.get("scheduled_date", "2026-03-15"),
            start_time=kwargs.get("start_time", "09:00:00"),
            end_time=kwargs.get("end_time", "11:00:00"),
            reminder_days_before=kwargs.get("reminder_days_before", [2]),
            notes=kwargs.get("notes", "Be on time!"),
            created_by=kwargs.get("created_by", uuid4()),
            created_at=kwargs.get("schedule_created_at", "2026-02-01T10:00:00Z"),
            # Every row the sweeps return is finalized - the RPCs exclude drafts.
            finalized_at=kwargs.get("finalized_at", "2026-02-01T10:00:00Z"),
        ),
    )


def make_due_reminder(**kwargs) -> DueReminder:
    """One (assignment, lead time) pair, as the reminder RPC now returns it.

    Built from the same embeds as the notice row so the two sweeps can be compared directly;
    what differs is the shape, not the data. `days_before` is the half of the key that must
    survive the round trip — marking the assignment alone would cancel the rest of the ladder.
    """
    assignment = make_due_assignment(**kwargs)
    return DueReminder(
        assignment_id=assignment.id,
        schedule_id=assignment.schedule_id,
        worker_id=assignment.worker_id,
        days_before=kwargs.get("days_before", 1),
        workers=assignment.workers,
        schedules=assignment.schedules,
    )


@pytest.fixture
def mock_schedule_repo():
    repo = MagicMock(spec=ScheduleRepository)
    # No subteams unless a test says otherwise; a bare MagicMock would render as a label.
    repo.get_subteam_names_for_assignments.return_value = {}
    return repo


@pytest.fixture
def mock_sms_service():
    return MagicMock(spec=SMSService)


@pytest.fixture
def mock_worker_repo():
    return MagicMock(spec=WorkerRepository)


@pytest.fixture
def service(mock_schedule_repo, mock_sms_service, mock_worker_repo, mock_department_repo):
    return ReminderService(
        schedule_repo=mock_schedule_repo,
        sms_service=mock_sms_service,
        worker_repo=mock_worker_repo,
        department_repo=mock_department_repo,
    )


class TestSendPendingNotices:
    def test_groups_a_workers_dates_into_one_message(self, service, mock_schedule_repo, mock_sms_service):
        # The whole point of the notice job: monthly generation rosters one person onto four
        # Sundays, and they should get one text, not four.
        worker_id = uuid4()
        assignments = [
            make_due_assignment(worker_id=worker_id, scheduled_date=day)
            for day in ("2026-08-02", "2026-08-09", "2026-08-16", "2026-08-23")
        ]
        mock_schedule_repo.get_assignments_due_for_notice.return_value = assignments
        mock_sms_service.send_assignment_notice.return_value = True

        assert service.trigger_notices() == 1
        mock_sms_service.send_assignment_notice.assert_called_once()
        assert len(mock_sms_service.send_assignment_notice.call_args.kwargs["duties"]) == 4

    def test_names_the_department_beside_each_date(
        self, service, mock_schedule_repo, mock_sms_service, mock_department_repo
    ):
        ushering, choir = uuid4(), uuid4()
        worker_id = uuid4()
        mock_schedule_repo.get_assignments_due_for_notice.return_value = [
            make_due_assignment(worker_id=worker_id, department_id=ushering, scheduled_date="2026-08-02"),
            make_due_assignment(worker_id=worker_id, department_id=choir, scheduled_date="2026-08-09"),
        ]
        mock_department_repo.get_by_id.side_effect = lambda did: make_department(
            did, "Ushering" if did == ushering else "Choir"
        )
        mock_sms_service.send_assignment_notice.return_value = True

        service.trigger_notices()
        duties = mock_sms_service.send_assignment_notice.call_args.kwargs["duties"]
        assert duties == [("Ushering", "Sun 02 Aug at 09:00"), ("Choir", "Sun 09 Aug at 09:00")]

    def test_looks_a_department_up_once_per_run_not_once_per_date(
        self, service, mock_schedule_repo, mock_sms_service, mock_department_repo
    ):
        # A month of Sundays for several people is otherwise the same row fetched over and over.
        department_id = uuid4()
        mock_schedule_repo.get_assignments_due_for_notice.return_value = [
            make_due_assignment(worker_id=worker_id, department_id=department_id)
            for worker_id in (uuid4(), uuid4())
            for _ in range(3)
        ]
        mock_sms_service.send_assignment_notice.return_value = True

        service.trigger_notices()
        assert mock_department_repo.get_by_id.call_count == 1

    def test_still_sends_when_a_department_cannot_be_named(
        self, service, mock_schedule_repo, mock_sms_service, mock_department_repo
    ):
        # The department is context on the message, not the message. Withholding the notice over it
        # would leave the worker never told they are scheduled.
        mock_schedule_repo.get_assignments_due_for_notice.return_value = [make_due_assignment()]
        mock_department_repo.get_by_id.return_value = None
        mock_sms_service.send_assignment_notice.return_value = True

        assert service.trigger_notices() == 1
        assert mock_sms_service.send_assignment_notice.call_args.kwargs["duties"] == [("", "Sun 15 Mar at 09:00")]

    def test_marks_every_date_the_notice_covered(self, service, mock_schedule_repo, mock_sms_service):
        worker_id = uuid4()
        assignments = [make_due_assignment(worker_id=worker_id) for _ in range(3)]
        mock_schedule_repo.get_assignments_due_for_notice.return_value = assignments
        mock_sms_service.send_assignment_notice.return_value = True

        service.trigger_notices()
        marked = mock_schedule_repo.mark_notice_sent.call_args.args[0]
        assert sorted(marked) == sorted(a.id for a in assignments)

    def test_one_message_per_worker(self, service, mock_schedule_repo, mock_sms_service):
        mock_schedule_repo.get_assignments_due_for_notice.return_value = [
            make_due_assignment(),
            make_due_assignment(),
            make_due_assignment(),
        ]
        mock_sms_service.send_assignment_notice.return_value = True

        assert service.trigger_notices() == 3
        assert mock_sms_service.send_assignment_notice.call_count == 3

    def test_leaves_assignments_unmarked_when_sending_fails(self, service, mock_schedule_repo, mock_sms_service):
        # Unmarked means the next run retries — the reminder job's exact-date RPC cannot do this.
        mock_schedule_repo.get_assignments_due_for_notice.return_value = [make_due_assignment()]
        mock_sms_service.send_assignment_notice.return_value = False

        assert service.trigger_notices() == 0
        mock_schedule_repo.mark_notice_sent.assert_not_called()

    def test_skips_a_worker_with_no_phone(self, service, mock_schedule_repo, mock_sms_service):
        mock_schedule_repo.get_assignments_due_for_notice.return_value = [make_due_assignment(phone=None)]

        assert service.trigger_notices() == 0
        mock_sms_service.send_assignment_notice.assert_not_called()
        mock_schedule_repo.mark_notice_sent.assert_not_called()

    def test_skips_a_worker_whose_number_is_blocked(self, service, mock_schedule_repo, mock_sms_service):
        # The RPC filters these; this guards a worker blocked by another send since it ran.
        blocked = make_due_assignment(sms_blocked_at="2026-10-30T08:00:00Z")
        mock_schedule_repo.get_assignments_due_for_notice.return_value = [blocked]

        assert service.trigger_notices() == 0
        mock_sms_service.send_assignment_notice.assert_not_called()

    def test_no_work_is_not_an_error(self, service, mock_schedule_repo, mock_sms_service):
        mock_schedule_repo.get_assignments_due_for_notice.return_value = []

        assert service.trigger_notices() == 0
        mock_sms_service.send_assignment_notice.assert_not_called()


class TestSendDueReminders:
    def test_asks_for_what_is_due_at_the_current_instant(self, service, mock_schedule_repo):
        # An instant, not a date: each rota is judged in its own zone by the RPC. date.today() was
        # the server's UTC date, which is already tomorrow on a Toronto evening.
        mock_schedule_repo.get_assignments_due_for_reminder.return_value = []

        service.trigger_manually()

        check_at = mock_schedule_repo.get_assignments_due_for_reminder.call_args.args[0]
        assert isinstance(check_at, datetime)
        assert check_at.utcoffset() == timedelta(0)

    def test_groups_a_workers_due_dates_into_one_message(self, service, mock_schedule_repo, mock_sms_service):
        # The reason the sweep is grouped at all. A ladder of three lead times against four
        # Sundays puts twelve rows in front of this job for one person, and twelve texts would
        # be the feature working exactly as designed and still being wrong.
        worker_id = uuid4()
        mock_schedule_repo.get_assignments_due_for_reminder.return_value = [
            make_due_reminder(worker_id=worker_id, scheduled_date=day, days_before=lead)
            for day, lead in (("2026-08-02", 1), ("2026-08-05", 3), ("2026-08-09", 7))
        ]
        mock_sms_service.send_reminder.return_value = True

        assert service.trigger_manually() == 1
        mock_sms_service.send_reminder.assert_called_once()
        assert len(mock_sms_service.send_reminder.call_args.kwargs["duties"]) == 3

    def test_marks_the_lead_time_and_not_just_the_assignment(self, service, mock_schedule_repo, mock_sms_service):
        # The whole point of the new table: recording the assignment alone would cancel every
        # rung of the ladder that has not fired yet.
        worker_id = uuid4()
        reminders = [
            make_due_reminder(worker_id=worker_id, scheduled_date="2026-08-02", days_before=1),
            make_due_reminder(worker_id=worker_id, scheduled_date="2026-08-09", days_before=7),
        ]
        mock_schedule_repo.get_assignments_due_for_reminder.return_value = reminders
        mock_sms_service.send_reminder.return_value = True

        service.trigger_manually()
        marked = mock_schedule_repo.mark_reminders_sent.call_args.args[0]
        assert sorted(marked) == sorted((r.assignment_id, r.days_before) for r in reminders)

    def test_one_message_per_worker(self, service, mock_schedule_repo, mock_sms_service):
        mock_schedule_repo.get_assignments_due_for_reminder.return_value = [
            make_due_reminder(),
            make_due_reminder(),
        ]
        mock_sms_service.send_reminder.return_value = True

        assert service.trigger_manually() == 2
        assert mock_schedule_repo.mark_reminders_sent.call_count == 2

    def test_names_the_department_beside_each_date(
        self, service, mock_schedule_repo, mock_sms_service, mock_department_repo
    ):
        department_id = uuid4()
        mock_schedule_repo.get_assignments_due_for_reminder.return_value = [
            make_due_reminder(department_id=department_id, scheduled_date="2026-08-02")
        ]
        mock_department_repo.get_by_id.side_effect = lambda did: make_department(did, "Ushering")
        mock_sms_service.send_reminder.return_value = True

        service.trigger_manually()
        assert mock_sms_service.send_reminder.call_args.kwargs["duties"] == [("Ushering", "Sun 02 Aug at 09:00")]

    def test_does_not_mark_sent_when_sms_fails(self, service, mock_schedule_repo, mock_sms_service):
        # Unmarked means the pair is still missing from assignment_reminder_sends, so tomorrow's
        # sweep will not pick it up — the RPC matches an exact date. A failure here is a miss.
        mock_schedule_repo.get_assignments_due_for_reminder.return_value = [make_due_reminder()]
        mock_sms_service.send_reminder.return_value = False

        assert service.trigger_manually() == 0
        mock_schedule_repo.mark_reminders_sent.assert_not_called()

    def test_skips_assignments_missing_worker_data(self, service, mock_schedule_repo, mock_sms_service):
        reminder = make_due_reminder()
        reminder.workers = None
        mock_schedule_repo.get_assignments_due_for_reminder.return_value = [reminder]

        assert service.trigger_manually() == 0
        mock_sms_service.send_reminder.assert_not_called()

    def test_skips_a_worker_with_no_phone(self, service, mock_schedule_repo, mock_sms_service):
        mock_schedule_repo.get_assignments_due_for_reminder.return_value = [make_due_reminder(phone=None)]

        assert service.trigger_manually() == 0
        mock_sms_service.send_reminder.assert_not_called()

    def test_skips_a_worker_whose_number_is_blocked(self, service, mock_schedule_repo, mock_sms_service):
        blocked = make_due_reminder(sms_blocked_at="2026-10-30T08:00:00Z")
        mock_schedule_repo.get_assignments_due_for_reminder.return_value = [blocked]

        assert service.trigger_manually() == 0
        mock_sms_service.send_reminder.assert_not_called()
        mock_schedule_repo.mark_reminders_sent.assert_not_called()

    def test_no_due_reminders(self, service, mock_schedule_repo, mock_sms_service):
        mock_schedule_repo.get_assignments_due_for_reminder.return_value = []

        assert service.trigger_manually() == 0
        mock_sms_service.send_reminder.assert_not_called()


class TestTriggerForSchedule:
    def _schedule_with(self, assignments):
        schedule = make_due_assignment().schedules
        schedule.schedule_assignments = assignments
        return schedule

    def test_reminds_everyone_on_the_schedule(self, service, mock_schedule_repo, mock_sms_service):
        mock_schedule_repo.get_with_assignments.return_value = self._schedule_with(
            [make_due_assignment(), make_due_assignment()]
        )
        mock_sms_service.send_reminder.return_value = True

        assert service.trigger_for_schedule(uuid4()) == 2

    def test_reminds_everybody_without_exception(self, service, mock_schedule_repo, mock_sms_service):
        # The declined filter was this method's only one. A head re-sending after changing a
        # rota wants the whole team told, and there is no longer a state that opts anyone out.
        mock_schedule_repo.get_with_assignments.return_value = self._schedule_with(
            [make_due_assignment(), make_due_assignment(), make_due_assignment()]
        )
        mock_sms_service.send_reminder.return_value = True

        assert service.trigger_for_schedule(uuid4()) == 3

    def test_records_nothing_it_sends(self, service, mock_schedule_repo, mock_sms_service):
        # This send answers no particular lead time, so any days_before it recorded would be
        # invented — and an invented one lands on a rung that has not fired yet and cancels it,
        # silently, days later. A head re-sending after a change must not cost the team their
        # real reminder. Asserted so it is not "fixed" back into marking.
        mock_schedule_repo.get_with_assignments.return_value = self._schedule_with([make_due_assignment()])
        mock_sms_service.send_reminder.return_value = True

        assert service.trigger_for_schedule(uuid4()) == 1
        assert mock_schedule_repo.mark_reminders_sent.call_args.args[0] == []

    def test_returns_zero_for_an_unknown_schedule(self, service, mock_schedule_repo, mock_sms_service):
        mock_schedule_repo.get_with_assignments.return_value = None

        assert service.trigger_for_schedule(uuid4()) == 0
        mock_sms_service.send_reminder.assert_not_called()


class TestSchedulerLifecycle:
    def test_constructing_the_service_creates_no_scheduler(self, service):
        # The DI factory builds one of these per request to back the trigger endpoints. Creating
        # a BackgroundScheduler in __init__ leaked an idle one on every call.
        assert service.scheduler is None

    def test_start_registers_both_jobs(self, service):
        with patch("app.service.reminders.service.BackgroundScheduler") as mock_cls:
            service.start()
            scheduler = mock_cls.return_value
            job_ids = {call.kwargs["id"] for call in scheduler.add_job.call_args_list}
            assert job_ids == {"reminders", "assignment_notices"}
            scheduler.start.assert_called_once()

    def test_the_reminder_sweep_runs_every_fifteen_minutes(self, service):
        # Each rota picks its own hour and zone, so the job cannot run at one fixed hour: it sweeps
        # often and the RPC decides what is due. A fixed hour with no timezone is what texted people
        # at 2am, because APScheduler read it in the server's UTC.
        with patch("app.service.reminders.service.BackgroundScheduler") as mock_cls:
            service.start()
            jobs = {call.kwargs["id"]: call.kwargs for call in mock_cls.return_value.add_job.call_args_list}
            assert jobs["reminders"]["trigger"] == "cron"
            assert jobs["reminders"]["minute"] == "*/15"
            assert "hour" not in jobs["reminders"]

    def test_the_prompt_sweep_runs_in_the_church_timezone(self, mock_schedule_repo, mock_sms_service):
        service = ReminderService(
            schedule_repo=mock_schedule_repo,
            sms_service=mock_sms_service,
            worker_repo=MagicMock(spec=WorkerRepository),
            department_repo=MagicMock(),
            prompt_service=MagicMock(),
        )
        with patch("app.service.reminders.service.BackgroundScheduler") as mock_cls:
            service.start()
            jobs = {call.kwargs["id"]: call.kwargs for call in mock_cls.return_value.add_job.call_args_list}
            assert jobs["availability_prompts"]["timezone"] == settings.church_timezone
            assert jobs["availability_prompts"]["hour"] == settings.reminder_hour

    def test_stop_shuts_down_scheduler(self, service):
        with patch("app.service.reminders.service.BackgroundScheduler") as mock_cls:
            service.start()
            service.stop()
            mock_cls.return_value.shutdown.assert_called_once()

    def test_stop_is_a_noop_when_never_started(self, service):
        service.stop()  # must not raise — request-scoped instances never start a scheduler
        assert service.scheduler is None


def make_subteam(name: str, department_id) -> SubteamResponse:
    """A subteam as get_with_assignments embeds it on an assignment."""
    return SubteamResponse(id=uuid4(), name=name, department_id=department_id, created_at="2026-01-01T08:00:00Z")


class TestSubteamInTexts:
    """Which room or team within the department, so a worker knows where to go."""

    def test_the_notice_names_each_dates_subteam(
        self, service, mock_schedule_repo, mock_sms_service, mock_department_repo
    ):
        department_id, worker_id = uuid4(), uuid4()
        nursery = make_due_assignment(worker_id=worker_id, department_id=department_id, scheduled_date="2026-08-02")
        plain = make_due_assignment(worker_id=worker_id, department_id=department_id, scheduled_date="2026-08-09")
        mock_schedule_repo.get_assignments_due_for_notice.return_value = [nursery, plain]
        mock_schedule_repo.get_subteam_names_for_assignments.return_value = {nursery.id: "Nursery"}
        mock_department_repo.get_by_id.side_effect = lambda did: make_department(did, "Children's Church")
        mock_sms_service.send_assignment_notice.return_value = True

        service.trigger_notices()

        assert mock_sms_service.send_assignment_notice.call_args.kwargs["duties"] == [
            ("Children's Church (Nursery)", "Sun 02 Aug at 09:00"),
            ("Children's Church", "Sun 09 Aug at 09:00"),
        ]

    def test_the_reminder_sweep_looks_names_up_once_with_each_assignment_once(
        self, service, mock_schedule_repo, mock_sms_service, mock_department_repo
    ):
        # One row per lead time, so the same assignment can be due twice in one run.
        worker_id = uuid4()
        first = make_due_reminder(worker_id=worker_id, scheduled_date="2026-08-02", days_before=7)
        again = first.model_copy(update={"days_before": 1})
        other = make_due_reminder(scheduled_date="2026-08-09")
        mock_schedule_repo.get_assignments_due_for_reminder.return_value = [first, again, other]
        mock_schedule_repo.get_subteam_names_for_assignments.return_value = {first.assignment_id: "Toddlers"}
        mock_department_repo.get_by_id.side_effect = lambda did: make_department(did, "Children's Church")
        mock_sms_service.send_reminder.return_value = True

        service.trigger_manually()

        mock_schedule_repo.get_subteam_names_for_assignments.assert_called_once()
        labels = {label for call in mock_sms_service.send_reminder.call_args_list for label, _ in call.kwargs["duties"]}
        assert labels == {"Children's Church (Toddlers)", "Children's Church"}

    def test_a_failed_name_lookup_still_sends(
        self, service, mock_schedule_repo, mock_sms_service, mock_department_repo
    ):
        # The subteam is context on the message; withholding the text over it would leave somebody untold.
        mock_schedule_repo.get_assignments_due_for_reminder.return_value = [make_due_reminder()]
        mock_schedule_repo.get_subteam_names_for_assignments.side_effect = RuntimeError("PostgREST down")
        mock_department_repo.get_by_id.side_effect = lambda did: make_department(did, "Ushering")
        mock_sms_service.send_reminder.return_value = True

        assert service.trigger_manually() == 1
        assert mock_sms_service.send_reminder.call_args.kwargs["duties"] == [("Ushering", "Sun 15 Mar at 09:00")]

    def test_remind_this_rota_uses_the_embedded_subteam(
        self, service, mock_schedule_repo, mock_sms_service, mock_department_repo
    ):
        department_id = uuid4()
        assignment = make_due_assignment(department_id=department_id)
        assignment.subteams = make_subteam("Nursery", department_id)
        schedule = assignment.schedules
        schedule.schedule_assignments = [assignment]
        mock_schedule_repo.get_with_assignments.return_value = schedule
        mock_department_repo.get_by_id.side_effect = lambda did: make_department(did, "Children's Church")
        mock_sms_service.send_reminder.return_value = True

        service.trigger_for_schedule(uuid4())

        assert mock_sms_service.send_reminder.call_args.kwargs["duties"] == [
            ("Children's Church (Nursery)", "Sun 15 Mar at 09:00")
        ]
        # Already embedded, so no batched lookup on this path.
        mock_schedule_repo.get_subteam_names_for_assignments.assert_not_called()


class TestTriggerForScheduleCooldown:
    def test_claims_the_schedule_cooldown_before_texting(self, service, mock_schedule_repo, mock_sms_service):
        schedule_id = uuid4()
        schedule = make_due_assignment().schedules
        schedule.schedule_assignments = [make_due_assignment()]
        mock_schedule_repo.get_with_assignments.return_value = schedule
        mock_sms_service.claim_manual_send.side_effect = TooManyRequestsError("again in 5 minutes")

        with pytest.raises(TooManyRequestsError):
            service.trigger_for_schedule(schedule_id)

        mock_sms_service.claim_manual_send.assert_called_once_with(f"schedule:{schedule_id}")
        mock_sms_service.send_reminder.assert_not_called()


class TestTriggerForScheduleRefusesDrafts:
    def test_a_draft_is_refused_before_the_cooldown_is_claimed(self, service, mock_schedule_repo, mock_sms_service):
        schedule = make_due_assignment(finalized_at=None).schedules
        schedule.schedule_assignments = [make_due_assignment()]
        mock_schedule_repo.get_with_assignments.return_value = schedule

        with pytest.raises(BadRequestError, match="draft"):
            service.trigger_for_schedule(uuid4())
        # Refusing must not spend the cooldown, or the head waits for nothing once they finalize.
        mock_sms_service.claim_manual_send.assert_not_called()
        mock_sms_service.send_reminder.assert_not_called()
