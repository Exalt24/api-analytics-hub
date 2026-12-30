-- A sender may withdraw a signing request that nobody has answered yet: the wrong file, the wrong signer. Without it the request stayed open until it expired.
--
-- 'withdrawn' is one more way a pending request ends, beside signed, declined and expired; the trigger of 016 already allows a status to move forward from pending and from nowhere else.
-- The audit log gets the matching kind of row. The request and its document stay: a withdrawn request is a record, not a deletion.
--
-- Safe to run twice. Needs 016.

alter table esign_request drop constraint if exists esign_request_status_check;
alter table esign_request add constraint esign_request_status_check check (status in ('pending', 'signed', 'declined', 'expired', 'withdrawn'));

alter table esign_event drop constraint if exists esign_event_kind_check;
alter table esign_event add constraint esign_event_kind_check check (kind in ('created', 'viewed', 'consented', 'signed', 'expired', 'declined', 'verified', 'withdrawn'));
