from datetime import date, datetime, time
from enum import StrEnum
from typing import Annotated
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import AfterValidator, BaseModel, Field, computed_field, model_validator

from app.core.config import settings
from app.schemas.attendance.models import AttendanceCount
from app.schemas.department_roles.models import DepartmentRoleResponse
from app.schemas.departments.models import DepartmentResponse
from app.schemas.models import DayOfWeek
from app.schemas.subteams.models import SubteamResponse
from app.schemas.workers.models import Worker, WorkerResponse

# Matches schedules.chk_reminder_days. Five is a cap on someone's phone bill, not on the schema:
# a mistyped ladder against a forty-person department is forty texts per extra entry.
MAX_REMINDER_LEAD_TIMES = 5


def _normalize_lead_times(values: list[int]) -> list[int]:
    """Collapse duplicates and order a reminder ladder furthest-out first.

    Deduplication is done here rather than by a constraint because a repeated lead time is a
    slip, not an error worth a 422 — and `assignment_reminder_sends`' primary key would make the
    second send a no-op anyway. Sorting descending puts them in the order they fire, which is how
    both the form and the schedule header read them back.

    The cap is applied *after* deduplication, so `[1, 1, 1, 1, 1, 1]` is one reminder rather than
    six rejected ones.
    """
    unique = sorted(set(values), reverse=True)
    if len(unique) > MAX_REMINDER_LEAD_TIMES:
        raise ValueError(f"at most {MAX_REMINDER_LEAD_TIMES} reminders per schedule")
    return unique


# An empty ladder is allowed and means no reminders at all, only the "you have been scheduled"
# notice: a real choice for a team that works off the printed rota, and not one the app should
# spend their money overriding.
ReminderLeadTimes = Annotated[
    list[Annotated[int, Field(ge=0, le=365)]],
    AfterValidator(_normalize_lead_times),
]


def _check_reminder_hour(hour: int) -> int:
    """Refuse an hour outside the window texts may go out in.

    Read from settings at validation time rather than baked into Field bounds, so the window is the
    one in force rather than the one at import. Postgres only checks 0-23.
    """
    earliest, latest = settings.reminder_earliest_hour, settings.reminder_latest_hour
    if not earliest <= hour <= latest:
        raise ValueError(f"Reminders can go out between {earliest:02d}:00 and {latest:02d}:00")
    return hour


def _check_reminder_timezone(name: str) -> str:
    """Refuse a zone name Python does not know.

    Postgres has its own guard (`is_valid_timezone`) because one bad name would fail the reminder
    RPC for every rota; this one exists to give the head a message instead of a 500.
    """
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError(f"Unknown timezone {name!r}; use a name such as America/Edmonton") from exc
    return name


# The local hour, in ReminderTimezone, from which a rota's reminders go out on each lead-time day.
ReminderHour = Annotated[int, Field(ge=0, le=23), AfterValidator(_check_reminder_hour)]
ReminderTimezone = Annotated[str, Field(min_length=1, max_length=64), AfterValidator(_check_reminder_timezone)]


class ScopeType(StrEnum):
    SUBTEAM = "subteam"
    DEPARTMENT_ONLY = "department_only"
    DEPARTMENT_ALL = "department_all"


class ScheduleStatus(StrEnum):
    """A draft has `finalized_at` NULL: nobody on it is texted or shown it until it is finalized."""

    DRAFT = "draft"
    FINAL = "final"


class ScheduleCreator(BaseModel):
    """Who started a draft, for the Drafts tab. Names only - this is not a contact read."""

    first_name: str
    last_name: str


