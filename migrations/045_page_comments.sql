-- Page comments waiting for a person, and what was already done to each comment (app/automations/comments.py). The action row is claimed before the call, so one
-- comment is never answered twice.
--
-- Safe to run twice.

create table if not exists page_comment (
    tenant_id       uuid        not null references tenant (id) on delete cascade,
    comment_id      text        not null,
    post_id         text,
    message         text        not null default '',
    reason          text        not null,
    suggested       text,
    suggested_reply text,
    status          text        not null default 'open' check (status in ('open', 'closed')),
    closed_by       text,
    created_at      timestamptz not null default now(),
    primary key (tenant_id, comment_id)
);

create table if not exists page_comment_action (
    tenant_id  uuid        not null references tenant (id) on delete cascade,
    key        text        not null,
    detail     jsonb       not null,
    at         timestamptz not null default now(),
    primary key (tenant_id, key)
);

alter table page_comment enable row level security;
alter table page_comment force row level security;
alter table page_comment_action enable row level security;
alter table page_comment_action force row level security;

grant select, insert, update on page_comment to app_request;
grant select, insert, update, delete on page_comment_action to app_request;

drop policy if exists page_comment_by_tenant on page_comment;
create policy page_comment_by_tenant on page_comment
    using (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid);
drop policy if exists page_comment_action_by_tenant on page_comment_action;
create policy page_comment_action_by_tenant on page_comment_action
    using (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid);
