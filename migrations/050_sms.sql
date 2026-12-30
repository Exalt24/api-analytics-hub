-- The SMS platform: who may send (10DLC brand, campaign, number), who agreed to be texted, and the outbox the clock sends from.
-- The outbox is one row per message key, so a retried API call queues nothing twice, and a row is claimed before it is sent so two workers never
-- send the same text.
--
-- Safe to run twice.

create table if not exists sms_brand (
    tenant_id   uuid not null references tenant (id) on delete cascade,
    brand_id    text not null,
    type        text not null check (type in ('sole_proprietor', 'low_volume_standard', 'standard')),
    tax_id      text,
    status      text not null default 'pending' check (status in ('pending', 'verified', 'rejected', 'suspended')),
    standard_daily_cap integer check (standard_daily_cap > 0),
    primary key (tenant_id, brand_id)
);

create table if not exists sms_campaign (
    tenant_id     uuid not null,
    campaign_id   text not null,
    brand_id      text not null,
    use_case      text not null,
    marketing     boolean not null,
    opt_out_reply text not null,
    help_reply    text not null,
    status        text not null default 'pending' check (status in ('pending', 'approved', 'rejected', 'suspended')),
    primary key (tenant_id, campaign_id),
    foreign key (tenant_id, brand_id) references sms_brand (tenant_id, brand_id) on delete cascade
);

-- a number belongs to one tenant in the whole system: an inbound text finds its owner by it
create table if not exists sms_number (
    e164        text primary key,
    tenant_id   uuid not null,
    campaign_id text not null,
    foreign key (tenant_id, campaign_id) references sms_campaign (tenant_id, campaign_id) on delete cascade
);

create table if not exists sms_opt_in (
    tenant_id   uuid not null,
    campaign_id text not null,
    recipient   text not null,
    time_zone   text,
    recorded_at timestamptz not null default now(),
    primary key (tenant_id, campaign_id, recipient),
    foreign key (tenant_id, campaign_id) references sms_campaign (tenant_id, campaign_id) on delete cascade
);

create table if not exists sms_opt_out (
    tenant_id   uuid not null references tenant (id) on delete cascade,
    from_number text not null,
    recipient   text not null,
    recorded_at timestamptz not null default now(),
    primary key (tenant_id, from_number, recipient)
);

create table if not exists sms_message (
    tenant_id     uuid not null references tenant (id) on delete cascade,
    key           text not null,
    from_number   text not null,
    to_number     text not null,
    body          text not null,
    segments      integer not null,
    state         text not null default 'queued' check (state in ('queued', 'sending', 'sent', 'delivered', 'undelivered', 'dead', 'unknown')),
    attempts      integer not null default 0,
    not_before    timestamptz not null default now(),
    provider      text,
    part_ids      text[] not null default '{}',
    delivered_ids text[] not null default '{}',
    detail        text not null default '',
    cost_minor    integer not null default 0,
    -- what the tenant's prepaid wallet paid for it, when the tenant has a price for an SMS segment
    charged_minor    bigint not null default 0,
    charged_currency text,
    created_at    timestamptz not null default now(),
    sent_at       timestamptz,
    primary key (tenant_id, key)
);

create index if not exists idx_sms_message_due on sms_message (not_before) where state = 'queued';

-- a text a person sent to one of the numbers, and what was answered automatically
create table if not exists sms_inbound (
    id          bigserial primary key,
    tenant_id   uuid not null references tenant (id) on delete cascade,
    from_number text not null,
    to_number   text not null,
    body        text not null,
    received_at timestamptz not null default now()
);

do $$
declare t text;
begin
    foreach t in array array['sms_brand', 'sms_campaign', 'sms_number', 'sms_opt_in', 'sms_opt_out', 'sms_message', 'sms_inbound'] loop
        execute format('alter table %I enable row level security', t);
        execute format('alter table %I force row level security', t);
        execute format('grant select, insert, update, delete on %I to app_request, sync_worker', t);
        execute format('drop policy if exists by_tenant on %I', t);
        execute format('create policy by_tenant on %I using (tenant_id = nullif(current_setting(''app.tenant_id'', true), '''')::uuid)', t);
        execute format('drop policy if exists worker_all on %I', t);
        execute format('create policy worker_all on %I to sync_worker using (true) with check (true)', t);
    end loop;
end $$;

grant usage, select on sequence sms_inbound_id_seq to app_request, sync_worker;
