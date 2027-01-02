-- A text given up before any carrier took it owes its charge back. The flag stays until the refund is made, so one failed or cut off refund is tried again.
-- Safe to run twice.
alter table sms_message add column if not exists refund_due boolean not null default false;
create index if not exists idx_sms_message_refund_due on sms_message (created_at) where refund_due;
