-- Paying sales reps their commission through Stripe Connect (app/billing/payouts.py), on top of the commissions of 023 and the access matrix of 022.
--   commission_payout_account  the Stripe account a rep is paid into, one per rep.
--   commission_payout          one transfer to a rep in one currency. It is written as 'sending' before Stripe is asked; the unique idempotency key means a repeated request settles
--                              the same row. 'failed' (Stripe said no) leaves the money owed; 'unknown' (no answer) stays counted until the same request is sent again.
-- An admin, who may create commission rows, opens accounts and pays; a rep reads their own. Row level security is forced on both. Safe to run twice. Needs 022 and 023.

create table if not exists commission_payout_account (
    tenant_id        uuid        not null references tenant (id) on delete cascade,
    rep_user_id      uuid        not null,
    provider_account text        not null,
    created_at       timestamptz not null default now(),
    primary key (tenant_id, rep_user_id),
    foreign key (rep_user_id, tenant_id) references portal_user (id, tenant_id) on delete cascade
);

create table if not exists commission_payout (
    id              uuid        primary key default gen_random_uuid(),
    tenant_id       uuid        not null references tenant (id) on delete cascade,
    rep_user_id     uuid        not null,
    currency        char(3)     not null,
    amount_minor    bigint      not null check (amount_minor > 0),
    status          text        not null default 'sending' check (status in ('sending', 'paid', 'failed', 'unknown')),
    transfer_id     text,
    problem         text,
    idempotency_key text        not null,
    created_at      timestamptz not null default now(),
    unique (tenant_id, idempotency_key),
    foreign key (rep_user_id, tenant_id) references portal_user (id, tenant_id) on delete cascade
);
create index if not exists idx_commission_payout_rep on commission_payout (tenant_id, rep_user_id, currency);

alter table commission_payout_account enable row level security;
alter table commission_payout_account force row level security;
alter table commission_payout enable row level security;
alter table commission_payout force row level security;

drop policy if exists commission_payout_account_read on commission_payout_account;
create policy commission_payout_account_read on commission_payout_account for select
    using (tenant_id = portal_tenant() and portal_allows('commissions', 'read', null, rep_user_id));
drop policy if exists commission_payout_account_add on commission_payout_account;
create policy commission_payout_account_add on commission_payout_account for insert
    with check (tenant_id = portal_tenant() and portal_allows('commissions', 'create', null, rep_user_id));

drop policy if exists commission_payout_read on commission_payout;
create policy commission_payout_read on commission_payout for select
    using (tenant_id = portal_tenant() and portal_allows('commissions', 'read', null, rep_user_id));
drop policy if exists commission_payout_add on commission_payout;
create policy commission_payout_add on commission_payout for insert
    with check (tenant_id = portal_tenant() and portal_allows('commissions', 'create', null, rep_user_id));
drop policy if exists commission_payout_settle on commission_payout;
create policy commission_payout_settle on commission_payout for update
    using (tenant_id = portal_tenant() and portal_allows('commissions', 'create', null, rep_user_id))
    with check (tenant_id = portal_tenant() and portal_allows('commissions', 'create', null, rep_user_id));

grant select, insert on commission_payout_account to app_request;
grant select, insert on commission_payout to app_request;
grant update (status, transfer_id, problem) on commission_payout to app_request;
