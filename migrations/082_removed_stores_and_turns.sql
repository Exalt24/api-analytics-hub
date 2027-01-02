-- A store removed with its figures leaves no connection, and Shopify's requests to erase its customers must still find the account (app/api/shopify_webhook.py).
-- A turn taken for work that has no row of its own: one campaign of a name being created, one job batch being stored (app/holds.py).
-- Safe to run twice.

create table if not exists shopify_removed (
    tenant_id  uuid        not null references tenant (id) on delete cascade,
    shop       text        not null,
    order_ids  text[]      not null default '{}',
    removed_at timestamptz not null default now(),
    primary key (tenant_id, shop)
);

create table if not exists work_turn (
    tenant_id  uuid        not null references tenant (id) on delete cascade,
    name       text        not null,
    held_until timestamptz not null,
    primary key (tenant_id, name)
);

alter table shopify_removed enable row level security;
alter table shopify_removed force row level security;
alter table work_turn enable row level security;
alter table work_turn force row level security;

grant select, insert, update, delete on shopify_removed to app_request;
grant select on shopify_removed to sync_worker;
grant select, insert, update, delete on work_turn to app_request;

drop policy if exists shopify_removed_by_tenant on shopify_removed;
create policy shopify_removed_by_tenant on shopify_removed
    using (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid);
drop policy if exists worker_all_removed_stores on shopify_removed;
create policy worker_all_removed_stores on shopify_removed
    to sync_worker using (true) with check (true);

drop policy if exists work_turn_by_tenant on work_turn;
create policy work_turn_by_tenant on work_turn
    using (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid);
