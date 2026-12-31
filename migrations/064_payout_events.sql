-- What Stripe Connect's events say about rep payouts (app/billing/payout_events.py): money taken back from a transfer, whether a rep finished Stripe's onboarding, a bank that refused.
--   commission_payout.reversed_minor        how much of a transfer came back (transfer.reversed). That much is owed again.
--   commission_payout_account.ready         what Stripe last said (account.updated): true when charges and payouts are both enabled. Null: nothing heard yet.
--   commission_payout_account.ready_as_of   that event's own time, so an older event arriving late changes nothing.
-- The webhook finds whose event it is as billing_router, which reads only the ids it routes by. Safe to run twice. Needs 012, 028 and 054.

alter table commission_payout add column if not exists reversed_minor bigint not null default 0;
alter table commission_payout drop constraint if exists commission_payout_reversed_within;
alter table commission_payout add constraint commission_payout_reversed_within check (reversed_minor >= 0 and reversed_minor <= amount_minor);

alter table commission_payout_account add column if not exists ready boolean;
alter table commission_payout_account add column if not exists ready_as_of timestamptz;

drop policy if exists commission_payout_account_ready on commission_payout_account;
create policy commission_payout_account_ready on commission_payout_account for update
    using (tenant_id = portal_tenant() and portal_allows('commissions', 'create', null, rep_user_id))
    with check (tenant_id = portal_tenant() and portal_allows('commissions', 'create', null, rep_user_id));

drop policy if exists commission_payout_router_read on commission_payout;
create policy commission_payout_router_read on commission_payout for select to billing_router using (true);
drop policy if exists commission_payout_account_router_read on commission_payout_account;
create policy commission_payout_account_router_read on commission_payout_account for select to billing_router using (true);

grant select (id, tenant_id, rep_user_id, transfer_id) on commission_payout to billing_router;
grant select (tenant_id, rep_user_id, provider_account) on commission_payout_account to billing_router;
grant update (reversed_minor) on commission_payout to app_request;
grant update (ready, ready_as_of) on commission_payout_account to app_request;

alter table billing_notification drop constraint if exists billing_notification_kind_check;
alter table billing_notification add constraint billing_notification_kind_check
    check (kind in ('payment_failed', 'subscription_past_due', 'subscription_canceled', 'refund_held', 'dispute_opened', 'dispute_lost', 'dead_letter', 'rep_payout_problem'));
