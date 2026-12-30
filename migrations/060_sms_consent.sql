-- Who stopped, and how: a STOP the person sent (their number against ours), or one staff recorded because the person asked by phone or mail.
-- A staff record covers every sending number of the account (from_number '*') and staff may take it back; a reply is lifted only by the person's START.
--
-- Safe to run twice.

alter table sms_opt_out add column if not exists source text not null default 'reply' check (source in ('reply', 'staff'));
