from datetime import date
from uuid import UUID

from fastapi import APIRouter, Depends, Query, status

from app.core.config import settings
from app.core.dependencies import (
    AdminUser,
    CurrentUser,
    HODUser,
    get_reminder_service,
    get_schedule_service,
    get_worker_service,
)
from app.core.exceptions import AppError, BadRequestError
from app.schemas.models import MessageResponse, TokenPayload
from app.schemas.schedules.models import (
    AssignableWorker,
    AssignmentResponse,
    AssignmentWorkerRequest,
    MonthActionResult,
    MonthlyScheduleCommitRequest,
    MonthlySchedulePreview,
    MonthlySchedulePreviewRequest,
    MonthlyScheduleResult,
    MonthRef,
    ReminderOptions,
    ScheduleCreate,
    ScheduleEditResult,
    ScheduleResponse,
    ScheduleStatus,
)
from app.service.reminders.service import ReminderService
from app.service.schedules.service import ScheduleService
from app.service.workers.service import WorkerService

router = APIRouter(prefix="/schedules", tags=["schedules"])


# Declared before GET /{schedule_id}, which would otherwise read "reminder-options" as a UUID and 422.
@router.get("/reminder-options", response_model=ReminderOptions)
def get_reminder_options(_: TokenPayload = HODUser) -> ReminderOptions:
    """The window and defaults the generate forms offer for a rota's reminder time."""
    return ReminderOptions(
        earliest_hour=settings.reminder_earliest_hour,
        latest_hour=settings.reminder_latest_hour,
        default_hour=settings.reminder_hour,
        default_timezone=settings.church_timezone,
    )


@router.get("/departments/{department_id}", response_model=list[ScheduleResponse])
def list_schedules_by_department(
    department_id: UUID,
    from_date: date | None = Query(None, alias="from", description="Inclusive lower bound on scheduled_date"),
    to_date: date | None = Query(None, alias="to", description="Inclusive upper bound on scheduled_date"),
    schedule_status: ScheduleStatus | None = Query(
        None, alias="status", description="draft or final; both when omitted"
    ),
    token: TokenPayload = HODUser,
    service: ScheduleService = Depends(get_schedule_service),
    worker_service: WorkerService = Depends(get_worker_service),
) -> list[ScheduleResponse]:
    """List a department's schedules, optionally bounded to a date range (e.g. one month).

    For that department's heads: every assignment embeds the worker's phone and email. A plain
    worker reads their own duties through /schedules/workers/{id}/assignments instead.
    """
    worker_service.authorize_create_assignment(token, department_id)
    return service.get_schedules_by_department(department_id, from_date, to_date, schedule_status)


# ----------------------------------------------------------------
# Drafts
#
# A draft texts nobody. Finalizing is what publishes it; the notice sweep then texts everybody
# on it within notice_interval_minutes, one message per person.
# ----------------------------------------------------------------


@router.post("/departments/{department_id}/finalize-month", response_model=MonthActionResult)
def finalize_month(
    department_id: UUID,
    data: MonthRef,
    token: TokenPayload = HODUser,
    service: ScheduleService = Depends(get_schedule_service),
    worker_service: WorkerService = Depends(get_worker_service),
) -> MonthActionResult:
    """Finalize every draft the department has in one month."""
    worker_service.authorize_create_assignment(token, department_id)
    return service.finalize_month(department_id, data, token.email)


@router.delete("/departments/{department_id}/month", response_model=MonthActionResult)
def delete_month(
    department_id: UUID,
    year: int = Query(ge=2020, le=2100),
    month: int = Query(ge=1, le=12),
    schedule_status: ScheduleStatus = Query(alias="status"),
    token: TokenPayload = HODUser,
    service: ScheduleService = Depends(get_schedule_service),
    worker_service: WorkerService = Depends(get_worker_service),
) -> MonthActionResult:
    """Delete a month's drafts, or its upcoming finalized rotas (texting whoever had been told)."""
    worker_service.authorize_create_assignment(token, department_id)
    return service.delete_month(department_id, MonthRef(year=year, month=month), schedule_status)


@router.post("/{schedule_id}/finalize", response_model=ScheduleResponse)
def finalize_schedule(
    schedule_id: UUID,
    token: TokenPayload = HODUser,
    service: ScheduleService = Depends(get_schedule_service),
    worker_service: WorkerService = Depends(get_worker_service),
) -> ScheduleResponse:
    """Finalize one draft rota."""
    worker_service.authorize_create_assignment(token, service.get_schedule(schedule_id).department_id)
    return service.finalize_schedule(schedule_id, token.email)


