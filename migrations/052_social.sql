-- Social publishing: the accounts a tenant posts from (credentials encrypted) and the posts waiting for their time.
-- A post is claimed before it is sent and is never sent twice by itself: a lost answer leaves it 'unknown' for a person to check.
--
-- Safe to run twice.

create table if not exists social_account (
    id              uuid        primary key default gen_random_uuid(),
    tenant_id       uuid        not null references tenant (id) on delete cascade,
    network         text        not null check (network in ('bluesky', 'pinterest')),
    account         text        not null check (length(account) between 1 and 200),
    credentials_enc bytea,
    created_at      timestamptz not null default now(),
    removed_at      timestamptz,
    unique (tenant_id, network, account),
    unique (tenant_id, id)
);

create table if not exists social_post (
    id          uuid        primary key default gen_random_uuid(),
    tenant_id   uuid        not null references tenant (id) on delete cascade,
    account_id  uuid        not null,
    text        text        not null default '',
    title       text        not null default '',
    image_url   text        not null default '',
    link        text        not null default '',
    publish_at  timestamptz not null default now(),
    state       text        not null default 'queued' check (state in ('queued', 'sending', 'published', 'failed', 'unknown', 'cancelled')),
    result      text        not null default '',
    detail      text        not null default '',
    claimed_at  timestamptz,
    created_at  timestamptz not null default now(),
    foreign key (tenant_id, account_id) references social_account (tenant_id, id) on delete cascade
);

create index if not exists idx_social_post_due on social_post (publish_at) where state = 'queued';

-- a press that went unanswered can be pressed again: the same key queues no second post
alter table social_post add column if not exists send_key text;
create unique index if not exists idx_social_post_send_key on social_post (tenant_id, send_key) where send_key is not null;

do $$
declare t text;
begin
    foreach t in array array['social_account', 'social_post'] loop
        execute format('alter table %I enable row level security', t);
        execute format('alter table %I force row level security', t);
        execute format('grant select, insert, update on %I to app_request, sync_worker', t);
        execute format('drop policy if exists by_tenant on %I', t);
        execute format('create policy by_tenant on %I using (tenant_id = nullif(current_setting(''app.tenant_id'', true), '''')::uuid)', t);
        execute format('drop policy if exists worker_all on %I', t);
        execute format('create policy worker_all on %I to sync_worker using (true) with check (true)', t);
    end loop;
end $$;
