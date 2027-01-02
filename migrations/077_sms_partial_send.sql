-- A long text that a carrier has accepted in part: which link, its reference and the parts taken. Kept with the text so that a sender started
-- again finishes it there and does not send the person the first part a second time.
alter table sms_message add column if not exists partial jsonb;
