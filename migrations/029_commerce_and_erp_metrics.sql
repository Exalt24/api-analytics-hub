-- The metric keys the Amazon Selling Partner API and Odoo connectors write.
--
-- Amazon Selling Partner API (Orders API v0, per UTC purchase day):
--   amazon_orders         orders placed that day, cancelled ones left out
--   amazon_order_revenue  the OrderTotal of those orders, in the order's currency (money)
--
-- Odoo (External JSON-2 API, confirmed sales orders per UTC order day):
--   odoo_orders           confirmed sales orders (state sale or done) dated that day
--   odoo_order_amount     the amount_total of those orders, in the order's currency (money)
--
-- Two of the four are money, and 001, 013, 017 and 018 hard-coded the money metrics inside the currency_iff_money check, so the check is replaced here with the
-- same list plus the two new keys. It still says a currency is required for money and forbidden for everything else.
--
-- Safe to run twice.

alter table metric_snapshot drop constraint if exists currency_iff_money;
alter table metric_snapshot add constraint currency_iff_money check (
    (currency is not null) = (
        metric_key in ('gross_sales', 'refunds', 'net_sales', 'avg_order_value', 'ad_spend', 'ad_purchase_value',
                       'ad_conversion_value', 'payments_total', 'payments_refunded', 'invoiced_amount', 'invoice_open_balance',
                       'work_order_revenue', 'sf_won_amount', 'harvest_billable_amount', 'amazon_order_revenue', 'odoo_order_amount')
    )
);

insert into metric (key, label, unit, kind) values
    ('amazon_orders',        'Amazon orders',        'count',          'delta'),
    ('amazon_order_revenue', 'Amazon order revenue', 'minor_currency', 'delta'),
    ('odoo_orders',          'Odoo sales orders',    'count',          'delta'),
    ('odoo_order_amount',    'Odoo sales amount',    'minor_currency', 'delta')
on conflict (key) do nothing;
