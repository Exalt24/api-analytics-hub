-- A monthly report by email for a client, switched on from the Reports page. One row for each account: who receives it and from which day of the month.
--
-- WHY ONLY THIS MUCH. What was sent is already recorded: report_run (009) keeps the deck of each month and when it was delivered, so scripts/send_monthly_reports.py reads this table,
-- builds the deck for the month that has just ended through the same claim as the API, sends it and marks that run delivered. Running it twice sends nothing twice.
--
-- The day stops at 28 so that every month has it. The delivery worker reads every account's row, as the alert delivery does (020); the request role sees its own.
--
-- Safe to run twice. Needs 009.

create table if not exists report_schedule (
    tenant_id     uuid        primary key references tenant (id) on delete cascade,
    email         text        not null check (length(email) <= 254 and email ~ '^[^@[:space:],;<>]+@[^@[:space:],;<>]+[.][^@[:space:],;<>]+$'),
    day_of_month  integer     not null default 1 check (day_of_month between 1 and 28),
    enabled       boolean     not null default true,
    updated_at    timestamptz not null default now()
);

alter table report_schedule enable row level security;
alter table report_schedule force row level security;

drop policy if exists report_schedule_by_tenant on report_schedule;
create policy report_schedule_by_tenant on report_schedule
    using (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)
    with check (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid);

drop policy if exists report_schedule_worker on report_schedule;
create policy report_schedule_worker on report_schedule for select to sync_worker using (true);

grant usage on schema public to sync_worker;
grant select, insert, update, delete on report_schedule to app_request;
grant select on report_schedule to sync_worker;
