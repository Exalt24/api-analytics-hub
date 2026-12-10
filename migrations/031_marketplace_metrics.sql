-- The two metric keys the Shopee, Lazada and TikTok Shop connectors add to the ones the hub already has.
--
-- The three marketplace connectors write daily figures for the UTC day an order was created:
--   orders            existing key: orders counted that day, cancelled ones left out
--   cancelled_orders  orders cancelled that day, counted apart so they are neither lost nor mixed into orders
--   units_sold        units on the counted orders
--   gross_sales       existing key (money): what buyers paid for the counted orders, in the order's currency
--   refunds           existing key (money): returned items at their paid price (Shopee and Lazada only)
--   net_sales         existing key (money): gross_sales less refunds (Shopee and Lazada only)
--
-- Only cancelled_orders and units_sold are new, and neither is money, so the currency_iff_money check from 029 stays as it is.
--
-- Safe to run twice.

insert into metric (key, label, unit, kind) values
    ('cancelled_orders', 'Cancelled orders', 'count', 'delta'),
    ('units_sold',       'Units sold',       'count', 'delta')
on conflict (key) do nothing;
