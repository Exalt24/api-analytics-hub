-- One row per shipped order followed through tracking (app/automations/shipping.py). `state` is what app/orchestration/ship_flow.py has finished for the order, so a run
-- that stopped half way is run again without repeating a step. `lease_until` stops two runs of one order at once.
--
-- Safe to run twice.

create table if not exists shipment (
    tenant_id       uuid        not null references tenant (id) on delete cascade,
    order_id        text        not null,
    tracking_number text        not null,
    carrier         integer,
    email           text,
    value           numeric,
    currency        text,
    items           jsonb       not null default '[]',
    shipped_at      text,
    state           jsonb       not null default '{}',
    status          text        not null default 'pending' check (status in ('pending', 'tracking', 'needs_fix', 'delivered', 'problem', 'stopped', 'failed')),
    note            text,
    tracking_status text,
    delivered_at    timestamptz,
    task_status     text,
    attempts        integer     not null default 0,
    lease_until     timestamptz,
    created_at      timestamptz not null default now(),
    updated_at      timestamptz not null default now(),
    primary key (tenant_id, order_id)
);

create index if not exists idx_shipment_number on shipment (tenant_id, tracking_number);
create index if not exists idx_shipment_pending on shipment (updated_at) where status = 'pending';

alter table shipment enable row level security;
alter table shipment force row level security;

grant select, insert, update on shipment to app_request;
grant select on shipment to sync_worker;

drop policy if exists shipment_by_tenant on shipment;
create policy shipment_by_tenant on shipment
    using (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid);
drop policy if exists worker_all_shipments on shipment;
create policy worker_all_shipments on shipment
    to sync_worker using (true) with check (true);
