-- 028: Stripe disputes, an audit trail for the webhook receiver and a dead letter state for events that cannot be applied.
--
-- What it adds to 012 and 023:
--   billing_dispute        one row for each provider dispute (dp_...): the payment it is about, the amount, what was held from the wallet, and how it ended.
--   billing_webhook_audit  one append-only row for each attempt to apply a provider event: what it was, what happened and why. Nobody updates or deletes one.
--   billing_account        a sixth kind, `disputes`: credit taken out of a wallet while a dispute is open. It is created the first time a tenant has a dispute.
--   billing_transaction    three more kinds: dispute_hold, dispute_won and dispute_lost.
--   billing_webhook_event  a fourth status, `dead` (an event that can never be applied, or that was held and tried too many times) and the attempt count.
--   billing_notification   three more kinds: dispute_opened, dispute_lost and dead_letter.
--
-- Money: a dispute that has moved funds (any status that does not start with `warning`) takes what the wallet still holds, up to the disputed amount, out of the
-- wallet into `disputes`. Won puts it back. Lost writes it off against provider_clearing, like a refund. What the customer had already spent is not clawed back
-- below zero; it is stored as shortfall_minor on the dispute row. A payment made for an invoice moves no wallet money, so only the row and a notice are written.
--
-- Safe to run twice.

alter table billing_account drop constraint if exists billing_account_kind_check;
alter table billing_account add constraint billing_account_kind_check
    check (kind in ('wallet', 'platform_revenue', 'provider_clearing', 'refunds', 'adjustments', 'disputes'));

alter table billing_transaction drop constraint if exists billing_transaction_kind_check;
alter table billing_transaction add constraint billing_transaction_kind_check
    check (kind in ('topup', 'usage', 'refund', 'usage_refund', 'adjustment', 'subscription_payment', 'invoice_payment', 'invoice_refund',
                    'dispute_hold', 'dispute_won', 'dispute_lost'));

alter table billing_webhook_event drop constraint if exists billing_webhook_event_status_check;
alter table billing_webhook_event add constraint billing_webhook_event_status_check check (status in ('processed', 'ignored', 'held', 'dead'));
alter table billing_webhook_event add column if not exists attempts integer not null default 0 check (attempts >= 0);

alter table billing_notification drop constraint if exists billing_notification_kind_check;
alter table billing_notification add constraint billing_notification_kind_check
    check (kind in ('payment_failed', 'subscription_past_due', 'subscription_canceled', 'refund_held', 'dispute_opened', 'dispute_lost', 'dead_letter', 'rep_payout_problem'));  -- the last is 064's, listed so a re-run keeps its rows

create table if not exists billing_dispute (
    id                   uuid        primary key default gen_random_uuid(),
    tenant_id            uuid        not null references tenant (id) on delete cascade,
    provider_dispute_id  text        not null check (length(provider_dispute_id) between 1 and 255),
    payment_id           uuid        not null references billing_payment (id),
    provider_payment_id  text        not null,
    amount_minor         bigint      not null check (amount_minor > 0),
    currency             char(3)     not null check (currency ~ '^[A-Z]{3}$'),
    reason               text,
    -- the provider's own status as of the last event applied: needs_response, under_review, warning_needs_response, warning_under_review, warning_closed, won, lost
    status               text        not null check (length(status) between 1 and 40),
    -- what was taken out of the wallet while it was open, and what the wallet could not cover
    held_minor           bigint      not null default 0 check (held_minor >= 0),
    shortfall_minor      bigint      not null default 0 check (shortfall_minor >= 0),
    -- null while open; won, lost or closed (a warning that ended without a charge back) after
    outcome              text        check (outcome in ('won', 'lost', 'closed')),
    opened_at            timestamptz not null default now(),
    closed_at            timestamptz,
    unique (tenant_id, provider_dispute_id),
    constraint held_never_above_the_dispute check (held_minor <= amount_minor),
    constraint held_and_shortfall_make_the_amount check (held_minor + shortfall_minor <= amount_minor),
    constraint closed_has_an_outcome check ((outcome is null) = (closed_at is null))
);

create index if not exists idx_billing_dispute_payment on billing_dispute (tenant_id, payment_id);

create table if not exists billing_webhook_audit (
    id                  bigserial   primary key,
    tenant_id           uuid        not null references tenant (id) on delete cascade,
    provider_event_id   text        not null,
    event_type          text        not null,
    -- the provider object the event was about (a dispute, a payment intent, a subscription), so one thing's history can be read in order
    subject_ref         text,
    status              text        not null check (status in ('processed', 'ignored', 'held', 'dead')),
    detail              text,
    attempt             integer     not null check (attempt >= 1),
    recorded_at         timestamptz not null default now()
);

create index if not exists idx_billing_webhook_audit_event on billing_webhook_audit (tenant_id, provider_event_id, id);
create index if not exists idx_billing_webhook_audit_subject on billing_webhook_audit (tenant_id, subject_ref, id);

alter table billing_dispute        enable row level security;
alter table billing_webhook_audit  enable row level security;
alter table billing_dispute        force row level security;
alter table billing_webhook_audit  force row level security;

drop policy if exists billing_dispute_by_tenant on billing_dispute;
create policy billing_dispute_by_tenant on billing_dispute
    using (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)
    with check (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid);

drop policy if exists billing_webhook_audit_by_tenant on billing_webhook_audit;
create policy billing_webhook_audit_by_tenant on billing_webhook_audit
    using (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)
    with check (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid);

-- the audit trail is append only for the request role: it can read and insert, never update or delete
grant select, insert, update on billing_dispute to app_request;
grant select, insert on billing_webhook_audit to app_request;
grant usage, select on all sequences in schema public to app_request;
