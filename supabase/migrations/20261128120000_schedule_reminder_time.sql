-- ============================================================
-- Migration: Each rota chooses the hour and zone its reminders go out in
--
-- The reminder sweep used to be an APScheduler cron at settings.reminder_hour
-- with no timezone, so it ran at 08:00 in the server's zone. The server runs
-- in UTC, so reminders reached phones at 2-3am in North America. It also asked
-- this RPC for "today" with Python's date.today(), which is the UTC date.
--
-- A head now picks both the hour and the zone when generating a rota, and both
-- are stored on the schedule like reminder_days_before. Every existing row is
-- backfilled to 08:00 America/Edmonton (the church's zone) by the column defaults.
--
-- Because each schedule can have its own zone, Python can no longer pass one
-- "today". The RPC takes the current instant and works out each schedule's
-- local date and hour itself. The sweep runs every 15 minutes, and a reminder
-- is due once its local hour has arrived. The assignment_reminder_sends
-- primary key still makes each send happen once, and a sweep missed while the
-- app was down is caught up by the next one, until local midnight.
--
-- The 07:00-21:00 window is enforced by the API (Settings), not here. This
-- table only refuses an hour that is not an hour at all.
-- ============================================================

-- `at time zone` raises on a name Postgres does not know. Inside the reminder
-- RPC that would fail the whole call, so one bad row would stop every rota's
-- reminders. The check constraint below keeps such a row out.
-- Marked immutable so a check constraint may call it. That is a slight
-- stretch, since the zone database can change with a Postgres upgrade, but a
-- zone being removed is vanishingly rare.
create or replace function public.is_valid_timezone(tz text)
returns boolean
language plpgsql immutable as $$
begin
    perform now() at time zone tz;
    return true;
exception when others then
    return false;
end;
$$;

comment on function public.is_valid_timezone is
    'True if Postgres can convert to this zone name. Guards schedules.reminder_timezone, since '
    'one unknown zone would make get_assignments_due_for_reminder fail for every rota.';

alter table public.schedules
    add column reminder_hour smallint not null default 8
        constraint chk_schedules_reminder_hour check (reminder_hour between 0 and 23),
    add column reminder_timezone text not null default 'America/Edmonton'
        constraint chk_schedules_reminder_timezone check (public.is_valid_timezone(reminder_timezone));

comment on column public.schedules.reminder_hour is
    'Local hour (in reminder_timezone) from which this rota''s reminders go out on the day each lead time falls.';
comment on column public.schedules.reminder_timezone is
    'IANA zone that reminder_hour and the reminder date are judged in, e.g. America/Edmonton.';

drop function if exists public.get_assignments_due_for_reminder(date);

create function public.get_assignments_due_for_reminder(check_at timestamptz)
returns table (
    assignment_id uuid,
    schedule_id   uuid,
    worker_id     uuid,
    days_before   smallint,
    workers       json,
    schedules     json
)
language sql stable as $$
    select
        sa.id as assignment_id,
        sa.schedule_id,
        sa.worker_id,
        lead_time.days_before,
        row_to_json(w) as workers,
        row_to_json(s) as schedules
    from public.schedules s
    cross join lateral unnest(s.reminder_days_before) as lead_time(days_before)
    cross join lateral (select check_at at time zone s.reminder_timezone as at) as local_now
    join public.schedule_assignments sa on sa.schedule_id = s.id
    join public.workers              w  on w.id = sa.worker_id
    where
        -- Past rotas cannot be due. This used to run once a day and now runs every 15
        -- minutes, so skip them before the per-row zone arithmetic. A day of slack
        -- covers every zone, none of which is more than 14 hours from UTC.
        s.scheduled_date >= (check_at at time zone 'UTC')::date - 1
        and (s.scheduled_date - lead_time.days_before) = local_now.at::date
        and extract(hour from local_now.at) >= s.reminder_hour
        and s.finalized_at is not null
        and w.is_active
        and w.phone is not null
        and w.sms_blocked_at is null
        -- Absence of a row is what makes a lead time due. Probes the composite primary
        -- key; there is no second index to keep in step.
        and not exists (
            select 1
            from public.assignment_reminder_sends ars
            where ars.assignment_id = sa.id
              and ars.days_before   = lead_time.days_before
        )
    order by sa.worker_id, s.scheduled_date, lead_time.days_before desc;
$$;

comment on function public.get_assignments_due_for_reminder is
    'One row per (assignment, lead time) whose reminder is due at check_at: the lead time falls on '
    'the local date in the schedule''s reminder_timezone, and its local hour has reached '
    'reminder_hour. The first column is assignment_id, not id - the caller must pass days_before '
    'back when marking the send, or the same reminder goes out again on the next sweep.';
