-- Receipts that were read (app/automations/receipts.py): the figures, what did not add up, and where the file was filed. The same file (by hash) is kept once per tenant.
--
-- Safe to run twice.

create table if not exists receipt (
    id             uuid        primary key default gen_random_uuid(),
    tenant_id      uuid        not null references tenant (id) on delete cascade,
    sha256         text        not null,
    name           text        not null,
    source         text        not null check (source in ('upload', 'dropbox')),
    fields         jsonb       not null default '{}',
    problems       jsonb       not null default '[]',
    status         text        not null check (status in ('ok', 'needs_review', 'confirmed')),
    filed_path     text,
    filed_link     text,
    filing_problem text,
    created_at     timestamptz not null default now(),
    confirmed_at   timestamptz,
    unique (tenant_id, sha256)
);

alter table receipt enable row level security;
alter table receipt force row level security;

grant select, insert, update on receipt to app_request;

drop policy if exists receipt_by_tenant on receipt;
create policy receipt_by_tenant on receipt
    using (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid);
