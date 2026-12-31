-- When 17TRACK was last asked about a parcel with no news, and the newest fulfillment message held, so that an older one sent again changes nothing.
--
-- Safe to run twice.

alter table shipment add column if not exists asked_at timestamptz;
alter table shipment add column if not exists shop_updated_at timestamptz;