class Schedule(BaseModel):
    id: UUID
    department_id: UUID
    subteam_id: UUID | None
    title: str
    scheduled_date: date
    start_time: time
    end_time: time
    # Null means attendance was never taken, which is not the same as everybody being absent:
    # nothing is recorded for this rota at all. One attendance record per service, not per subteam - one
    # person stands at the door and closes it once. Nullable because `attendance_closed_by` is
    # ON DELETE SET NULL, so a null there is a designed state rather than an anomaly.
    attendance_closed_at: datetime | None = None
    attendance_closed_by: UUID | None = None
    # A ladder, not a number: {7, 3, 1} is a week out, three days out and the night before. Read
    # straight from a smallint[] column, so no normalization here — the write paths validate.
    reminder_days_before: list[int]
    # When in the day those reminders go out: from this local hour, in this zone. Defaulted to the
    # migration's backfill so a row read before the columns exist still validates.
    reminder_hour: int = 8
    reminder_timezone: str = "America/Edmonton"
    # The staffing band in force when this schedule was generated, summed across its groups.
    # Frozen at generation rather than re-resolved on read: the department's numbers may change
    # before the date comes round, and this rota was planned against these. Nullable because
    # rows created before the band existed have no honest answer — callers fall back to the
    # assignment count rather than rendering "0 needed".
    min_workers: int | None = None
    max_workers: int | None = None
    # Which special service this rota served, if any. The name is a snapshot, not a join:
    # the export is a shared artefact that must keep saying "Jesus is Lord Service" after a
    # rename, and `special_service_name is not None` is the single "was this special" test
    # the fairness tally reads back. The id is ON DELETE SET NULL, hence optional.
    special_service_id: UUID | None = None
    special_service_name: str | None = None
    notes: str | None = None
    # Nullable because schedules_created_by_fkey is ON DELETE SET NULL: removing the worker who
    # created a schedule leaves the schedule standing without a creator. Typed non-optional, this
    # raised a ValidationError on every read of such a row — including inside the round-robin
    # sort, which took down schedule generation entirely.
    created_by: UUID | None = None
    created_at: datetime
    # NULL while a draft. Defaulted for the rows the RPCs return from before the column existed in
    # a deployment that has not yet migrated; every real row carries a value or a deliberate NULL.
    # finalized_by is ON DELETE SET NULL, and an admin need not be a worker at all.
    finalized_at: datetime | None = None
    finalized_by: UUID | None = None
    # Embedded by the drafts read only; None everywhere else and when the creator was deleted.
    creator: ScheduleCreator | None = None

    @computed_field  # type: ignore[prop-decorator]
    @property
    def is_draft(self) -> bool:
        """Whether this rota is still a draft. The single place that reads the marker."""
        return self.finalized_at is None

    # Nested department object, present only on the queries that embed it — the public confirmation
    # page needs the name and cannot look one up, having no session. Optional like every other
    # embed, so the selects that don't ask for it still validate.
    departments: DepartmentResponse | None = None


class ScheduleCreate(BaseModel):
    department_id: UUID
    scope: ScopeType
    subteam_id: UUID | None = None
    title: str
    scheduled_date: date
    start_time: time
    end_time: time
    notes: str | None = None
    reminder_days_before: ReminderLeadTimes
    reminder_hour: ReminderHour = Field(default_factory=lambda: settings.reminder_hour)
    reminder_timezone: ReminderTimezone = Field(default_factory=lambda: settings.church_timezone)

    @model_validator(mode="after")
    def validate_scope_fields(self) -> "ScheduleCreate":
        if self.scope == ScopeType.SUBTEAM and self.subteam_id is None:
            raise ValueError("subteam_id is required when scope is 'subteam'")
        if self.scope in [ScopeType.DEPARTMENT_ONLY, ScopeType.DEPARTMENT_ALL] and self.subteam_id is not None:
            raise ValueError("subteam_id must be None for department-level scopes")
        return self


class AssignmentResponse(BaseModel):
    id: UUID
    schedule_id: UUID
    worker_id: UUID
    department_role_id: UUID | None = None
    subteam_id: UUID | None = None
    # The "you have been scheduled" message, sent once per assignment shortly after creation.
    # The pre-service reminder has no counterpart here: a schedule has several lead times and
    # "the 7-day one went out, the 3-day one has not" is set membership, which one timestamp
    # cannot hold. Those live in assignment_reminder_sends, a row per (assignment, lead time).
    notice_sent_at: datetime | None = None
    # Attendance. Three states from two timestamps, and neither one set is NOT absence - it is a
    # duty nobody took attendance for. Only `close_attendance` writes `marked_absent_at`, which is
    # what makes "attendance nobody closed records nothing" true by construction rather than by a
    # predicate somebody can forget. `is_late` and `excused` are stamped at the time for the same
    # reason `special_service_name` is: a setting changed in June must not rewrite March.
    checked_in_at: datetime | None = None
    checked_in_by: UUID | None = None
    marked_absent_at: datetime | None = None
    minutes_late: int | None = None
    is_late: bool = False
    excused: bool = False
    workers: WorkerResponse | None = None  # Nested worker object from joined query
    subteams: SubteamResponse | None = None  # Nested subteam object from joined query
    department_roles: DepartmentRoleResponse | None = None  # Nested role object from joined query
    schedules: "Schedule | None" = None  # Nested schedule object from joined query


