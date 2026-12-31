-- The sale report as it was built for Meta (email and phone already hashed), held until Meta takes it so that the clock can send it again.
-- It is cleared once sent, and after the seven days Meta accepts an event for.
--
-- Safe to run twice.

alter table shopify_delivery add column if not exists conversion_event jsonb;
alter table shopify_delivery add column if not exists conversion_tried_at timestamptz;
