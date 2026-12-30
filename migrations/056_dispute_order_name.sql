-- The order number the shop and its staff use ("#1001"). Shopify's own order id is a long number that appears nowhere a person looks.
alter table shopify_dispute add column if not exists order_name text;
