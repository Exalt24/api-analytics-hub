-- The tools the hub acts through (tracking, tasks, files, receipt reading, ads, page comments), one per tenant and tool. Unlike platform_connection these are not synced for figures.
-- The credential is one AES-GCM blob bound to the row; the request role may write it and never read it back.
-- hook_token names the row in a webhook URL: it routes a delivery to its tenant, and the vendor's signature is what authenticates it.
--
-- Safe to run twice.

create table if not exists tool_connection (
    id          uuid        primary key,
    tenant_id   uuid        not null references tenant (id) on delete cascade,
    tool        text        not null,
    account     text        not null default '',
    credentials_enc bytea   not null,
    settings    jsonb       not null default '{}',
    hook_token  text        not null unique,
    problem     text,
    next_run_at timestamptz not null default now(),
    created_at  timestamptz not null default now(),
    unique (tenant_id, tool)
);

alter table tool_connection enable row level security;
alter table tool_connection force row level security;

revoke all on tool_connection from app_request;
grant select (id, tenant_id, tool, account, settings, hook_token, problem, next_run_at, created_at) on tool_connection to app_request;
grant insert, update, delete on tool_connection to app_request;
grant select, update on tool_connection to sync_worker;

drop policy if exists tool_by_tenant on tool_connection;
create policy tool_by_tenant on tool_connection
    using (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid);
drop policy if exists worker_all_tools on tool_connection;
create policy worker_all_tools on tool_connection
    to sync_worker using (true) with check (true);
