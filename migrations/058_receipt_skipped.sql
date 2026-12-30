-- Files in the watched folder that could not be taken, with why. The folder's cursor moves past them, so without this list they are never heard of again.
--
-- Safe to run twice.

create table if not exists receipt_skipped (
    id         uuid        primary key default gen_random_uuid(),
    tenant_id  uuid        not null references tenant (id) on delete cascade,
    path       text        not null,
    name       text        not null,
    reason     text        not null,
    at         timestamptz not null default now(),
    removed_at timestamptz,
    unique (tenant_id, path)
);

alter table receipt_skipped enable row level security;
alter table receipt_skipped force row level security;

grant select, insert, update on receipt_skipped to app_request;

drop policy if exists receipt_skipped_by_tenant on receipt_skipped;
create policy receipt_skipped_by_tenant on receipt_skipped
    using (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid);
