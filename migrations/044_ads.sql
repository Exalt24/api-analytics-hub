-- Ad plans and every write to the ad account (app/automations/ads.py). A plan changes nothing until a person confirms it; `ad_write` is only ever added to.
--
-- Safe to run twice.

create table if not exists ad_plan (
    id           uuid        primary key default gen_random_uuid(),
    tenant_id    uuid        not null references tenant (id) on delete cascade,
    since        date        not null,
    day          date        not null,
    currency     text        not null default '',
    policy       jsonb       not null,
    stats        jsonb       not null default '[]',
    actions      jsonb       not null default '[]',
    notes        jsonb       not null default '[]',
    campaigns    jsonb       not null default '[]',
    trigger      text        not null check (trigger in ('person', 'clock')),
    created_at   timestamptz not null default now(),
    applied_at   timestamptz,
    lease_until  timestamptz
);

create index if not exists idx_ad_plan_tenant on ad_plan (tenant_id, created_at desc);

create table if not exists ad_write (
    id        bigint      generated always as identity primary key,
    tenant_id uuid        not null references tenant (id) on delete cascade,
    plan_id   uuid        references ad_plan (id) on delete set null,
    key       text        not null,
    kind      text        not null,
    object_id text        not null,
    before    text        not null default '',
    after     text        not null default '',
    outcome   text        not null,
    detail    text        not null default '',
    actor     text        not null,
    at        timestamptz not null default now()
);

create index if not exists idx_ad_write_key on ad_write (tenant_id, key);

alter table ad_plan enable row level security;
alter table ad_plan force row level security;
alter table ad_write enable row level security;
alter table ad_write force row level security;

revoke update, delete on ad_write from app_request;
grant select, insert, update on ad_plan to app_request;
grant select, insert on ad_write to app_request;

drop policy if exists ad_plan_by_tenant on ad_plan;
create policy ad_plan_by_tenant on ad_plan
    using (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid);
drop policy if exists ad_write_by_tenant on ad_write;
create policy ad_write_by_tenant on ad_write
    using (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid);
