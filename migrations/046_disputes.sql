-- The Shopify Payments disputes of each store as last read, with the order facts a person added (app/automations/disputes.py). Nothing is sent to Shopify from here.
-- A row in shopify_dispute_read is also what puts a store on the clock: the first read is asked for by a person.
--
-- Safe to run twice.

create table if not exists shopify_dispute (
    connection_id   uuid        not null references platform_connection (id) on delete cascade,
    dispute_id      text        not null,
    tenant_id       uuid        not null references tenant (id) on delete cascade,
    order_id        text,
    type            text        not null default '',
    status          text        not null default '',
    amount          bigint      not null default 0,
    currency        text        not null default '',
    initiated_at    text,
    evidence_due_by text,
    finalized_on    text,
    reason          text,
    facts           jsonb       not null default '{}',
    refreshed_at    timestamptz not null default now(),
    primary key (connection_id, dispute_id)
);

create table if not exists shopify_dispute_read (
    connection_id uuid        primary key references platform_connection (id) on delete cascade,
    tenant_id     uuid        not null references tenant (id) on delete cascade,
    read_at       timestamptz,
    tried_at      timestamptz not null default now(),
    problem       text
);

alter table shopify_dispute enable row level security;
alter table shopify_dispute force row level security;
alter table shopify_dispute_read enable row level security;
alter table shopify_dispute_read force row level security;

grant select, insert, update on shopify_dispute to app_request;
grant select, insert, update on shopify_dispute_read to app_request;
grant select on shopify_dispute_read to sync_worker;

drop policy if exists dispute_by_tenant on shopify_dispute;
create policy dispute_by_tenant on shopify_dispute
    using (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid);
drop policy if exists dispute_read_by_tenant on shopify_dispute_read;
create policy dispute_read_by_tenant on shopify_dispute_read
    using (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid);
drop policy if exists worker_all_dispute_reads on shopify_dispute_read;
create policy worker_all_dispute_reads on shopify_dispute_read
    to sync_worker using (true) with check (true);
