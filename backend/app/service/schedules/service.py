import calendar
from dataclasses import dataclass
from datetime import date
from typing import Any
from uuid import UUID

from postgrest.exceptions import APIError

from app.core.exceptions import BadRequestError, ConflictError, NotFoundError
from app.core.logging import get_logger
from app.repository.availabilities.repository import AvailabilityRepository
from app.repository.department_roles.repository import DepartmentRoleRepository
from app.repository.departments.repository import DepartmentRepository
from app.repository.repository import UNIQUE_VIOLATION
from app.repository.schedules import queries as q
from app.repository.schedules.repository import ScheduleRepository
from app.repository.subteams.repository import SubteamRepository
from app.repository.worker_leave.repository import WorkerLeaveRepository
from app.repository.workers.repository import WorkerRepository
from app.schemas.department_roles.models import DepartmentRoleResponse
from app.schemas.models import AvailabilityType, DayOfWeek
from app.schemas.monthly_leads.models import first_of_month
from app.schemas.schedules.models import (
    AssignableWorker,
    AssignmentResponse,
    DatePlan,
    DatePlanStatus,
    DateSelection,
    MonthActionResult,
    MonthlyScheduleCommitRequest,
    MonthlySchedulePreview,
    MonthlySchedulePreviewRequest,
    MonthlyScheduleResult,
    MonthRef,
    PlannedAssignment,
    PlannedGroup,
    Schedule,
    ScheduleBase,
    ScheduleCreate,
    ScheduleEditResult,
    ScheduleResponse,
    ScheduleStatus,
    ScopeType,
    SkippedDate,
)
from app.schemas.subteams.models import SubteamResponse
from app.schemas.workers.models import Worker, WorkerResponse
from app.service.monthly_leads.service import MonthlyLeadService
from app.service.schedules.planner import ORDINARY, GroupContext, PlanContext, RoleQuota, plan_month
from app.service.sms.service import SendResult, SMSService
from app.service.special_services.rules import db_day_of_week
from app.service.special_services.service import SpecialServiceService
from app.service.subteams.service import staffing_band

logger = get_logger(__name__)


@dataclass
class ScopeGroup:
    """One roster to staff, with the band it has to fill on each date.

    `subteam` is None for the department-only roster (workers in no subteam).
    """

    subteam: SubteamResponse | None
    min_workers: int
    max_workers: int
    workers: list[Worker]

    @property
    def key(self) -> str:
        """Stable identity used to match planner results back to this group."""
        return str(self.subteam.id) if self.subteam else ""


def _active(workers: list[WorkerResponse]) -> list[Worker]:
    """Narrow a repository response to active workers as plain `Worker` models."""
    return [worker for w in workers if (worker := Worker(**w.model_dump())).is_active]


def _scope_description(scope: ScopeType) -> str:
    """Human-readable scope name, used in error messages."""
    return {
        ScopeType.SUBTEAM: "subteam",
        ScopeType.DEPARTMENT_ONLY: "department (department-only workers)",
        ScopeType.DEPARTMENT_ALL: "department",
    }.get(scope, "scope")


@dataclass(frozen=True)
class _Conflicts:
    """What `_conflicts` found for one date: who is busy elsewhere, who is the month's lead, who is away."""

    busy: set[UUID]
    lead_ids: set[UUID]
    lead_title: str | None
    unavailable: set[UUID]


def _subteam_for_assignment(
    subteams: dict[UUID, UUID | None], worker_id: UUID, schedule_subteam_id: str | None
) -> str | None:
    """The subteam to stamp on an assignment row.

    Only DEPARTMENT_ALL populates `subteams` per worker; every other scope falls back to
    the schedule's own subteam (or None).
    """
    if worker_id not in subteams:
        return schedule_subteam_id
    resolved = subteams[worker_id]
    return str(resolved) if resolved else None


def _schedule_row(
    data: ScheduleBase,
    *,
    scheduled_date: date,
    subteam_id: str | None,
    min_workers: int,
    max_workers: int,
    special_service_name: str | None,
    created_by: UUID,
) -> dict[str, Any]:
    """The `schedules` row both generators insert, single-date and monthly.

    The band and the special-service name are frozen here rather than re-read on every render:
    the department's numbers may change before this date comes round, and the name has to survive
    a rename and the rule being deleted, because it is what the fairness tally counts and the
    export prints.
    """
    return {
        q.Columns.DEPARTMENT_ID: str(data.department_id),
        q.Columns.SUBTEAM_ID: subteam_id,
        q.Columns.TITLE: data.title,
        q.Columns.SCHEDULED_DATE: scheduled_date.isoformat(),
        q.Columns.START_TIME: data.start_time.isoformat(),
        q.Columns.END_TIME: data.end_time.isoformat(),
        q.Columns.NOTES: data.notes,
        q.Columns.REMINDER_DAYS_BEFORE: data.reminder_days_before,
        q.Columns.REMINDER_HOUR: data.reminder_hour,
        q.Columns.REMINDER_TIMEZONE: data.reminder_timezone,
        q.Columns.MIN_WORKERS: min_workers,
        q.Columns.MAX_WORKERS: max_workers,
        q.Columns.SPECIAL_SERVICE_NAME: special_service_name,
        q.Columns.CREATED_BY: str(created_by),
    }


def _assignment_row(
    schedule_id: UUID, worker_id: UUID, subteam_id: UUID | str | None, role_id: UUID | None
) -> dict[str, Any]:
    """One `schedule_assignments` row, as generation and a hand-made add both insert it."""
    return {
        q.AssignmentColumns.SCHEDULE_ID: str(schedule_id),
        q.AssignmentColumns.WORKER_ID: str(worker_id),
        q.AssignmentColumns.SUBTEAM_ID: str(subteam_id) if subteam_id else None,
        q.AssignmentColumns.DEPARTMENT_ROLE_ID: str(role_id) if role_id else None,
    }


def _scope_of(schedule: ScheduleResponse) -> ScopeType:
    """Work out which scope a generated schedule was made with.

    The row records only `subteam_id`, not the `ScopeType` that produced it, and the edit paths
    need the scope to decide who may be added. A subteam id pins it; otherwise the assignments
    tell the two department scopes apart, because only DEPARTMENT_ALL stamps a subteam onto the
    rows of a schedule that has none of its own.

    The one ambiguous case is a department-wide rota whose every pick happened to be a worker in
    no subteam, which reads back as DEPARTMENT_ONLY. That narrows who may be added rather than
    widening it, so the failure is a head being told somebody is not eligible — visible and
    correctable — instead of a Seekers worker silently appearing on the wrong rota.

    Args:
        schedule: The schedule being edited, with its assignments embedded.

    Returns:
        ScopeType: The scope this rota was generated under.
    """
    if schedule.subteam_id is not None:
        return ScopeType.SUBTEAM
    if any(a.subteam_id is not None for a in schedule.schedule_assignments):
        return ScopeType.DEPARTMENT_ALL
    return ScopeType.DEPARTMENT_ONLY


def _describe_when(schedule: Schedule) -> str:
    """Render a duty for an SMS, e.g. "Sun 02 Aug at 09:00".

    Deliberately the same string `ReminderService._describe` builds, and deliberately a second
    copy of one line: the alternative is the schedules service importing the reminder service
    for a strftime call. Keep them identical — a worker reading a notice and a cancellation
    about the same date should not have to reconcile two formats.
    """
    return f"{schedule.scheduled_date.strftime('%a %d %b')} at {schedule.start_time.strftime('%H:%M')}"


def _blocked_warning(name: str) -> str:
    """The warning for a worker whose number Twilio has refused for good (see `SMSService.send_sms`).

    Raised both before a send, when the block is already recorded, and after one that discovered
    it, so the head hears the same sentence either way.
    """
    return f"{name} cannot receive texts from us, so they have not been told. Let them know another way."


def _last_day_of_month(year: int, month: int) -> date:
    return date(year, month, calendar.monthrange(year, month)[1])


