-- A STOP holds for the whole campaign it was sent to, so the other numbers of the campaign stop too and removing the number does not lift it.
-- `campaigns` names them on the stop itself, since a number can later be taken off.
--
-- Safe to run twice.

alter table sms_opt_out add column if not exists campaigns text[] not null default '{}';

-- stops already held are given the campaign of their number; row security is lifted for the owner while they are filled in
alter table sms_opt_out no force row level security;
alter table sms_number no force row level security;
update sms_opt_out o set campaigns = array[n.campaign_id] from sms_number n where n.tenant_id = o.tenant_id and n.e164 = o.from_number and o.campaigns = '{}';
alter table sms_opt_out force row level security;
alter table sms_number force row level security;
