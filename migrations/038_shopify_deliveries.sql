-- One row per webhook Shopify delivered, kept so a repeat changes nothing after a restart or on a second process, and so the sale reported onward can be shown.
-- The key is per connection: one shop may be connected by more than one account, and each must get its own copy.
--
-- Safe to run twice.

create table if not exists shopify_delivery (
    connection_id  uuid        not null references platform_connection (id) on delete cascade,
    webhook_id     text        not null,
    tenant_id      uuid        not null references tenant (id) on delete cascade,
    topic          text        not null,
    order_id       text,
    -- what happened to the sale reported to the ad platform: null when this topic reports none
    conversion     text        check (conversion in ('sent', 'failed', 'skipped')),
    conversion_note text,
    received_at    timestamptz not null default now(),
    primary key (connection_id, webhook_id)
);

create index if not exists idx_delivery_tenant_received on shopify_delivery (tenant_id, received_at desc);

alter table shopify_delivery enable row level security;
alter table shopify_delivery force row level security;

grant select on shopify_delivery to app_request;
grant select, insert, update on shopify_delivery to sync_worker;

drop policy if exists delivery_by_tenant on shopify_delivery;
create policy delivery_by_tenant on shopify_delivery
    using (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid);
drop policy if exists worker_all_deliveries on shopify_delivery;
create policy worker_all_deliveries on shopify_delivery
    to sync_worker using (true) with check (true);