def _dates_in_month(year: int, month: int, days_of_week: list[DayOfWeek]) -> list[date]:
    """Every date in the month falling on one of the given weekdays, ascending.

    DayOfWeek.to_number() is 0=Sunday (the DB convention); Python's weekday() is
    0=Monday, hence the shift.
    """
    wanted = {day.to_number() for day in days_of_week}
    last_day = _last_day_of_month(year, month).day
    return [
        candidate for day in range(1, last_day + 1) if db_day_of_week(candidate := date(year, month, day)) in wanted
    ]


def _streaks_from(rosters: dict[str, dict[date, set[UUID]]], worker_ids: list[UUID]) -> dict[tuple[UUID, str], int]:
    """How many of each kind's latest consecutive services each worker served.

    Walks each kind's dates newest first and counts until the worker misses one, which is
    the state `plan_month` then carries forward. Read off the history already in hand
    rather than stored: a run is only ever the tail of what the rota already says, and a
    column would be one more thing for an edited assignment to leave stale.

    Seeding this matters more than it looks. A month is planned in its own call, so without
    it every month would start believing nobody had served anything recently, and the
    spacing would reset at each January — exactly where a monthly special's run continues.

    Args:
        rosters: kind -> date -> the workers who served it.
        worker_ids: The workers to compute runs for.

    Returns:
        dict[tuple[UUID, str], int]: (worker, kind) -> run length. Absent means zero.
    """
    streaks: dict[tuple[UUID, str], int] = {}
    for kind, by_date in rosters.items():
        newest_first = sorted(by_date, reverse=True)
        for worker_id in worker_ids:
            run = 0
            for served_date in newest_first:
                if worker_id not in by_date[served_date]:
                    break
                run += 1
            if run:
                streaks[(worker_id, kind)] = run
    return streaks


