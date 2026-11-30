import os
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# APP_ENV chooses the credentials file, and is therefore the one setting that cannot live in
# one. It comes from the shell — direnv's .envrc holds nothing else — and defaults to
# development, so a fresh clone runs against the local stack with no setup and production has
# to be asked for.
#
# Anything that is not exactly "production" is development, matching the strict equality
# is_production uses. CI sets APP_ENV=test and so reads the development file, which is
# harmless: real environment variables take precedence over a dotenv file, and CI passes all
# seven required ones. A missing file is not an error either, so nothing breaks where neither
# exists.
#
# Resolved from this module's own path rather than the process CWD. `env_file=".env"` only
# worked because the backend is always started from backend/; running pytest from the repo
# root silently read no file at all and fell through to whatever the shell happened to hold.
_BACKEND_ROOT = Path(__file__).resolve().parents[2]
_ENV_NAME = "production" if os.getenv("APP_ENV") == "production" else "development"
_ENV_FILE = _BACKEND_ROOT / f".env.{_ENV_NAME}"


class Settings(BaseSettings):
    # hide_input_in_errors: a failed validator otherwise prints the whole settings dict into the
    # start-up crash, secret key and Twilio token included, and that lands in the host's logs.
    model_config = SettingsConfigDict(env_file=_ENV_FILE, extra="ignore", hide_input_in_errors=True)

    # Supabase. The new-style API keys, not the legacy anon/service_role JWTs Supabase is
    # retiring — _check_supabase_keys refuses those. The secret key bypasses RLS and is the
    # backend's only database credential; the publishable key is what the SPA ships, and the
    # backend uses it only to check a password the way the SPA would.
    supabase_url: str
    supabase_publishable_key: str
    supabase_secret_key: str
    # Verification keys (JWKS). A token naming an unknown key id triggers a re-fetch, so it is
    # rate-limited: otherwise any request with a made-up `kid` made the API call Supabase, and a
    # stream of them was a free way to slow every request down.
    jwks_refresh_cooldown_seconds: int = Field(default=60, ge=0)
    jwks_fetch_timeout_seconds: float = Field(default=5.0, gt=0)

    # Twilio
    twilio_account_sid: str
    twilio_auth_token: str
    twilio_from_number: str

    # App
    # Defaulted from the same resolution that picked the file above, so the two cannot drift:
    # a .env.production that forgets to set APP_ENV still reports production.
    app_env: str = _ENV_NAME
    allowed_origins: list[str] = ["http://localhost:5173", "http://localhost:3000"]
    # Base URL for the links embedded in SMS. The default suits local development only —
    # a worker receiving a localhost link cannot open it, so _check_frontend_url below
    # refuses to start in production with this left unset.
    frontend_url: str = "http://localhost:5173"
    log_level: str = "INFO"  # Defaults to INFO; can be DEBUG, INFO, WARNING, ERROR

    # Concurrency / connection pool (see core/concurrency.py and core/supabase.py).
    # The request thread pool must stay <= db_max_connections so every concurrently running
    # handler can acquire a Supabase connection without hitting the pool timeout. The gap between
    # the two reserves connections for the background reminder job (runs on its own thread).
    db_max_connections: int = 24
    db_max_keepalive_connections: int = 12
    db_pool_timeout: float = 10.0
    request_thread_pool_size: int = 20

    # Bulk CSV worker import (see service/workers/service.py). The uploaded file is read fully into
    # memory and parsed synchronously on a request thread, so both bounds are needed to keep a
    # mis-selected file from occupying a worker thread indefinitely.
    max_import_file_bytes: int = 2_000_000
    max_import_rows: int = 1_000

    # Country code applied to phone numbers entered without one, e.g. "4165550101" -> "+14165550101".
    default_phone_country_code: str = "+1"

    # Availability cut-off (see service/availabilities/service.py). Workers are asked for the dates
    # they CANNOT serve, and a date stops accepting answers this many days before it falls, so a
    # rota is not undermined by an answer arriving too late to act on. The default of 0 closes only
    # dates already past — "you cannot enter September's availability in October".
    availability_notice_days: int = Field(default=0, ge=0)

    # Monthly leads (see service/monthly_leads/service.py) — the "Teacher of the Month" a head names
    # for a department. Enforced in the service rather than by a constraint, since capping a count
    # across rows would need a trigger.
    max_monthly_leads: int = Field(default=3, ge=1)

    # Reminder scheduling (see service/reminders/service.py). The background scheduler runs three
    # jobs: the pre-service reminder sweep every 15 minutes (each rota picks its own hour and zone),
    # the daily availability-prompt sweep, and the "you have been scheduled" notice, often enough to
    # feel immediate without polling hard. The notice interval is the worst-case delay between a
    # schedule being created and its workers hearing about it.
    #
    # reminder_hour is the default hour for a new rota's reminders (each rota stores its own hour and
    # zone, chosen by the head who generates it) and the hour of the daily availability-prompt sweep,
    # which runs in church_timezone. The earliest/latest pair is the window a head may choose from,
    # so nobody can schedule a text for the middle of the night.
    reminder_hour: int = Field(default=8, ge=0, le=23)
    reminder_earliest_hour: int = Field(default=7, ge=0, le=23)
    reminder_latest_hour: int = Field(default=21, ge=0, le=23)
    notice_interval_minutes: int = Field(default=10, ge=1, le=1440)

    # In-app feedback (see service/feedback/service.py). Both credentials default to None, and
    # with either unset the endpoint reports itself disabled and the frontend hides the form —
    # better than offering volunteers a button that 500s. The repo is "owner/name".
    #
    # Prefixed rather than named GITHUB_TOKEN because direnv exports these into every shell
    # opened in the repo, and the gh CLI silently prefers a GITHUB_TOKEN in the environment
    # over its own stored credentials.
    #
    # The issue tracker this posts to is public, so the body carries a worker id and never a name,
    # an email or a phone number. Keep it that way if you extend the payload.
    feedback_github_token: str | None = None
    feedback_github_repo: str | None = None
    # Per-worker cap, counted in memory over a rolling hour. One frustrated volunteer holding down
    # Send should not be able to fill a public tracker.
    feedback_max_per_hour: int = Field(default=5, ge=1)

    # Texts a head sends by hand — "remind this rota now", "prompt my department now" — can repeat
    # once per this many minutes for the same rota or department. Both re-text everybody every
    # time, so without it one held-down button is a Twilio bill and a dozen buzzing phones.
    manual_send_cooldown_minutes: int = Field(default=15, ge=0)
    # GitHub is a third party on a request thread, so the call is bounded rather than left to hang
    # onto a worker thread until the client gives up.
    feedback_timeout_seconds: float = Field(default=10.0, gt=0)

    # How long a worker's availability link stays valid. The token behind it is reused rather than
    # minted per message, so a link texted with last month's prompt still opens; hence days, not
    # hours. (The table is still called confirmation_tokens, after the feature it outlived.)
    confirmation_token_ttl_days: int = Field(default=45, ge=1)

    # Attendance (see service/attendance/). An operator marks the people who turned up and then
    # closes attendance once; everyone left untapped is stamped absent at that moment, and a
    # attendance nobody closes records nothing at all. The grace period is the slack between a
    # service's start_time and the point an arrival counts as late - ten minutes is about how long
    # it takes a car park to empty, and zero is legitimate for a department that means 09:00. The
    # judgement is stamped onto the row at the tap, so raising this later cannot quietly un-late a
    # report a head has already acted on; the ceiling exists because a grace longer than two hours
    # outlasts most services and would make lateness unrecordable.
    attendance_grace_minutes: int = Field(default=10, ge=0, le=120)

    # The repeat-absentee window. Ninety days is roughly a quarter, about twelve Sundays, so the
    # default pair reads as "missed two of their turns this quarter" - a conversation rather than
    # an accusation. The floor stops a window so short that one bad fortnight names somebody; the
    # ceiling stops one so long it drags in people who have since left. A threshold of zero would
    # name every worker who has ever served, hence the floor of one.
    attendance_window_days: int = Field(default=90, ge=7, le=730)
    attendance_repeat_threshold: int = Field(default=2, ge=1, le=50)

    # The church's own clock (see service/attendance/rules.py). Every date and time in this schema
    # is zone-less - scheduled_date is a date and start_time a bare time - so "is 09:05 late for a
    # 09:00 service" can only be answered against a named zone. A server running in UTC comparing
    # now() against a 09:00 Toronto service would make the entire rota four hours late. Validated
    # below so a typo fails to boot rather than at the first check-in.
    #
    # It is also the zone the availability-prompt cron runs in, and the default zone offered for a
    # new rota's reminders. Before both were pinned to it, the crons ran in the server's UTC and
    # texted people at 2-3am.
    church_timezone: str = "America/Edmonton"

    @model_validator(mode="after")
    def _check_church_timezone(self) -> "Settings":
        """Fail fast on an unknown IANA zone rather than at the first check-in.

        Raises:
            ValueError: If church_timezone is not a zone this system knows.
        """
        try:
            ZoneInfo(self.church_timezone)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(
                f"church_timezone must be an IANA zone name such as America/Edmonton (got {self.church_timezone!r})"
            ) from exc
        return self

    @model_validator(mode="after")
    def _check_reminder_window(self) -> "Settings":
        """Fail fast if the reminder window is inverted or leaves out the default hour.

        Raises:
            ValueError: If reminder_earliest_hour <= reminder_hour <= reminder_latest_hour does not hold.
        """
        if not self.reminder_earliest_hour <= self.reminder_hour <= self.reminder_latest_hour:
            raise ValueError(
                "reminder_hour must lie within reminder_earliest_hour..reminder_latest_hour "
                f"(got {self.reminder_hour} outside {self.reminder_earliest_hour}..{self.reminder_latest_hour})"
            )
        return self

    @model_validator(mode="after")
    def _check_pool_sizes(self) -> "Settings":
        """Fail fast if the request thread pool would outsize the DB connection pool.

        Raises:
            ValueError: If request_thread_pool_size exceeds db_max_connections.
        """
        if self.request_thread_pool_size > self.db_max_connections:
            raise ValueError(
                "request_thread_pool_size must be <= db_max_connections "
                f"(got {self.request_thread_pool_size} > {self.db_max_connections})"
            )
        return self

    @model_validator(mode="after")
    def _check_supabase_keys(self) -> "Settings":
        """Fail fast on a legacy API key, or on the two keys in each other's places.

        Supabase accepts either generation of key, so neither mistake errors where it is made. A
        legacy JWT keeps working until the day it is disabled in the dashboard, and then takes
        the whole API down at once. A publishable key in the secret slot gives a client bound by
        RLS, which this app grants almost nothing, so every query comes back empty or refused
        far from the cause.

        Raises:
            ValueError: If either key lacks its sb_ prefix.
        """
        for name, value, prefix in (
            ("SUPABASE_SECRET_KEY", self.supabase_secret_key, "sb_secret_"),
            ("SUPABASE_PUBLISHABLE_KEY", self.supabase_publishable_key, "sb_publishable_"),
        ):
            if value.startswith(prefix):
                continue
            if value.startswith("eyJ"):
                hint = "this is a legacy JWT key (anon or service_role)"
            elif value.startswith(("sb_secret_", "sb_publishable_")):
                hint = "the publishable and secret keys look swapped"
            else:
                hint = "this is not a Supabase API key"
            # Never echo the value: one of these is the database's master credential.
            raise ValueError(f"{name} must start with {prefix} — {hint}. See Supabase → Settings → API Keys.")
        return self

    @model_validator(mode="after")
    def _check_frontend_url(self) -> "Settings":
        """Fail fast if production would send SMS links nobody outside the server can open.

        This is the one setting whose misconfiguration is invisible from inside the app: the
        request succeeds, Twilio accepts the message, and the failure surfaces only when a worker
        taps a dead link. Note it can only fire when APP_ENV is actually set to "production".

        Raises:
            ValueError: If frontend_url is missing a scheme, or still points at localhost in
                production.
        """
        if not self.frontend_url.startswith(("http://", "https://")):
            raise ValueError(f"frontend_url must include a scheme, e.g. https://... (got {self.frontend_url!r})")
        if self.is_production and ("localhost" in self.frontend_url or "127.0.0.1" in self.frontend_url):
            raise ValueError(
                "frontend_url still points at localhost in production — set FRONTEND_URL to the "
                "public address of the app, or every SMS link will be unopenable"
            )
        return self

    @property
    def is_production(self) -> bool:
        """Check if the application is running in production environment.

        Returns:
            bool: True if app_env is 'production', False otherwise.
        """
        return self.app_env == "production"


settings = Settings()  # type: ignore[call-arg]