class DueReminder(BaseModel):
    """One (assignment, lead time) pair whose reminder falls on the date being swept.

    Deliberately not an `AssignmentResponse`. The RPC returns a row per lead time now, so an
    assignment appears once per ladder entry; validating those as assignments would keep working
    and hand the caller duplicates that each mark the whole assignment reminded. The RPC's first
    column is named `assignment_id` for the same reason — the rename is what forces every caller
    to be rewritten rather than silently drifting.

    `days_before` has to survive the round trip: it is half the key the send is recorded under,
    and a fabricated one would mark a genuinely-due reminder as already sent.
    """

    assignment_id: UUID
    schedule_id: UUID
    worker_id: UUID
    days_before: int
    # row_to_json() embeds, optional like every other embed in this module.
    workers: WorkerResponse | None = None
    schedules: Schedule | None = None


class ScheduleResponse(Schedule):
    schedule_assignments: list[AssignmentResponse] = []


# ----------------------------------------------------------------
# Editing a rota after it has been generated
#
# A generated rota is almost right and then somebody pulls out. Until now the only
# repair was to delete the whole schedule and regenerate it, which loses every manual
# correction on it and re-texts everybody.
# ----------------------------------------------------------------


class AssignmentWorkerRequest(BaseModel):
    """Who to put on a rota — the body of both the add and the swap."""

    worker_id: UUID


class AssignableWorker(BaseModel):
    """Somebody who may be added to a rota, and the subteam they would land in.

    The subteam is the one that will actually be stamped on their assignment, resolved by the
    same `_resolve_scope_groups` call that does the stamping — not a guess the frontend makes
    from a membership list. A head picks a person and the rota decides the group, so the group
    has to be on screen at the moment they pick.

    None means the department-only roster: a member of the department who is in no subteam.

    The dates answer the question a head asks while swapping: has this person been on recently?
    Counted within this department, drafts included - a draft is the rota being planned, which is
    exactly what the planner counts too.
    """

    worker: Worker
    subteam: SubteamResponse | None = None
    # Their nearest dates in this department either side of this rota's, None if they have none.
    last_scheduled: date | None = None
    next_scheduled: date | None = None
    # How many dates they already have in this rota's month.
    month_count: int = 0
    # Why they should not normally be picked for this date, as a short label the picker shows
    # ("Unavailable or on leave", the department's lead title, "On another rota"); None if free.
    # Advisory, like the warnings an edit returns - picking them anyway still goes through.
    unavailable_reason: str | None = None


class ScheduleEditResult(BaseModel):
    """The whole schedule after an edit, plus anything the head should know about it.

    Returns the re-read schedule rather than the one row that changed: the caller replaces
    `schedule` wholesale and every embed comes with it, which sidesteps the "a bare insert
    return has no `workers` embed" trap entirely.

    `warnings` are things that did not stop the edit. Removing somebody below the minimum is
    allowed, and so is booking a worker who is already out that day — a head recording what
    has actually happened must be able to, and refusing leaves the rota lying instead.
    """

    schedule: ScheduleResponse
    warnings: list[str] = []


class AttendanceResult(BaseModel):
    """The whole rota after an attendance action, plus the tally the operator is watching.

    Same shape and same reason as `ScheduleEditResult`: the caller replaces its copy of the
    schedule wholesale, so the subteam grouping and every embed stay right without a second
    request. `counts` is what the screen renders at the top - "9 of 13 here" - and comes back
    with the schedule so the two cannot disagree.
    """

    schedule: ScheduleResponse
    counts: AttendanceCount
    warnings: list[str] = []


# ----------------------------------------------------------------
# Monthly generation
#
# A "month" is not an entity — it is N ordinary schedules that happen to fall in the
# same month. Generation is two-phase: preview plans the month and writes nothing,
# commit persists the plan the HOD approved (including any manual swaps).
# ----------------------------------------------------------------


class MonthlyScheduleBase(BaseModel):
    """Fields shared by every schedule created in one monthly run."""

    department_id: UUID
    scope: ScopeType
    subteam_id: UUID | None = None
    title: str
    start_time: time
    end_time: time
    notes: str | None = None
    reminder_days_before: ReminderLeadTimes
    reminder_hour: ReminderHour = Field(default_factory=lambda: settings.reminder_hour)
    reminder_timezone: ReminderTimezone = Field(default_factory=lambda: settings.church_timezone)

    @model_validator(mode="after")
    def validate_scope_and_times(self) -> "MonthlyScheduleBase":
        if self.scope == ScopeType.SUBTEAM and self.subteam_id is None:
            raise ValueError("subteam_id is required when scope is 'subteam'")
        if self.scope in [ScopeType.DEPARTMENT_ONLY, ScopeType.DEPARTMENT_ALL] and self.subteam_id is not None:
            raise ValueError("subteam_id must be None for department-level scopes")
        # schedules.chk_times enforces this too, but a bulk insert that trips a DB
        # constraint fails the whole month — catch it before any row is written.
        if self.end_time <= self.start_time:
            raise ValueError("end_time must be after start_time")
        return self