class ScheduleService:
    def __init__(
        self,
        schedule_repo: ScheduleRepository,
        worker_repo: WorkerRepository,
        department_repo: DepartmentRepository,
        subteam_repo: SubteamRepository,
        availability_repo: AvailabilityRepository,
        department_role_repo: DepartmentRoleRepository,
        leave_repo: WorkerLeaveRepository,
        sms_service: SMSService,
        special_service_service: SpecialServiceService,
        monthly_lead_service: MonthlyLeadService,
    ) -> None:
        self.schedule_repo = schedule_repo
        self.worker_repo = worker_repo
        self.department_repo = department_repo
        self.subteam_repo = subteam_repo
        self.availability_repo = availability_repo
        self.leave_repo = leave_repo
        self.department_role_repo = department_role_repo
        # Editing a rota texts both people affected inline, rather than leaving it to the
        # sweep: the head is standing in front of them, and a cancellation has no row left
        # for a sweep to find.
        self.sms_service = sms_service
        # Which dates are bigger than an ordinary service. Resolved once per planning run and
        # passed into the context, so a preview and the commit that follows it cannot
        # disagree about which Sundays were special.
        self.special_service_service = special_service_service
        # A department's leads for a month serve every service in that role, so generation
        # leaves them off that department's rota for the month.
        self.monthly_lead_service = monthly_lead_service

        # bind the logger to the service name for structured logging
        self.logger = logger.bind(service="ScheduleService")

    def get_schedule(self, schedule_id: UUID) -> ScheduleResponse:
        """The schedule with its assignments, or `NotFoundError`.

        The edit paths call this again after every write: the caller replaces its whole copy of the
        schedule, and a PostgREST write returns base-table columns with none of the embeds it renders.
        """
        log = self.logger.bind(method="get_schedule", schedule_id=str(schedule_id))
        schedule = self.schedule_repo.get_with_assignments(schedule_id)
        if not schedule:
            log.warning("schedule_not_found")
            raise NotFoundError(f"Schedule {schedule_id} not found")
        return schedule

    def get_schedules_by_department(
        self,
        department_id: UUID,
        from_date: date | None = None,
        to_date: date | None = None,
        status: ScheduleStatus | None = None,
    ) -> list[ScheduleResponse]:
        # bind the method and department_id for better traceability in logs
        log = self.logger.bind(method="get_schedules_by_department", department_id=str(department_id))
        if from_date and to_date and from_date > to_date:
            raise BadRequestError("'from' must not be after 'to'")
        schedules = self.schedule_repo.get_by_department(department_id, from_date, to_date, status=status)
        log.info(
            "fetched_schedules_by_department",
            count=len(schedules),
        )
        return schedules

    def get_worker_assignments(self, worker_id: UUID) -> list[AssignmentResponse]:
        log = self.logger.bind(method="get_worker_assignments", worker_id=str(worker_id))
        log.info("fetching_worker_assignments")
        return self.schedule_repo.get_assignments_for_worker(worker_id)

    def generate_schedule(self, data: ScheduleCreate, created_by: str) -> ScheduleResponse | None:
        """Generate one date's rota.

        Runs through the same `plan_month` the monthly path uses, with a one-date list. Two
        implementations of "whose turn is it" had drifted apart in every dimension that
        matters — the old single-date sort had no tiebreaker (so two runs could legitimately
        pick different people), no month-count term (so three ad-hoc dates in one month went
        to overlapping people), and issued one history query per worker from inside the sort
        key. Every selection rule now lives in the planner, gets written once, and is tested
        there without a single mock.

        Args:
            data: What to schedule, for whom, and when.
            created_by: Email of the signed-in user, recorded as the schedule's author.

        Returns:
            ScheduleResponse | None: The created schedule with its assignments embedded.

        Raises:
            ConflictError: If a schedule already exists for this department/date/subteam.
            BadRequestError: If the scope has no workers, or none of them can serve that day.
            NotFoundError: If the department, subteam, or the author's worker record is missing.
        """
        log = self.logger.bind(
            method="generate_schedule",
            department_id=str(data.department_id),
            scope=data.scope.value,
            subteam_id=str(data.subteam_id) if data.subteam_id else None,
            scheduled_date=data.scheduled_date.isoformat(),
        )
        log.info("schedule_generation_started")

        # Kept ahead of the planner rather than left to its SKIPPED_EXISTING: this message
        # names the existing schedule's id, which is what the frontend offers a link to.
        check_subteam_id = data.subteam_id if data.scope == ScopeType.SUBTEAM else None
        existing_schedule = self.schedule_repo.get_existing_schedule(
            data.department_id, data.scheduled_date, check_subteam_id
        )
        if existing_schedule:
            scope_description = "subteam" if existing_schedule.subteam_id else "department"
            raise ConflictError(
                f"A schedule already exists for this {scope_description} on {data.scheduled_date.isoformat()}. "
                f"Please edit or delete the existing schedule (ID: {existing_schedule.id}) instead."
            )

        groups = self._resolve_scope_groups(data.department_id, data.scope, data.subteam_id)
        min_workers = sum(g.min_workers for g in groups)
        max_workers = sum(g.max_workers for g in groups)

        log.info(
            "scope_groups_resolved",
            groups=len(groups),
            min_workers=min_workers,
            max_workers=max_workers,
            eligible_workers=sum(len(g.workers) for g in groups),
        )

        if not any(g.workers for g in groups):
            raise BadRequestError(f"No workers found for this {_scope_description(data.scope)}")

        scheduled_date = data.scheduled_date
        # One date, but resolved through the same call the month path uses so a lone
        # Sunday generated by hand is judged special on exactly the same rules.
        special_dates = self.special_service_service.get_special_dates(scheduled_date, scheduled_date)
        context = self._build_plan_context(
            groups=groups,
            department_id=data.department_id,
            scope=data.scope,
            subteam_id=data.subteam_id,
            dates=[scheduled_date],
            # The month around the date, so the fairness count sees the rest of it. Generating
            # three ad-hoc dates in one month now spreads them rather than reusing the same
            # people, which the old per-date sort could not do.
            month_start=scheduled_date.replace(day=1),
            month_end=_last_day_of_month(scheduled_date.year, scheduled_date.month),
            special_dates=special_dates,
        )
        plan = plan_month([scheduled_date], context)[0]

        if plan.status == DatePlanStatus.SKIPPED_NO_WORKERS:
            # The planner's message separates unavailable from already-scheduled, which the
            # hand-rolled one this replaced did not.
            raise BadRequestError(plan.message or f"No available workers found for {scheduled_date}")
        if plan.status == DatePlanStatus.SKIPPED_EXISTING:
            # Unreachable — the pre-check above already raised. Defensive, and loud if the two
            # ever disagree about what "already exists" means.
            raise ConflictError(plan.message or "A schedule already exists for this date.")

        workers_by_id = {w.id: w for group in groups for w in group.workers}
        selected: list[Worker] = []
        selected_subteams: dict[UUID, UUID | None] = {}
        subteam_by_key = {g.key: g.subteam for g in groups}
        for group_plan in plan.groups:
            subteam = subteam_by_key.get(group_plan.key)
            for worker_id in group_plan.selected:
                selected.append(workers_by_id[worker_id])
                selected_subteams[worker_id] = subteam.id if subteam else None

        if plan.status == DatePlanStatus.UNDERSTAFFED:
            # Created anyway. A head generating one date wants the rota even when it is short —
            # a partial rota they can fill by hand beats no rota at all.
            log.warning("schedule_understaffed", message=plan.message, selected=len(selected))

        created_by_user = self.worker_repo.get_by_email(created_by)
        if not created_by_user:
            raise NotFoundError(f"User with email {created_by} not found")

        # Only SUBTEAM scope pins the schedule to a subteam; the others are department-level.
        schedule_subteam_id = str(data.subteam_id) if data.scope == ScopeType.SUBTEAM else None

        schedule = self.schedule_repo.create(
            _schedule_row(
                data,
                scheduled_date=scheduled_date,
                subteam_id=schedule_subteam_id,
                min_workers=min_workers,
                max_workers=max_workers,
                special_service_name=special_dates.get(scheduled_date),
                created_by=created_by_user.id,
            )
        )

        # Auto-fill each assignment's role from the worker's standing department role.
        # The HOD can override an individual assignment's role later via update_assignment_role.
        worker_roles = self._resolve_worker_roles([w.id for w in selected], data.department_id)
        log.info("worker_roles_resolved", count=len(worker_roles))

        assignments = [
            _assignment_row(
                schedule.id,
                worker.id,
                # The group already told us which subteam each worker fills.
                _subteam_for_assignment(selected_subteams, worker.id, schedule_subteam_id),
                role.id if (role := worker_roles.get(worker.id)) else None,
            )
            for worker in selected
        ]
        self.schedule_repo.bulk_create_assignments(assignments)

        log.info(
            "schedule_generation_completed",
            schedule_id=str(schedule.id),
            assignments_created=len(assignments),
        )

        return self.schedule_repo.get_with_assignments(schedule.id)

    def department_for_schedule(self, schedule_id: UUID) -> UUID:
        """Which department a rota belongs to, so the router can authorize against it.

        Reads the bare row: `get_schedule` embeds every assignment and worker, which authorization
        does not need. Mirrors `AttendanceService.department_for_schedule`.

        Raises:
            NotFoundError: If the schedule is gone.
        """
        schedule = self.schedule_repo.get_by_id(schedule_id)
        if not schedule:
            raise NotFoundError(f"Schedule {schedule_id} not found")
        return schedule.department_id

    def department_for_assignment(self, assignment_id: UUID) -> UUID:
        """Which department's rota a duty sits on, in one read, so the router can authorize.

        Raises:
            NotFoundError: If the assignment or its schedule is gone.
        """
        assignment = self.schedule_repo.get_assignment_with_schedule(assignment_id)
        if not assignment or not assignment.schedules:
            raise NotFoundError(f"Assignment {assignment_id} not found")
        return assignment.schedules.department_id

    def get_assignment(self, assignment_id: UUID) -> AssignmentResponse:
        """Fetch one assignment, with its worker, subteam and role embedded.

        Exists so the router can authorize against the assignment's owner without reaching past
        the service for it.

        Args:
            assignment_id: The assignment to fetch.

        Returns:
            AssignmentResponse: The assignment.

        Raises:
            NotFoundError: If no assignment has that id.
        """
        assignment = self.schedule_repo.get_assignment_by_id(assignment_id)
        if not assignment:
            self.logger.bind(method="get_assignment", assignment_id=str(assignment_id)).warning("assignment_not_found")
            raise NotFoundError(f"Assignment {assignment_id} not found")
        return assignment

    def update_assignment_role(self, assignment_id: UUID, department_role_id: UUID | None) -> AssignmentResponse:
        """Override the department role on a schedule assignment.

        Validates that the role (when provided) belongs to the same department as the
        assignment's schedule, preventing a role from another department being applied.

        Args:
            assignment_id: Unique identifier of the assignment to update.
            department_role_id: The role to set, or None to clear it.

        Returns:
            AssignmentResponse: The updated assignment.

        Raises:
            NotFoundError: If the assignment, its schedule, or the role is not found.
            BadRequestError: If the role belongs to a different department.
        """
        log = self.logger.bind(
            method="update_assignment_role",
            assignment_id=str(assignment_id),
            department_role_id=str(department_role_id) if department_role_id else None,
        )

        assignment = self.get_assignment(assignment_id)

        if department_role_id is not None:
            schedule = self.schedule_repo.get_by_id(assignment.schedule_id)
            if not schedule:
                log.warning("schedule_not_found", schedule_id=str(assignment.schedule_id))
                raise NotFoundError(f"Schedule {assignment.schedule_id} not found")

            role = self.department_role_repo.get_by_id(department_role_id)
            if not role:
                log.warning("role_not_found")
                raise NotFoundError(f"Department role {department_role_id} not found")
            if role.department_id != schedule.department_id:
                log.warning("role_department_mismatch", role_department_id=str(role.department_id))
                raise BadRequestError("Role does not belong to the schedule's department")

        updated = self.schedule_repo.update_assignment_role(assignment_id, department_role_id)
        if not updated:
            log.warning("assignment_not_found")
            raise NotFoundError(f"Assignment {assignment_id} not found")
        log.info("assignment_role_updated")
        return updated

    # ----------------------------------------------------------------
    # Editing a generated rota
    #
    # A generated rota is almost right and then somebody pulls out. Until these three
    # methods the only repair was to delete the schedule and regenerate it, which throws
    # away every manual correction on it and re-texts the whole team.
    #
    # The shared stance: an edit that makes the rota *worse* is still allowed, with a
    # warning. A head recording what has actually happened must be able to, and refusing
    # leaves the rota saying something untrue — the same line `worker_leave` already takes,
    # where clashes are reported rather than enforced.
    # ----------------------------------------------------------------

    def get_assignable_workers(self, schedule_id: UUID) -> list[AssignableWorker]:
        """Everyone who may still be added to this rota, each with the subteam they would fill.

        Resolved through `_resolve_scope_groups` — the same call `_eligible_worker` checks
        against and generation staffs from — so the picker offers exactly the people an add
        would accept. Working it out on the frontend instead would mean a second copy of
        `_scope_of` and the department-only rule in JavaScript, which would drift: a
        DEPARTMENT_ONLY rota excludes everybody who is in a subteam, and a list that shows
        them anyway is a list of names that 400.

        Anyone already on the rota is left out, so the result doubles as the swap candidates:
        you cannot swap somebody for a person already serving that date.

        Args:
            schedule_id: The rota being edited.

        Returns:
            list[AssignableWorker]: Candidates free on the date first, then fairest first - fewest
                                    dates this month, then longest since they last served - each
                                    with those dates and, if they are not free, why not.

        Raises:
            NotFoundError: If the schedule or its department does not exist.
        """
        schedule = self.get_schedule(schedule_id)
        taken = {a.worker_id for a in schedule.schedule_assignments}
        groups = self._resolve_scope_groups(schedule.department_id, _scope_of(schedule), schedule.subteam_id)
        candidates = [
            AssignableWorker(worker=worker, subteam=group.subteam)
            for group in groups
            for worker in group.workers
            if worker.id not in taken
        ]

        # One query for everyone, the same history fetch generation uses - so the picker can say
        # who has served recently and put whoever has waited longest first.
        on = schedule.scheduled_date
        history = self.schedule_repo.get_assignment_history_for_workers(
            [c.worker.id for c in candidates], schedule.department_id
        )
        dates: dict[UUID, list[date]] = {}
        for assignment in history:
            if assignment.schedules is not None and assignment.schedules.scheduled_date is not None:
                dates.setdefault(assignment.worker_id, []).append(assignment.schedules.scheduled_date)
        for candidate in candidates:
            theirs = dates.get(candidate.worker.id, [])
            candidate.last_scheduled = max((d for d in theirs if d < on), default=None)
            candidate.next_scheduled = min((d for d in theirs if d > on), default=None)
            candidate.month_count = sum(1 for d in theirs if (d.year, d.month) == (on.year, on.month))

        reasons = self._unavailable_reasons([c.worker.id for c in candidates], schedule)
        for candidate in candidates:
            candidate.unavailable_reason = reasons.get(candidate.worker.id)

        # Free people first, then fairest first: fewest dates this month, then longest since they
        # last served. Somebody never scheduled leads. Name breaks ties so the order is stable
        # between opens.
        candidates.sort(
            key=lambda c: (
                c.unavailable_reason is not None,
                c.month_count,
                c.last_scheduled or date.min,
                c.worker.last_name.lower(),
                c.worker.first_name.lower(),
            )
        )
        return candidates

    def add_assignment(self, schedule_id: UUID, worker_id: UUID) -> ScheduleEditResult:
        """Put another worker on a generated rota.

        Their subteam and role come from their standing membership, exactly as generation
        resolves them — a head picks a person, not a slot, so they cannot accidentally file a
        Discovery worker under Seekers.

        Args:
            schedule_id: The rota to add to.
            worker_id: The worker to add.

        Returns:
            ScheduleEditResult: The re-read schedule, and anything the head should know.

        Raises:
            NotFoundError: If the schedule or the worker does not exist.
            BadRequestError: If the worker is not an active member of the schedule's scope.
            ConflictError: If they are already on it, or it is already at its maximum.
        """
        log = self.logger.bind(method="add_assignment", schedule_id=str(schedule_id), worker_id=str(worker_id))
        schedule = self.get_schedule(schedule_id)

        if any(a.worker_id == worker_id for a in schedule.schedule_assignments):
            raise ConflictError("That worker is already on this rota.")
        # Judged against the band frozen on the row, which is the number every screen shows.
        # Re-deriving the department's current maximum would refuse an add at a figure nothing
        # on screen names; a rota planned for four is full at four however the department has
        # been reconfigured since. A row predating the band has no ceiling to enforce.
        if schedule.max_workers is not None and len(schedule.schedule_assignments) >= schedule.max_workers:
            raise ConflictError(
                f"This rota is already at its maximum of {schedule.max_workers}. "
                f"Take somebody off before adding another."
            )

        worker, subteam_id = self._eligible_worker(schedule, worker_id)
        role = self._resolve_worker_roles([worker_id], schedule.department_id).get(worker_id)
        # Before the write: afterwards the worker is on this rota, and the "another rota that day"
        # check would find them on it and warn on every single add.
        warnings = self._clash_warnings(worker, schedule)

        try:
            assignment = self.schedule_repo.create_assignment(
                _assignment_row(schedule_id, worker_id, subteam_id, role.id if role else None)
            )
        except APIError as error:
            # unique (schedule_id, worker_id). The pre-check above catches this in every
            # ordinary case; this is the backstop for two heads editing the same rota at once.
            if error.code == UNIQUE_VIOLATION:
                raise ConflictError("That worker is already on this rota.") from error
            raise

        warnings += self._announce_assignment(assignment.id, worker, schedule, subteam_id)
        log.info("assignment_added", assignment_id=str(assignment.id), warnings=len(warnings))
        return ScheduleEditResult(schedule=self.get_schedule(schedule_id), warnings=warnings)

    def replace_assignment_worker(self, assignment_id: UUID, worker_id: UUID) -> ScheduleEditResult:
        """Swap one worker out of a duty and another in.

        Both people are texted: the one coming off is told they are no longer scheduled, the
        one going on gets the ordinary "you have been scheduled" notice. A swap is the one edit
        where saying nothing leaves two people with the wrong idea.

        Args:
            assignment_id: The duty to hand over.
            worker_id: The worker taking it on.

        Returns:
            ScheduleEditResult: The re-read schedule, and anything the head should know.

        Raises:
            NotFoundError: If the assignment, its schedule, or the incoming worker is missing.
            BadRequestError: If the incoming worker is not an active member of the scope.
            ConflictError: If they are already on this rota.
        """
        log = self.logger.bind(
            method="replace_assignment_worker", assignment_id=str(assignment_id), worker_id=str(worker_id)
        )
        assignment = self.schedule_repo.get_assignment_with_schedule(assignment_id)
        if not assignment:
            log.warning("assignment_not_found")
            raise NotFoundError(f"Assignment {assignment_id} not found")

        outgoing = assignment.workers
        if worker_id == assignment.worker_id:
            raise ConflictError("That worker already holds this duty.")

        schedule = self.get_schedule(assignment.schedule_id)
        if any(a.worker_id == worker_id for a in schedule.schedule_assignments):
            raise ConflictError("That worker is already on this rota.")

        incoming, subteam_id = self._eligible_worker(schedule, worker_id)
        role = self._resolve_worker_roles([worker_id], schedule.department_id).get(worker_id)
        # Before the write, for the same reason as add_assignment.
        warnings = self._clash_warnings(incoming, schedule)

        try:
            self.schedule_repo.reassign_assignment(assignment_id, worker_id, subteam_id, role.id if role else None)
        except APIError as error:
            if error.code == UNIQUE_VIOLATION:
                raise ConflictError("That worker is already on this rota.") from error
            raise

        warnings += self._announce_assignment(assignment_id, incoming, schedule, subteam_id)
        if outgoing:
            warnings += self._announce_cancellation(outgoing, schedule)
        log.info("assignment_worker_replaced", warnings=len(warnings))
        return ScheduleEditResult(schedule=self.get_schedule(schedule.id), warnings=warnings)

    def remove_assignment(self, assignment_id: UUID) -> ScheduleEditResult:
        """Take a worker off a rota and tell them.

        **Never refuses.** Dropping below the minimum is a warning, not an error: a head
        recording that somebody has pulled out must be able to, and a rota that still lists
        them is worse than a short one that is true.

        Args:
            assignment_id: The duty to remove.

        Returns:
            ScheduleEditResult: The re-read schedule, and anything the head should know.

        Raises:
            NotFoundError: If the assignment or its schedule does not exist.
        """
        log = self.logger.bind(method="remove_assignment", assignment_id=str(assignment_id))
        assignment = self.schedule_repo.get_assignment_with_schedule(assignment_id)
        if not assignment:
            log.warning("assignment_not_found")
            raise NotFoundError(f"Assignment {assignment_id} not found")

        schedule = self.get_schedule(assignment.schedule_id)
        worker = assignment.workers

        self.schedule_repo.delete_assignment(assignment_id)

        warnings: list[str] = []
        remaining = len([a for a in schedule.schedule_assignments if a.id != assignment_id])
        if schedule.min_workers is not None and remaining < schedule.min_workers:
            short = schedule.min_workers - remaining
            warnings.append(f"This rota is now {short} short of the {schedule.min_workers} it was planned for.")
        if worker:
            warnings += self._announce_cancellation(worker, schedule)
        log.info("assignment_removed", remaining=remaining, warnings=len(warnings))
        return ScheduleEditResult(schedule=self.get_schedule(schedule.id), warnings=warnings)

    # ----------------------------------------------------------------
    # Edit helpers
    # ----------------------------------------------------------------

    def _eligible_worker(self, schedule: ScheduleResponse, worker_id: UUID) -> tuple[Worker, UUID | None]:
        """Check a worker may serve on this rota, and say which subteam they would fill.

        Eligibility is resolved through `_resolve_scope_groups` rather than a fresh membership
        query, so "who may be on this rota" has exactly one definition and an edit can never
        admit somebody generation would have excluded.

        Args:
            schedule: The rota being edited.
            worker_id: The worker being added or swapped in.

        Returns:
            tuple[Worker, UUID | None]: The worker, and the subteam to stamp on their row.

        Raises:
            NotFoundError: If no worker has that id.
            BadRequestError: If they are not an active member of the schedule's scope.
        """
        worker_record = self.worker_repo.get_by_id(worker_id)
        if not worker_record:
            raise NotFoundError(f"Worker {worker_id} not found")

        scope = _scope_of(schedule)
        groups = self._resolve_scope_groups(schedule.department_id, scope, schedule.subteam_id)
        for group in groups:
            for candidate in group.workers:
                if candidate.id == worker_id:
                    return candidate, group.subteam.id if group.subteam else None

        name = worker_record.full_name
        raise BadRequestError(f"{name} is not an active member of this {_scope_description(scope)}.")

    def _clash_warnings(self, worker: Worker, schedule: ScheduleResponse) -> list[str]:
        """Everything true of this worker on this date that a head would want to know.

        Reported, never enforced. A head moving somebody onto a date they marked off is
        usually doing it having already spoken to them, and the app is not in a position to
        overrule that conversation.
        """
        name = worker.full_name
        when = schedule.scheduled_date.strftime("%-d %B")
        conflicts = self._conflicts([worker.id], schedule)
        warnings: list[str] = []
        if worker.id in conflicts.unavailable:
            # Leave and "cannot serve" are unioned upstream, so this cannot tell them apart.
            warnings.append(f"{name} is marked unavailable or on leave on {when}.")
        if worker.id in conflicts.lead_ids:
            month = schedule.scheduled_date.strftime("%B")
            warnings.append(f"{name} is {conflicts.lead_title} for {month}, so is normally left off this rota.")
        # Safe without excluding this schedule only because both callers run this before writing:
        # they have established the worker is not on this rota yet, so any hit is a different one.
        if worker.id in conflicts.busy:
            warnings.append(f"{name} is already on another rota on {when}.")
        return warnings

    def _unavailable_reasons(self, worker_ids: list[UUID], schedule: ScheduleResponse) -> dict[UUID, str]:
        """Why each of these workers should not normally go on this rota, for the picker.

        The batched twin of `_clash_warnings`, asking the same three questions in a fixed
        number of reads however many candidates there are. Only the first reason that applies
        is kept: a picker row has room for one label, and any one is enough to think twice.
        """
        if not worker_ids:
            return {}
        conflicts = self._conflicts(worker_ids, schedule)
        reasons: dict[UUID, str] = {}
        # Later reasons overwrite earlier ones, so the person's own answer about the date comes last
        # and wins. Leave and "cannot serve" are unioned upstream, so this cannot tell them apart.
        for worker_id in worker_ids:
            if worker_id in conflicts.busy:
                reasons[worker_id] = "On another rota"
            if worker_id in conflicts.lead_ids and conflicts.lead_title:
                reasons[worker_id] = conflicts.lead_title
            if worker_id in conflicts.unavailable:
                reasons[worker_id] = "Unavailable or on leave"
        return reasons

    def _conflicts(self, worker_ids: list[UUID], schedule: ScheduleResponse) -> "_Conflicts":
        """The three things that make a worker a poor pick for this date, in three reads.

        Shared by `_clash_warnings` (one worker, after an edit) and `_unavailable_reasons` (every
        candidate, for the picker), so the questions are asked one way and only the wording differs.
        """
        on = schedule.scheduled_date
        leads = self.monthly_lead_service.get_leads(schedule.department_id, on)
        return _Conflicts(
            busy=self.schedule_repo.get_workers_scheduled_in_range(on, on).get(on, set()),
            lead_ids={lead.worker_id for lead in leads.leads} if leads.title else set(),
            lead_title=leads.title,
            unavailable=self._build_unavailability_map(worker_ids, [on], on, on).get(on, set()),
        )

    def _announce_assignment(
        self, assignment_id: UUID, worker: Worker, schedule: ScheduleResponse, subteam_id: UUID | None
    ) -> list[str]:
        """Text a newly added worker straight away, and mark the notice as sent.

        The sweep would find this row on its own — `notice_sent_at` is NULL on a fresh or
        reassigned assignment — but only within `notice_interval_minutes`, and the head is
        standing in front of both people now. On a send failure the marker is deliberately
        left NULL so the sweep retries; that is why this raises nothing and warns about
        nothing except the one case retrying cannot fix.
        """
        # A draft texts nobody. The notice sweep reaches everyone on it once it is finalized,
        # because the row's notice_sent_at is still NULL (a swap clears it).
        if schedule.is_draft:
            return []
        name = worker.full_name
        if not worker.phone:
            return [f"{name} has no phone number, so they have not been told."]
        if worker.sms_blocked_at:
            return [_blocked_warning(name)]

        label = SMSService.duty_label(self._department_name(schedule.department_id), self._subteam_name(subteam_id))
        sent = self.sms_service.send_assignment_notice(
            to=worker.phone,
            worker_name=name,
            duties=[(label, _describe_when(schedule))],
        )
        if sent is SendResult.BLOCKED:
            # The number is now marked, so the sweep will not retry it either.
            return [_blocked_warning(name)]
        if not sent:
            self.logger.warning("assignment_notice_failed_will_retry", assignment_id=str(assignment_id))
            return []
        self.schedule_repo.mark_notice_sent([assignment_id])
        return []

    def _announce_cancellation(self, worker: WorkerResponse | Worker, schedule: ScheduleResponse) -> list[str]:
        """Tell a worker they are off a date.

        **This one has no safety net.** The row is gone, so there is nothing for a sweep to
        find and retry; a failure here means the worker is never told by the app at all. Hence
        the warning handed back to the head rather than a log line nobody reads.

        Nothing on a draft: nobody was ever told they were on it.
        """
        if schedule.is_draft:
            return []
        return self._tell_cancelled(worker, [(self._department_name(schedule.department_id), _describe_when(schedule))])

    def _tell_cancelled(self, worker: WorkerResponse | Worker, duties: list[tuple[str, str]]) -> list[str]:
        """Text a worker that they are off one or more dates, and say what went wrong if it could not.

        Shared by a single removal and a deleted month. There is no retry behind either - the rows
        are gone - so every way the message can fail to arrive comes back as a warning for the head.

        Args:
            worker: The worker being stood down.
            duties: (department name, human-readable date) pairs, soonest first.

        Returns:
            list[str]: Empty when the text went out, otherwise one warning naming the worker.
        """
        name = worker.full_name
        if not worker.phone:
            return [f"{name} has no phone number, so they have not been told."]
        if worker.sms_blocked_at:
            return [_blocked_warning(name)]
        sent = self.sms_service.send_duties_cancelled(to=worker.phone, worker_name=name, duties=duties)
        if sent is SendResult.BLOCKED:
            return [_blocked_warning(name)]
        if not sent:
            self.logger.error("cancellation_failed", worker_id=str(worker.id), dates=len(duties))
            return [f"Could not text {name}. Let them know another way."]
        return []

    def _subteam_name(self, subteam_id: UUID | None) -> str | None:
        """The name of the subteam a duty is served in, for the notice text; None if it has none."""
        if subteam_id is None:
            return None
        subteam = self.subteam_repo.get_by_id(subteam_id)
        return subteam.name if subteam else None

    def _department_name(self, department_id: UUID) -> str:
        """The department's name for a message, or "" if it cannot be resolved.

        Blank rather than raising: the department is context on the text, not the text itself,
        and `SMSService` drops the framing when it sees an empty string.
        """
        department = self.department_repo.get_by_id(department_id)
        return department.name if department else ""

    def delete_schedule(self, schedule_id: UUID) -> None:
        log = self.logger.bind(method="delete_schedule", schedule_id=str(schedule_id))
        self.schedule_repo.delete(schedule_id)
        log.info("schedule_deleted")

    # ----------------------------------------------------------------
    # Drafts
    # ----------------------------------------------------------------

    def finalize_schedule(self, schedule_id: UUID, finalized_by: str | None) -> ScheduleResponse:
        """Publish one draft rota. Its workers are texted by the notice sweep, not by this call.

        Finalizing a rota that is already final is a no-op, so a double click cannot move the stamp.

        Args:
            schedule_id: The rota to finalize.
            finalized_by: Email of the head finalizing it, to record who did.

        Returns:
            ScheduleResponse: The rota, now finalized.

        Raises:
            NotFoundError: If it does not exist.
        """
        schedule = self.get_schedule(schedule_id)
        if schedule.is_draft:
            self.schedule_repo.finalize([schedule.id], self._actor_id(finalized_by))
            self.logger.info("schedule_finalized", schedule_id=str(schedule_id))
        return self.get_schedule(schedule_id)

    def finalize_month(self, department_id: UUID, month: MonthRef, finalized_by: str | None) -> MonthActionResult:
        """Publish every draft a department has in one month, in one statement.

        Args:
            department_id: The department.
            month: The month whose drafts to finalize.
            finalized_by: Email of the head finalizing them.

        Returns:
            MonthActionResult: How many rotas, and how many distinct people the sweep will text.
        """
        drafts = self._schedules_in_month(department_id, month, ScheduleStatus.DRAFT)
        self.schedule_repo.finalize([s.id for s in drafts], self._actor_id(finalized_by))
        people = {a.worker_id for s in drafts for a in s.schedule_assignments}
        self.logger.info("month_finalized", department_id=str(department_id), schedules=len(drafts), people=len(people))
        return MonthActionResult(count=len(drafts), people=len(people))

    def delete_month(self, department_id: UUID, month: MonthRef, status: ScheduleStatus) -> MonthActionResult:
        """Delete a department's drafts, or its upcoming finalized rotas, for one month.

        Drafts go silently: nobody was told about them. Finalized rotas are deleted only from today
        on - the past ones carry attendance a head has acted on - and everybody who had been told
        about a deleted date gets one text listing all of theirs. Somebody whose notice had not yet
        gone out was never told, so is not told it is off. The rows go first, then the texts, so a
        failed delete can never leave people told about rotas that are still there.

        Args:
            department_id: The department.
            month: The month to clear.
            status: Drafts or finalized rotas; the two are never deleted together.

        Returns:
            MonthActionResult: Rotas deleted, distinct people on them, and a warning per person a
                cancellation could not reach. There is no retry once the rows are gone.
        """
        log = self.logger.bind(method="delete_month", department_id=str(department_id), status=status)
        schedules = self._schedules_in_month(department_id, month, status)
        if status == ScheduleStatus.FINAL:
            schedules = [s for s in schedules if s.scheduled_date >= date.today()]
        if not schedules:
            return MonthActionResult(count=0, people=0)

        told: dict[UUID, tuple[Worker | WorkerResponse, list[ScheduleResponse]]] = {}
        if status == ScheduleStatus.FINAL:
            for schedule in sorted(schedules, key=lambda s: (s.scheduled_date, s.start_time)):
                for assignment in schedule.schedule_assignments:
                    if assignment.notice_sent_at is not None and assignment.workers is not None:
                        told.setdefault(assignment.worker_id, (assignment.workers, []))[1].append(schedule)
        people = {a.worker_id for s in schedules for a in s.schedule_assignments}

        self.schedule_repo.delete_schedules([s.id for s in schedules])
        log.info("month_deleted", schedules=len(schedules), people=len(people), to_text=len(told))

        department = self._department_name(department_id)
        warnings: list[str] = []
        for worker, dates in told.values():
            warnings += self._tell_cancelled(worker, [(department, _describe_when(s)) for s in dates])

        return MonthActionResult(count=len(schedules), people=len(people), warnings=warnings)

    def _schedules_in_month(
        self, department_id: UUID, month: MonthRef, status: ScheduleStatus
    ) -> list[ScheduleResponse]:
        """A department's drafts or finalized rotas falling in one calendar month."""
        first = date(month.year, month.month, 1)
        return self.schedule_repo.get_by_department(
            department_id, first, _last_day_of_month(month.year, month.month), status=status
        )

    def _actor_id(self, email: str | None) -> UUID | None:
        """The worker behind a token's email, to stamp who did something. None for an admin with no
        profile, which the nullable `finalized_by` allows."""
        worker = self.worker_repo.get_by_email(email) if email else None
        return worker.id if worker else None

    # ----------------------------------------------------------------
    # Monthly generation
    # ----------------------------------------------------------------

    def preview_monthly_schedule(self, data: MonthlySchedulePreviewRequest) -> MonthlySchedulePreview:
        """Plan a whole month without writing anything.

        Expands the requested weekdays into concrete dates, preloads all planning state in
        a fixed number of queries, and returns the proposed rota for the HOD to review.

        Args:
            data: Department, scope, month, weekdays and the shared schedule fields.

        Returns:
            MonthlySchedulePreview: One entry per candidate date, each holding a group per
                                   subteam (plus one for un-subteamed workers) with its
                                   assignments, alternates, and an outcome status.

        Raises:
            NotFoundError: If the department or subteam does not exist.
            BadRequestError: If the scope has no eligible workers at all.
        """
        log = self.logger.bind(
            method="preview_monthly_schedule",
            department_id=str(data.department_id),
            scope=data.scope.value,
            year=data.year,
            month=data.month,
        )
        log.info("monthly_preview_started")

        groups = self._resolve_scope_groups(data.department_id, data.scope, data.subteam_id)
        if not any(g.workers for g in groups):
            raise BadRequestError(f"No workers found for this {_scope_description(data.scope)}")

        dates = _dates_in_month(data.year, data.month, data.days_of_week)
        month_start = date(data.year, data.month, 1)
        month_end = _last_day_of_month(data.year, data.month)
        # Resolved once for the whole month and reused for both the plan and the badges, so
        # the preview cannot show a date as special that the planner rotated as ordinary.
        special_dates = self.special_service_service.get_special_dates(month_start, month_end)

        ctx = self._build_plan_context(
            groups=groups,
            department_id=data.department_id,
            scope=data.scope,
            subteam_id=data.subteam_id,
            dates=dates,
            month_start=month_start,
            month_end=month_end,
            special_dates=special_dates,
        )

        plans = plan_month(dates, ctx)

        # Resolve display data once for every worker who could appear in the plan.
        all_workers = [w for g in groups for w in g.workers]
        workers_by_id = {w.id: w for w in all_workers}
        roles = self._resolve_worker_roles(list(workers_by_id), data.department_id)
        subteam_by_key = {g.key: g.subteam for g in groups}

        def to_worker(worker_id: UUID) -> WorkerResponse:
            return WorkerResponse(**workers_by_id[worker_id].model_dump())

        log.info("monthly_preview_completed", dates=len(plans), groups=len(groups))
        return MonthlySchedulePreview(
            year=data.year,
            month=data.month,
            min_workers=sum(g.min_workers for g in groups),
            max_workers=sum(g.max_workers for g in groups),
            dates=[
                DatePlan(
                    scheduled_date=plan.scheduled_date,
                    status=plan.status,
                    message=plan.message,
                    is_special=plan.is_special,
                    special_service_name=special_dates.get(plan.scheduled_date),
                    groups=[
                        PlannedGroup(
                            subteam=subteam_by_key.get(group.key),
                            min_workers=group.min_workers,
                            max_workers=group.max_workers,
                            status=group.status,
                            assignments=[
                                PlannedAssignment(
                                    worker=to_worker(wid),
                                    department_role=roles.get(wid),
                                    subteam_id=(subteam.id if (subteam := subteam_by_key.get(group.key)) else None),
                                )
                                for wid in group.selected
                                if wid in workers_by_id
                            ],
                            alternates=[to_worker(wid) for wid in group.alternates if wid in workers_by_id],
                            message=group.message,
                        )
                        for group in plan.groups
                    ],
                )
                for plan in plans
            ],
        )

    def commit_monthly_schedule(self, data: MonthlyScheduleCommitRequest, created_by: str) -> MonthlyScheduleResult:
        """Persist the month the HOD approved.

        Takes the exact worker selection from the reviewed preview rather than re-planning,
        so manual swaps survive. Dates that gained a schedule since the preview are skipped
        rather than failing the run.

        Args:
            data: The shared schedule fields plus the approved per-date worker selection.
            created_by: Email of the requesting user, recorded as the schedule creator.

        Returns:
            MonthlyScheduleResult: Created schedules and any dates that were skipped.

        Raises:
            NotFoundError: If the department, subteam, or requesting user does not exist.
            BadRequestError: If a selected worker is not eligible for the scope.
            ConflictError: If every requested date already has a schedule.
        """
        log = self.logger.bind(
            method="commit_monthly_schedule",
            department_id=str(data.department_id),
            scope=data.scope.value,
            dates=len(data.dates),
        )
        log.info("monthly_commit_started")

        # Validates the department/subteam exist before anything is written, and tells us
        # which subteam each worker fills.
        groups = self._resolve_scope_groups(data.department_id, data.scope, data.subteam_id)
        subteam_by_worker: dict[UUID, UUID | None] = {
            w.id: (group.subteam.id if group.subteam else None) for group in groups for w in group.workers
        }
        eligible = set(subteam_by_worker)

        requested = sorted(d.scheduled_date for d in data.dates)
        existing_dates = self._existing_schedule_dates(
            data.department_id, data.scope, data.subteam_id, requested[0], requested[-1]
        )
        # Re-resolved server-side rather than taken from the request. Nothing the client
        # sends can mislabel a date as special or hide that it is, which is why
        # DateSelection gained no field for it — the rota's own record of what it served
        # must come from the rules, not from whatever the browser last saw.
        special_dates = self.special_service_service.get_special_dates(requested[0], requested[-1])

        created_by_user = self.worker_repo.get_by_email(created_by)
        if not created_by_user:
            raise NotFoundError(f"User with email {created_by} not found")

        schedule_subteam_id = str(data.subteam_id) if data.scope == ScopeType.SUBTEAM else None

        skipped: list[SkippedDate] = []
        to_create: list[DateSelection] = []
        for selection in sorted(data.dates, key=lambda d: d.scheduled_date):
            if selection.scheduled_date in existing_dates:
                skipped.append(
                    SkippedDate(
                        scheduled_date=selection.scheduled_date,
                        reason="A schedule already exists for this date.",
                    )
                )
                continue

            unknown = [wid for wid in selection.worker_ids if wid not in eligible]
            if unknown:
                raise BadRequestError(
                    f"Worker {unknown[0]} is not eligible for this {_scope_description(data.scope)} "
                    f"(date {selection.scheduled_date.isoformat()})"
                )
            to_create.append(selection)

        if not to_create:
            raise ConflictError("Every requested date already has a schedule. Delete the existing ones to regenerate.")

        selected_ids = {wid for s in to_create for wid in s.worker_ids}
        roles = self._resolve_worker_roles(list(selected_ids), data.department_id)

        # A draft is a NULL marker: no sweep texts about it until it is finalized. A month committed
        # straight to final keeps the column default and records who did it.
        finalize = {q.Columns.FINALIZED_AT: None} if data.draft else {q.Columns.FINALIZED_BY: str(created_by_user.id)}
        schedule_rows = [
            _schedule_row(
                data,
                scheduled_date=selection.scheduled_date,
                subteam_id=schedule_subteam_id,
                min_workers=sum(g.min_workers for g in groups),
                max_workers=sum(g.max_workers for g in groups),
                special_service_name=special_dates.get(selection.scheduled_date),
                created_by=created_by_user.id,
            )
            | finalize
            for selection in to_create
        ]

        try:
            created_schedules = self.schedule_repo.bulk_create_schedules(schedule_rows)
        except APIError as exc:
            # The partial unique indexes on (department_id, scheduled_date, subteam_id)
            # catch a race between preview and commit that the date check above missed.
            if exc.code == UNIQUE_VIOLATION:
                raise ConflictError(
                    "A schedule was created for one of these dates while you were reviewing. "
                    "Re-run the preview and try again."
                ) from exc
            raise

        schedule_by_date = {s.scheduled_date: s for s in created_schedules}
        assignments = [
            _assignment_row(
                schedule_by_date[selection.scheduled_date].id,
                worker_id,
                _subteam_for_assignment(subteam_by_worker, worker_id, schedule_subteam_id),
                role.id if (role := roles.get(worker_id)) else None,
            )
            for selection in to_create
            if selection.scheduled_date in schedule_by_date
            for worker_id in selection.worker_ids
        ]

        try:
            self.schedule_repo.bulk_create_assignments(assignments)
        except Exception:
            # No transaction spans the two inserts — undo the schedules so a failed
            # commit does not leave a month of empty rotas behind.
            log.error("monthly_commit_assignments_failed_rolling_back", schedules=len(created_schedules))
            self.schedule_repo.delete_schedules([s.id for s in created_schedules])
            raise

        result_schedules = [
            full for s in created_schedules if (full := self.schedule_repo.get_with_assignments(s.id)) is not None
        ]

        log.info(
            "monthly_commit_completed",
            created=len(result_schedules),
            skipped=len(skipped),
            assignments=len(assignments),
        )
        return MonthlyScheduleResult(created=result_schedules, skipped=skipped)

    # ----------------------------------------------------------------
    # Private helpers
    # ----------------------------------------------------------------

    def _resolve_scope_groups(self, department_id: UUID, scope: ScopeType, subteam_id: UUID | None) -> list[ScopeGroup]:
        """Resolve the rosters to staff, each with its own staffing band.

        A department-wide schedule is not one pool sharing the department's band — each
        subteam has to be staffed to its own, so Children's Ministry fields four Seekers,
        three Discovery, and so on. That means one group per subteam that has members, plus
        one for workers in no subteam. Subteam-scoped and department-only schedules resolve
        to a single group.

        Args:
            department_id: The department being scheduled.
            scope: Which workers the schedule covers.
            subteam_id: Required when scope is SUBTEAM, None otherwise.

        Returns:
            list[ScopeGroup]: Groups in a stable order — subteams by name, then the
                             department-only roster last. Groups with no members are
                             omitted, except the sole group of a single-group scope.

        Raises:
            NotFoundError: If the department or the named subteam does not exist.
        """
        department = self.department_repo.get_by_id(department_id)
        if not department:
            raise NotFoundError(f"Department {department_id} not found")

        if scope == ScopeType.SUBTEAM:
            # Type assertion: validator ensures subteam_id is not None when scope is SUBTEAM
            assert subteam_id is not None
            subteam = self.subteam_repo.get_by_id(subteam_id)
            if not subteam:
                raise NotFoundError(f"Subteam {subteam_id} not found")
            members = self.subteam_repo.get_with_workers(subteam_id)
            workers = [w.worker for w in members if w.worker and w.worker.is_active] if members else []
            minimum, maximum = staffing_band(subteam, department)
            return [ScopeGroup(subteam=subteam, min_workers=minimum, max_workers=maximum, workers=workers)]

        if scope == ScopeType.DEPARTMENT_ONLY:
            response = self.worker_repo.get_department_only_workers(department_id)
            minimum, maximum = staffing_band(None, department)
            return [ScopeGroup(subteam=None, min_workers=minimum, max_workers=maximum, workers=_active(response))]

        # ScopeType.DEPARTMENT_ALL — one group per subteam, plus the un-subteamed workers.
        grouped = self.worker_repo.get_workers_by_department_grouped_by_subteam(department_id)
        subteams = sorted(self.subteam_repo.get_by_department(department_id), key=lambda s: s.name)

        groups: list[ScopeGroup] = []
        for subteam in subteams:
            subteam_workers = _active(grouped.get(subteam.id, []))
            if not subteam_workers:
                continue
            minimum, maximum = staffing_band(subteam, department)
            groups.append(
                ScopeGroup(subteam=subteam, min_workers=minimum, max_workers=maximum, workers=subteam_workers)
            )

        department_only = _active(grouped.get(None, []))
        if department_only:
            minimum, maximum = staffing_band(None, department)
            groups.append(ScopeGroup(subteam=None, min_workers=minimum, max_workers=maximum, workers=department_only))

        return groups

    def _build_plan_context(
        self,
        groups: list[ScopeGroup],
        department_id: UUID,
        scope: ScopeType,
        subteam_id: UUID | None,
        dates: list[date],
        month_start: date,
        month_end: date,
        special_dates: dict[date, str] | None = None,
    ) -> PlanContext:
        """Preload every input `plan_month` needs, in a fixed number of queries.

        Deliberately batched: fetching availability and history per worker, multiplied by a
        month's dates, would be hundreds of round-trips against a capped connection pool. Both
        generation paths come through here, the single-date one with a one-date list.

        `special_dates` is passed in rather than resolved here so the caller resolves the
        window once and reuses it for the badges on screen as well as the plan.
        """
        quotas = self._role_quotas(groups, department_id)
        plan_groups = [
            GroupContext(
                key=g.key,
                workers=g.workers,
                min_workers=g.min_workers,
                max_workers=g.max_workers,
                role_quotas=quotas.get(g.key, []),
            )
            for g in groups
        ]
        # Only read when some group requires a role: one query, and none at all otherwise.
        worker_roles = self.department_role_repo.get_role_ids_for_department(department_id) if quotas else {}
        worker_ids = [w.id for g in groups for w in g.workers]
        if not dates:
            return PlanContext(groups=plan_groups, worker_roles=worker_roles)

        range_start, range_end = min(dates), max(dates)

        unavailable = self._build_unavailability_map(worker_ids, dates, range_start, range_end)
        # Leads are unioned in exactly as leave is: to the planner, somebody leading the
        # department this month is simply somebody who cannot be picked for its rota. Kept out of
        # _build_unavailability_map because that is about the person, and this is about the
        # person *in this department* — a Teacher of the Month can still sing in the choir.
        leads_by_month = self.monthly_lead_service.lead_ids_by_month(department_id, range_start, range_end)
        for scheduled_date in dates:
            leads = leads_by_month.get(first_of_month(scheduled_date), set())
            if leads:
                unavailable.setdefault(scheduled_date, set()).update(leads)
        already_scheduled = self.schedule_repo.get_workers_scheduled_in_range(range_start, range_end)
        existing_dates = self._existing_schedule_dates(department_id, scope, subteam_id, range_start, range_end)

        # Round-robin history is scoped the same way the single-date path scopes it:
        # a subteam schedule only counts subteam assignments, a department schedule only
        # counts department-level ones.
        scope_subteam_id = subteam_id if scope == ScopeType.SUBTEAM else None
        history = self.schedule_repo.get_assignment_history_for_workers(worker_ids, department_id)

        last_assigned: dict[UUID, date] = {}
        month_count: dict[UUID, int] = {}
        total_count: dict[UUID, int] = {}
        special_count: dict[tuple[UUID, str], int] = {}
        last_served: dict[tuple[UUID, str], date] = {}
        # kind -> date -> who served it, which is what the streaks are read back off.
        rosters: dict[str, dict[date, set[UUID]]] = {}
        for assignment in history:
            schedule = assignment.schedules
            if schedule is None or schedule.scheduled_date is None:
                continue
            if schedule.subteam_id != scope_subteam_id:
                continue
            worker_id = assignment.worker_id
            assigned_date = schedule.scheduled_date
            # The snapshotted name is the whole test for "was this special", and doubles as
            # the kind the planner balances and spaces within. All of this costs no extra
            # query — the history fetch above already embeds the schedule.
            kind = schedule.special_service_name or ORDINARY
            if assigned_date > last_assigned.get(worker_id, date.min):
                last_assigned[worker_id] = assigned_date
            if assigned_date > last_served.get((worker_id, kind), date.min):
                last_served[(worker_id, kind)] = assigned_date
            total_count[worker_id] = total_count.get(worker_id, 0) + 1
            if month_start <= assigned_date <= month_end:
                month_count[worker_id] = month_count.get(worker_id, 0) + 1
            # Per named service and deliberately unwindowed: a given special falls perhaps a
            # dozen times a year, so a within-month count would be 0 for everybody and order
            # nothing, and one tally shared across every special pays a run of Thanksgivings
            # off against somebody else's Christmas.
            if kind != ORDINARY:
                special_count[(worker_id, kind)] = special_count.get((worker_id, kind), 0) + 1
            rosters.setdefault(kind, {}).setdefault(assigned_date, set()).add(worker_id)

        return PlanContext(
            groups=plan_groups,
            last_assigned=last_assigned,
            month_count=month_count,
            total_count=total_count,
            unavailable=unavailable,
            already_scheduled=already_scheduled,
            existing_dates=existing_dates,
            special_dates=dict(special_dates or {}),
            special_count=special_count,
            last_served=last_served,
            streak=_streaks_from(rosters, worker_ids),
            worker_roles=worker_roles,
        )

    def _role_quotas(self, groups: list[ScopeGroup], department_id: UUID) -> dict[str, list[RoleQuota]]:
        """Each subteam group's required roles, keyed like the planner's groups.

        Two queries at most whatever the number of groups, and none when no group is a subteam.
        The department-only group never has quotas: requirements are set per subteam.

        Args:
            groups: The groups being planned.
            department_id: Their department, for the role names the messages use.

        Returns:
            dict[str, list[RoleQuota]]: Group key -> its quotas. Groups without any are absent.
        """
        subteam_ids = [g.subteam.id for g in groups if g.subteam is not None]
        requirements = self.subteam_repo.get_role_requirements(subteam_ids)
        if not requirements:
            return {}
        names = {role.id: role.name for role in self.department_role_repo.get_by_department(department_id)}
        return {
            str(subteam_id): [
                RoleQuota(role_id=role_id, name=names.get(role_id, "required role"), min_count=count)
                # Sorted by name so a preview's messages come out in the same order every time.
                for role_id, count in sorted(by_role.items(), key=lambda item: names.get(item[0], ""))
            ]
            for subteam_id, by_role in requirements.items()
        }

    def _build_unavailability_map(
        self, worker_ids: list[UUID], dates: list[date], range_start: date, range_end: date
    ) -> dict[date, set[UUID]]:
        """Resolve who cannot be picked on each date, from two batched fetches.

        A specific-date override beats the recurring weekly setting, and a worker with no record
        at all is available.

        Leave is unioned in here rather than given its own channel so the planner stays
        unchanged and pure — to it, a worker away on a date is simply one who cannot be
        picked. The cost is that a plan's "3 unavailable" message does not separate the two.
        """
        records = self.availability_repo.get_for_workers(worker_ids, range_start, range_end)
        leave_records = self.leave_repo.get_for_workers(worker_ids, range_start, range_end)

        recurring: dict[tuple[UUID, int], bool] = {}
        specific: dict[tuple[UUID, date], bool] = {}
        for record in records:
            if record.availability_type == AvailabilityType.SPECIFIC_DATE and record.specific_date is not None:
                specific[(record.worker_id, record.specific_date)] = record.is_available
            elif record.availability_type == AvailabilityType.RECURRING and record.day_of_week is not None:
                recurring[(record.worker_id, record.day_of_week.to_number())] = record.is_available

        unavailable: dict[date, set[UUID]] = {}
        for scheduled_date in dates:
            day_number = db_day_of_week(scheduled_date)
            blocked = {
                worker_id
                for worker_id in worker_ids
                if not specific.get(
                    (worker_id, scheduled_date),
                    recurring.get((worker_id, day_number), True),
                )
            }
            blocked |= {leave.worker_id for leave in leave_records if leave.covers(scheduled_date)}
            if blocked:
                unavailable[scheduled_date] = blocked
        return unavailable

    def _existing_schedule_dates(
        self,
        department_id: UUID,
        scope: ScopeType,
        subteam_id: UUID | None,
        range_start: date,
        range_end: date,
    ) -> set[date]:
        """Dates in range that already carry a schedule for this department/scope.

        DEPARTMENT_ONLY and DEPARTMENT_ALL share the subteam_id IS NULL key, matching
        the single-date duplicate check.
        """
        check_subteam_id = subteam_id if scope == ScopeType.SUBTEAM else None
        existing = self.schedule_repo.get_by_department(department_id, range_start, range_end)
        return {s.scheduled_date for s in existing if s.subteam_id == check_subteam_id}

    def _resolve_worker_roles(self, worker_ids: list[UUID], department_id: UUID) -> dict[UUID, DepartmentRoleResponse]:
        """Each worker's standing department role, used to auto-fill assignments.

        Two reads however many workers: every member's role id, then the department's roles. It
        used to be one query per worker, which a month's commit made for every selected worker.
        """
        role_ids = self.department_role_repo.get_role_ids_for_department(department_id)
        wanted = {worker_id: role_ids[worker_id] for worker_id in worker_ids if worker_id in role_ids}
        if not wanted:
            return {}
        roles = {role.id: role for role in self.department_role_repo.get_by_department(department_id)}
        return {worker_id: roles[role_id] for worker_id, role_id in wanted.items() if role_id in roles}
