-- What the disputed order came to, so that a typed refund larger than the order is refused before it reaches the evidence.
alter table shopify_dispute add column if not exists order_total bigint;