class MonthlySchedulePreviewRequest(MonthlyScheduleBase):
    year: int = Field(ge=2020, le=2100)
    month: int = Field(ge=1, le=12)
    days_of_week: list[DayOfWeek] = Field(min_length=1, max_length=7)

    @model_validator(mode="after")
    def deduplicate_days(self) -> "MonthlySchedulePreviewRequest":
        seen: list[DayOfWeek] = []
        for day in self.days_of_week:
            if day not in seen:
                seen.append(day)
        self.days_of_week = seen
        return self


class DatePlanStatus(StrEnum):
    PLANNED = "planned"
    UNDERSTAFFED = "understaffed"
    SKIPPED_EXISTING = "skipped_existing"
    SKIPPED_NO_WORKERS = "skipped_no_workers"


class PlannedAssignment(BaseModel):
    worker: WorkerResponse
    department_role: DepartmentRoleResponse | None = None
    subteam_id: UUID | None = None


class PlannedGroup(BaseModel):
    """One roster's staffing on one date.

    A department-wide schedule has a group per subteam plus one for workers in no
    subteam, each carrying its own band. Subteam-scoped and department-only schedules
    have a single group.
    """

    # None for the department-only roster (workers in no subteam).
    subteam: SubteamResponse | None = None
    # `max_workers` is what the planner filled to; `min_workers` is what judges the result.
    # Renamed rather than redefined from `workers_needed` — a kept name meaning something new
    # is the kind of break nothing catches.
    min_workers: int
    max_workers: int
    status: DatePlanStatus
    assignments: list[PlannedAssignment] = []
    # Free but not picked for this group — powers the swap control in the preview UI.
    # Restricted to the group so a swap can never break another subteam's staffing.
    alternates: list[WorkerResponse] = []
    message: str | None = None


class DatePlan(BaseModel):
    scheduled_date: date
    status: DatePlanStatus
    groups: list[PlannedGroup] = []
    message: str | None = None
    # Resolved once for the whole window and carried through the planner, so the badge on
    # the preview and the name stamped at commit cannot disagree.
    is_special: bool = False
    special_service_name: str | None = None


class MonthlySchedulePreview(BaseModel):
    year: int
    month: int
    # Totals per date, summed across every group.
    min_workers: int
    max_workers: int
    dates: list[DatePlan]


class DateSelection(BaseModel):
    scheduled_date: date
    worker_ids: list[UUID] = Field(min_length=1)


class MonthlyScheduleCommitRequest(MonthlyScheduleBase):
    dates: list[DateSelection] = Field(min_length=1)
    # Save without telling anybody. A draft is edited freely and texts nobody until it is finalized.
    draft: bool = False

    @model_validator(mode="after")
    def validate_dates_unique(self) -> "MonthlyScheduleCommitRequest":
        seen = {d.scheduled_date for d in self.dates}
        if len(seen) != len(self.dates):
            raise ValueError("dates must not contain duplicate scheduled_date values")
        return self


class MonthRef(BaseModel):
    """One calendar month, for the actions that work on a department's whole month."""

    year: int = Field(ge=2020, le=2100)
    month: int = Field(ge=1, le=12)


class MonthActionResult(BaseModel):
    """What finalizing or deleting a month did.

    `people` is the distinct workers affected - finalizing texts each of them once, deleting
    texts the ones who had been told. `warnings` names anybody a cancellation could not reach.
    """

    count: int
    people: int
    warnings: list[str] = []


class SkippedDate(BaseModel):
    scheduled_date: date
    reason: str


class MonthlyScheduleResult(BaseModel):
    created: list[ScheduleResponse] = []
    skipped: list[SkippedDate] = []


class ReminderOptions(BaseModel):
    """What the generate forms may offer for a rota's reminder time.

    Served rather than hard-coded in the SPA so the window lives in Settings alone.
    """

    earliest_hour: int
    latest_hour: int
    default_hour: int
    default_timezone: str