@router.get("/{schedule_id}", response_model=ScheduleResponse)
def get_schedule(
    schedule_id: UUID,
    token: TokenPayload = HODUser,
    service: ScheduleService = Depends(get_schedule_service),
    worker_service: WorkerService = Depends(get_worker_service),
) -> ScheduleResponse:
    schedule = service.get_schedule(schedule_id)
    worker_service.authorize_create_assignment(token, schedule.department_id)
    return schedule


@router.post(
    "/generate",
    response_model=ScheduleResponse,
    status_code=status.HTTP_201_CREATED,
)
def generate_schedule(
    data: ScheduleCreate,
    token: TokenPayload = HODUser,
    service: ScheduleService = Depends(get_schedule_service),
    worker_service: WorkerService = Depends(get_worker_service),
) -> ScheduleResponse:
    """
    Generates a schedule for a single event using round-robin assignment.
    Requires HOD or admin role.
    """
    worker_service.authorize_create_assignment(token, data.department_id)
    if token.email is None:
        raise BadRequestError("User email is required to create schedule")
    schedule = service.generate_schedule(data, created_by=token.email)
    if schedule is None:
        raise AppError("Failed to generate schedule")
    return schedule


@router.post("/generate-month/preview", response_model=MonthlySchedulePreview)
def preview_monthly_schedule(
    data: MonthlySchedulePreviewRequest,
    token: TokenPayload = HODUser,
    service: ScheduleService = Depends(get_schedule_service),
    worker_service: WorkerService = Depends(get_worker_service),
) -> MonthlySchedulePreview:
    """
    Plan a whole month's rota without saving anything.

    Expands the chosen weekdays across the month and balances assignments over every
    date, so nobody serves twice before everyone has served once. Requires HOD or admin.
    """
    worker_service.authorize_create_assignment(token, data.department_id)
    return service.preview_monthly_schedule(data)


@router.post(
    "/generate-month",
    response_model=MonthlyScheduleResult,
    status_code=status.HTTP_201_CREATED,
)
def generate_monthly_schedule(
    data: MonthlyScheduleCommitRequest,
    token: TokenPayload = HODUser,
    service: ScheduleService = Depends(get_schedule_service),
    worker_service: WorkerService = Depends(get_worker_service),
) -> MonthlyScheduleResult:
    """
    Save the month reviewed via the preview endpoint.

    Takes the approved per-date worker selection verbatim, so manual swaps are kept.
    Dates that gained a schedule since the preview come back as skipped rather than
    failing the run. Requires HOD or admin role.
    """
    worker_service.authorize_create_assignment(token, data.department_id)
    if token.email is None:
        raise BadRequestError("User email is required to create schedule")
    return service.commit_monthly_schedule(data, created_by=token.email)


# ----------------------------------------------------------------
# Editing a generated rota
#
# ROUTE ORDER: the DELETE below must stay ahead of DELETE /{schedule_id}. FastAPI matches in
# declaration order, so the other way round "assignments" is parsed as a schedule uuid and
# every removal 422s.
# ----------------------------------------------------------------


@router.get("/{schedule_id}/assignable-workers", response_model=list[AssignableWorker])
def list_assignable_workers(
    schedule_id: UUID,
    token: TokenPayload = HODUser,
    service: ScheduleService = Depends(get_schedule_service),
    worker_service: WorkerService = Depends(get_worker_service),
) -> list[AssignableWorker]:
    """Who may still be added to this rota, and the subteam each would land in.

    Behind the same gate as the add itself: this is the department's roster minus the people
    already serving, which is not something a plain worker should be able to enumerate.
    """
    worker_service.authorize_create_assignment(token, service.get_schedule(schedule_id).department_id)
    return service.get_assignable_workers(schedule_id)


@router.post(
    "/{schedule_id}/assignments",
    response_model=ScheduleEditResult,
    status_code=status.HTTP_201_CREATED,
)
def add_assignment(
    schedule_id: UUID,
    data: AssignmentWorkerRequest,
    token: TokenPayload = HODUser,
    service: ScheduleService = Depends(get_schedule_service),
    worker_service: WorkerService = Depends(get_worker_service),
) -> ScheduleEditResult:
    """Put another worker on a generated rota, and text them."""
    worker_service.authorize_create_assignment(token, service.get_schedule(schedule_id).department_id)
    return service.add_assignment(schedule_id, data.worker_id)


