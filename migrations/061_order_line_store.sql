-- The store an order line was ordered from, kept when that store is removed with its figures, so that connecting it again gives the line its product back and no
-- other store's product of the same SKU takes it.
--
-- Safe to run twice. Needs 021.

alter table inventory_purchase_order_line add column if not exists store_account text;
