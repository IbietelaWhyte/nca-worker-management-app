from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AfterValidator, BaseModel, EmailStr, Field, StringConstraints, computed_field

from app.core.phone import normalize_phone
from app.schemas.models import UserRole


def _canonical_email(value: str) -> str:
    # The workers.email unique index is case-sensitive, so store one canonical form.
    return value.strip().lower()


def _optional_phone(value: str | None) -> str | None:
    # Every entry path must store a dialable number, or the SMS reminder fails silently later.
    return normalize_phone(value) if value else None


# The person fields every way of creating or editing a worker accepts, written once.
#
# The CSV import shows people `_VALIDATION_MESSAGES` (workers service), keyed on Pydantic's error
# type, so these must keep raising the types it maps. StringConstraints strips before the length
# check inside the string schema, so "  " is still `string_too_short` ("Cannot be empty"); a
# BeforeValidator beside Field(min_length) turns it into a generic `too_short` that the map does not
# know. A ValueError from the phone/email validators surfaces as `value_error`, as before.
PersonName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
CanonicalEmail = Annotated[EmailStr, AfterValidator(_canonical_email)]
E164Phone = Annotated[str, AfterValidator(normalize_phone)]
OptionalE164Phone = Annotated[str | None, AfterValidator(_optional_phone)]


class Worker(BaseModel):
    id: UUID
    auth_user_id: UUID | None = Field(default=None, exclude=True)  # Exclude from serialization
    first_name: str
    last_name: str
    # Mirrors the database: workers.email is NOT NULL UNIQUE, workers.phone is nullable.
    phone: str | None = None
    email: str
    is_active: bool
    created_at: datetime
    # Set when Twilio permanently refused a text to this number (replied STOP, invalid, not a
    # mobile); the sweeps skip the worker until a head saves their phone again.
    sms_blocked_at: datetime | None = None
    sms_error_code: int | None = None

    @property
    def full_name(self) -> str:
        """First and last name, as every text and warning addresses the worker.

        A plain property rather than a computed field, so it never appears in an API response.
        """
        return f"{self.first_name} {self.last_name}".strip()


class WorkerCreate(BaseModel):
    first_name: PersonName
    last_name: PersonName
    email: CanonicalEmail
    phone: OptionalE164Phone = None


class WorkerResponse(Worker):
    roles: list[UserRole] = Field(default_factory=list)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def has_account(self) -> bool:
        """Whether this worker has a Supabase login account (without leaking the auth_user_id)."""
        return self.auth_user_id is not None


class WorkerUpdate(BaseModel):
    first_name: PersonName | None = None
    last_name: PersonName | None = None
    phone: OptionalE164Phone = None
    email: CanonicalEmail | None = None
    roles: list[UserRole] | None = Field(default=None, min_length=1, description="Must include at least one role")
    assistant_hod_departments: list[UUID] | None = Field(default=None, description="Departments for assistant_hod role")


class WorkerContactMatch(BaseModel):
    """An existing worker that a CSV row's email or phone collides with."""

    worker_id: UUID
    is_active: bool


class WorkerImportRow(BaseModel):
    """One validated row of a bulk worker import CSV.

    Kept separate from WorkerCreate so import failures can be reported per column with a message a
    non-technical user can act on, rather than leaking raw Pydantic error text into the UI. Phone is
    required here (unlike WorkerCreate) because an imported worker who cannot receive SMS reminders
    is not much use, and the CSV template asks for it.
    """

    first_name: PersonName
    last_name: PersonName
    email: CanonicalEmail
    phone: E164Phone


# Outcome of a single CSV row.
#   "valid"             - would be created (dry run only)
#   "created"           - was created
#   "duplicate"         - matches an existing active worker
#   "duplicate_inactive"- matches an existing deactivated worker; the fix is reactivation, not import
#   "error"             - failed validation; blocks the whole file
WorkerImportRowStatus = Literal["valid", "created", "duplicate", "duplicate_inactive", "error"]


class WorkerImportRowResult(BaseModel):
    # Line number as the user's spreadsheet shows it — the header counts as line 1.
    line_number: int
    status: WorkerImportRowStatus
    name: str | None = None
    email: str | None = None
    field: str | None = None  # Which column is at fault, for error rows.
    value: str | None = None  # The offending value, echoed back so the user can find it.
    error: str | None = None
    worker_id: UUID | None = None
    # The department role and subteam the row will land in, as the department spells them.
    role: str | None = None
    subteam: str | None = None


class WorkerImportResult(BaseModel):
    dry_run: bool
    # Whether the import would proceed (dry run) or did proceed. False when any row failed
    # validation, or when duplicates were found and the caller did not opt into skipping them.
    ok: bool
    total_rows: int
    valid: int
    created: int  # Always 0 on a dry run.
    duplicates: int
    duplicates_inactive: int
    errors: int
    results: list[WorkerImportRowResult]