@router.patch("/assignments/{assignment_id}/worker", response_model=ScheduleEditResult)
def replace_assignment_worker(
    assignment_id: UUID,
    data: AssignmentWorkerRequest,
    token: TokenPayload = HODUser,
    service: ScheduleService = Depends(get_schedule_service),
    worker_service: WorkerService = Depends(get_worker_service),
) -> ScheduleEditResult:
    """Swap one worker out of a duty and another in. Both are texted."""
    assignment = service.get_assignment(assignment_id)
    worker_service.authorize_create_assignment(token, service.get_schedule(assignment.schedule_id).department_id)
    return service.replace_assignment_worker(assignment_id, data.worker_id)


@router.delete("/assignments/{assignment_id}", response_model=ScheduleEditResult)
def remove_assignment(
    assignment_id: UUID,
    token: TokenPayload = HODUser,
    service: ScheduleService = Depends(get_schedule_service),
    worker_service: WorkerService = Depends(get_worker_service),
) -> ScheduleEditResult:
    """Take a worker off a rota and text them.

    Returns the schedule rather than 204: a removal can leave the rota short, and the warning
    saying so is the whole reason a head is told anything at all.
    """
    assignment = service.get_assignment(assignment_id)
    worker_service.authorize_create_assignment(token, service.get_schedule(assignment.schedule_id).department_id)
    return service.remove_assignment(assignment_id)


@router.delete("/{schedule_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_schedule(
    schedule_id: UUID,
    token: TokenPayload = HODUser,
    service: ScheduleService = Depends(get_schedule_service),
    worker_service: WorkerService = Depends(get_worker_service),
) -> None:
    worker_service.authorize_create_assignment(token, service.get_schedule(schedule_id).department_id)
    service.delete_schedule(schedule_id)


@router.get("/workers/{worker_id}/assignments", response_model=list[AssignmentResponse])
def get_worker_assignments(
    worker_id: UUID,
    token: TokenPayload = CurrentUser,
    service: ScheduleService = Depends(get_schedule_service),
    worker_service: WorkerService = Depends(get_worker_service),
) -> list[AssignmentResponse]:
    """A worker's own duties, or those of somebody the caller manages.

    Scoped like every other read of another person's record: this used to accept any logged-in
    user, so swapping the uuid in the path returned anybody's whole assignment history.
    """
    worker_service.authorize_view_worker(token, worker_id)
    return service.get_worker_assignments(worker_id)


@router.patch(
    "/assignments/{assignment_id}/role",
    response_model=AssignmentResponse,
)
def update_assignment_role(
    assignment_id: UUID,
    department_role_id: UUID | None = None,
    token: TokenPayload = HODUser,
    service: ScheduleService = Depends(get_schedule_service),
    worker_service: WorkerService = Depends(get_worker_service),
) -> AssignmentResponse:
    """Override the department role on an assignment (omit department_role_id to clear)."""
    assignment = service.get_assignment(assignment_id)
    worker_service.authorize_create_assignment(token, service.get_schedule(assignment.schedule_id).department_id)
    return service.update_assignment_role(assignment_id, department_role_id)


@router.post("/reminders/trigger", response_model=MessageResponse)
def trigger_reminders(
    # Church-wide: it sweeps every department's due reminders, so it is not one head's to run.
    _: TokenPayload = AdminUser,
    reminder_service: ReminderService = Depends(get_reminder_service),
) -> MessageResponse:
    """Manually trigger the reminder job — useful for testing."""
    # Workers, not reminders: a person's due duties go out as one message however many lead
    # times fall today, so counting messages is the only count that matches a phone.
    reminded = reminder_service.trigger_manually()
    return MessageResponse(message=f"Reminded {reminded} worker(s)")


@router.post("/notices/trigger", response_model=MessageResponse)
def trigger_notices(
    _: TokenPayload = AdminUser,
    reminder_service: ReminderService = Depends(get_reminder_service),
) -> MessageResponse:
    """Send any outstanding "you have been scheduled" notices now, rather than waiting for the job."""
    notified = reminder_service.trigger_notices()
    return MessageResponse(message=f"Notified {notified} worker(s)")


@router.post("/{schedule_id}/reminders/trigger", response_model=MessageResponse)
def send_reminders_for_schedule(
    schedule_id: UUID,
    token: TokenPayload = HODUser,
    reminder_service: ReminderService = Depends(get_reminder_service),
    service: ScheduleService = Depends(get_schedule_service),
    worker_service: WorkerService = Depends(get_worker_service),
) -> MessageResponse:
    """Manually trigger reminders for a specific schedule. Rate-limited per schedule; see SMSService."""
    worker_service.authorize_create_assignment(token, service.get_schedule(schedule_id).department_id)
    reminded = reminder_service.trigger_for_schedule(schedule_id)
    return MessageResponse(message=f"Reminded {reminded} worker(s) for schedule {schedule_id}")
