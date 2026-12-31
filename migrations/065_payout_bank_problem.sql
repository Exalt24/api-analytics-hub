-- What the rep's bank last said, kept beside their Stripe account so that whoever pays can see it. Stripe's payout.failed sets it and a later payout.paid clears it;
-- bank_as_of is the time of the event that was applied, because events arrive in no promised order. The update policy is 064's.
alter table commission_payout_account add column if not exists bank_problem text;
alter table commission_payout_account add column if not exists bank_as_of timestamptz;

grant update (bank_problem, bank_as_of) on commission_payout_account to app_request;
