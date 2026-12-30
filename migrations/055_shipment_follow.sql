-- What Shopify said about a shipment, kept so that a second delivery of one fulfillment is told apart from a second parcel, and a person's correction is not undone
-- by Shopify repeating the old number. `removed_at` hides a shipment a person stopped following; the row stays, with what was already sent.
alter table shipment add column if not exists shop_order_id text;
alter table shipment add column if not exists shop_fulfillment_id text;
alter table shipment add column if not exists shop_tracking_number text;
alter table shipment add column if not exists removed_at timestamptz;
