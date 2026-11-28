"""The fixed question set for the NLQ check.

Each question has: the business question as a person would ask it, a hand written SQL query on the RAW tables (not the marts, not Cube) that gives the right
answer, the shape of that answer, and an oracle Cube query (the answer a perfect model would give). The oracle exists so the harness can prove that the questions,
the expected SQL, the Cube model and the comparison agree with each other before any model is blamed (nlq/test_harness.py runs it and demands 100%).

`note` says what the question is meant to expose in the metric definitions. Dollars are worked out from cents here; ratios are ratios of sums.
Shapes: scalar (one number), grouped (rows of key columns then the number), top1 (one row, the key of the winner).
"""
from __future__ import annotations

# one row per order with its gross, refunded cents, channel, day and customer
ORD = """(select o.order_id, o.customer_id, o.channel, o.financial_status, o.placed_at::date as d, g.gross, g.units, coalesce(r.refunded, 0) as refunded
          from raw.orders o
          join (select order_id, sum(quantity * unit_price_cents) as gross, sum(quantity) as units from raw.order_lines group by 1) g using (order_id)
          left join (select order_id, sum(amount_cents) as refunded from raw.refunds group by 1) r using (order_id))"""

# one row per order line with its refund share, split the same way the marts split it: by running share, in whole cents
LINE = """(select o.order_id, o.placed_at::date as d, o.channel, p.category, l.quantity,
                  l.quantity * l.unit_price_cents as gross,
                  div(2 * coalesce(r.refunded, 0) * sum(l.quantity * l.unit_price_cents) over w + sum(l.quantity * l.unit_price_cents) over (partition by o.order_id),
                      2 * sum(l.quantity * l.unit_price_cents) over (partition by o.order_id))
                  - div(2 * coalesce(r.refunded, 0) * (sum(l.quantity * l.unit_price_cents) over w - l.quantity * l.unit_price_cents) + sum(l.quantity * l.unit_price_cents) over (partition by o.order_id),
                        2 * sum(l.quantity * l.unit_price_cents) over (partition by o.order_id)) as refund
           from raw.orders o join raw.order_lines l using (order_id) join raw.products p using (product_id)
           left join (select order_id, sum(amount_cents) as refunded from raw.refunds group by 1) r using (order_id)
           window w as (partition by o.order_id order by l.order_line_id))"""

JUNE = "d between '2026-06-01' and '2026-06-30'"


def q(id, question, sql, shape, oracle, measure, note=""):
    return {"id": id, "question": question, "sql": sql, "shape": shape, "oracle": oracle, "measure": measure, "note": note}


def span(a, b):
    return {"dimension": "orders.order_date", "dateRange": [a, b]}


QUESTIONS = [
    q("orders_total", "How many orders were placed in total?", "select count(*) from raw.orders", "scalar", {"measures": ["orders.orders"]}, "orders.orders",
      "orders counts distinct orders; order_lines counts lines, so a wrong pick is a different number"),
    q("gross_total", "What was total gross revenue?", f"select sum(gross) / 100.0 from {ORD} t", "scalar", {"measures": ["orders.gross_revenue"]}, "orders.gross_revenue"),
    q("refunds_total", "How much was refunded in total?", f"select sum(refunded) / 100.0 from {ORD} t", "scalar", {"measures": ["orders.refunds"]}, "orders.refunds"),
    q("net_total", "What was total net revenue?", f"select sum(gross - refunded) / 100.0 from {ORD} t", "scalar", {"measures": ["orders.net_revenue"]}, "orders.net_revenue"),
    q("net_june", "What was net revenue in June 2026?", f"select sum(gross - refunded) / 100.0 from {ORD} t where {JUNE}", "scalar",
      {"measures": ["orders.net_revenue"], "timeDimensions": [span("2026-06-01", "2026-06-30")]}, "orders.net_revenue",
      "refunds are counted on the day of the order, so June net revenue is not June sales minus refunds paid out in June"),
    q("orders_sep", "How many orders were placed in September 2026?", "select count(*) from raw.orders where placed_at::date between '2026-09-01' and '2026-09-30'", "scalar",
      {"measures": ["orders.orders"], "timeDimensions": [span("2026-09-01", "2026-09-30")]}, "orders.orders"),
    q("aov", "What is the average order value?", f"select sum(gross) / 100.0 / count(*) from {ORD} t", "scalar", {"measures": ["orders.average_order_value"]}, "orders.average_order_value",
      "average order value is gross over orders in this model; 'after refunds' needs the net measure, and the bare question does not say which"),
    q("aov_net", "What is the average order value after refunds?", f"select sum(gross - refunded) / 100.0 / count(*) from {ORD} t", "scalar",
      {"measures": ["orders.average_net_order_value"]}, "orders.average_net_order_value"),
    q("new_customers_jul", "How many new customers placed their first order in July 2026?",
      "select count(*) from (select customer_id, min(placed_at::date) as d from raw.orders group by 1) f where d between '2026-07-01' and '2026-07-31'", "scalar",
      {"measures": ["orders.new_customers"], "timeDimensions": [span("2026-07-01", "2026-07-31")]}, "orders.new_customers",
      "a new customer is defined by the customer's first order, so counting distinct customers in July also counts returning ones"),
    q("customers_aug", "How many distinct customers ordered in August 2026?",
      "select count(distinct customer_id) from raw.orders where placed_at::date between '2026-08-01' and '2026-08-31'", "scalar",
      {"measures": ["orders.customers"], "timeDimensions": [span("2026-08-01", "2026-08-31")]}, "orders.customers"),
    q("net_by_channel", "What was net revenue by sales channel?", f"select channel, sum(gross - refunded) / 100.0 from {ORD} t group by 1", "grouped",
      {"measures": ["orders.net_revenue"], "dimensions": ["orders.channel"]}, "orders.net_revenue"),
    q("top_channel", "Which sales channel had the highest net revenue?", f"select channel from {ORD} t group by 1 order by sum(gross - refunded) desc limit 1", "top1",
      {"measures": ["orders.net_revenue"], "dimensions": ["orders.channel"], "order": [["orders.net_revenue", "desc"]], "limit": 1}, "orders.net_revenue"),
    q("orders_by_month", "How many orders were placed in each month?", "select to_char(d, 'YYYY-MM'), count(*) from " + ORD + " t group by 1", "grouped",
      {"measures": ["orders.orders"], "timeDimensions": [{"dimension": "orders.order_date", "granularity": "month"}]}, "orders.orders"),
    q("net_by_category", "What was net revenue by product category?", f"select category, sum(gross - refund) / 100.0 from {LINE} t group by 1", "grouped",
      {"measures": ["orders.net_revenue"], "dimensions": ["products.category"]}, "orders.net_revenue"),
    q("units_apparel", "How many units of apparel did we sell?", f"select sum(quantity) from {LINE} t where category = 'apparel'", "scalar",
      {"measures": ["orders.units"], "filters": [{"member": "products.category", "operator": "equals", "values": ["apparel"]}]}, "orders.units"),
    q("refund_rate", "What is the overall refund rate?", f"select sum(refunded) * 1.0 / sum(gross) from {ORD} t", "scalar", {"measures": ["orders.refund_rate"]}, "orders.refund_rate",
      "the rate is refunds over gross revenue, a ratio of sums; a model that averages daily rates gets a different number"),
    q("spend_total", "How much did we spend on ads in total?", "select sum(spend_cents) / 100.0 from raw.ads_campaign_daily", "scalar", {"measures": ["ad_spend.spend"]}, "ad_spend.spend"),
    q("spend_oct", "How much did we spend on ads in October 2026?", "select sum(spend_cents) / 100.0 from raw.ads_campaign_daily where report_date between '2026-10-01' and '2026-10-31'", "scalar",
      {"measures": ["ad_spend.spend"], "timeDimensions": [{"dimension": "ad_spend.date_day", "dateRange": ["2026-10-01", "2026-10-31"]}]}, "ad_spend.spend"),
    q("roas_total", "What was our overall return on ad spend?", "select sum(purchase_value_cents) * 1.0 / sum(spend_cents) from raw.ads_campaign_daily", "scalar", {"measures": ["ad_spend.roas"]}, "ad_spend.roas",
      "ROAS here is the ad platform's own claimed purchase value over spend, not the store's net revenue over spend"),
    q("spend_by_campaign", "How much did each campaign spend?", "select campaign_name, sum(spend_cents) / 100.0 from raw.ads_campaign_daily group by 1", "grouped",
      {"measures": ["ad_spend.spend"], "dimensions": ["ad_spend.campaign_name"]}, "ad_spend.spend"),
    q("top_spend_campaign", "Which campaign spent the most on ads?", "select campaign_name from raw.ads_campaign_daily group by 1 order by sum(spend_cents) desc limit 1", "top1",
      {"measures": ["ad_spend.spend"], "dimensions": ["ad_spend.campaign_name"], "order": [["ad_spend.spend", "desc"]], "limit": 1}, "ad_spend.spend",
      "replaces a first draft that asked for the best ROAS: the three campaigns split the account's figures in fixed shares, so their ROAS is identical, 'best' was a tie and any answer was right"),
    q("ctr_total", "What is the overall click through rate on ads?", "select sum(clicks) * 1.0 / sum(impressions) from raw.ads_campaign_daily", "scalar",
      {"measures": ["ad_spend.click_through_rate"]}, "ad_spend.click_through_rate"),
    q("gross_weekends", "What was gross revenue on weekends?", f"select sum(gross) / 100.0 from {ORD} t where extract(isodow from d) >= 6", "scalar",
      {"measures": ["orders.gross_revenue"], "filters": [{"member": "dates.is_weekend", "operator": "equals", "values": ["true"]}]}, "orders.gross_revenue"),
    q("net_paid_social_sep", "What was net revenue from paid social orders in September 2026?",
      f"select sum(gross - refunded) / 100.0 from {ORD} t where channel = 'paid_social' and d between '2026-09-01' and '2026-09-30'", "scalar",
      {"measures": ["orders.net_revenue"], "timeDimensions": [span("2026-09-01", "2026-09-30")], "filters": [{"member": "orders.channel", "operator": "equals", "values": ["paid_social"]}]}, "orders.net_revenue"),
    q("fully_refunded", "How many orders were fully refunded?", "select count(*) from raw.orders where financial_status = 'refunded'", "scalar",
      {"measures": ["orders.orders"], "filters": [{"member": "orders.financial_status", "operator": "equals", "values": ["refunded"]}]}, "orders.orders",
      "'fully refunded' maps to financial_status = refunded; a model that filters on any refund counts partly refunded orders too"),
    q("returning_orders", "How many orders came from returning customers?",
      "select count(*) from (select order_id, row_number() over (partition by customer_id order by placed_at, order_id) as n from raw.orders) t where n > 1", "scalar",
      {"measures": ["orders.orders"], "filters": [{"member": "orders.is_first_order", "operator": "equals", "values": ["false"]}]}, "orders.orders",
      "a returning customer's order is any order after their first; the model has to find is_first_order and negate it"),
    q("net_on_day", "What was net revenue on 15 August 2026?", f"select sum(gross - refunded) / 100.0 from {ORD} t where d = '2026-08-15'", "scalar",
      {"measures": ["orders.net_revenue"], "timeDimensions": [span("2026-08-15", "2026-08-15")]}, "orders.net_revenue"),
    q("revenue_q3", "What was revenue in the third quarter of 2026?", f"select sum(gross - refunded) / 100.0 from {ORD} t where d between '2026-07-01' and '2026-09-30'", "scalar",
      {"measures": ["orders.net_revenue"], "timeDimensions": [span("2026-07-01", "2026-09-30")]}, "orders.net_revenue",
      "'revenue' alone is not defined: gross_revenue and net_revenue both exist and the glossary says unqualified revenue means net, which the model cannot know"),
    q("products_count", "How many products do we sell?", "select count(*) from raw.products", "scalar", {"measures": ["products.product_count"]}, "products.product_count"),
    q("spend_by_month", "How much was spent on ads in each month?", "select to_char(report_date, 'YYYY-MM'), sum(spend_cents) / 100.0 from raw.ads_campaign_daily group by 1", "grouped",
      {"measures": ["ad_spend.spend"], "timeDimensions": [{"dimension": "ad_spend.date_day", "granularity": "month"}]}, "ad_spend.spend"),
    q("units_total", "How many units were sold in total?", "select sum(quantity) from raw.order_lines", "scalar", {"measures": ["orders.units"]}, "orders.units"),
    q("net_home_oct", "What was net revenue for home products in October 2026?", f"select sum(gross - refund) / 100.0 from {LINE} t where category = 'home' and d between '2026-10-01' and '2026-10-31'", "scalar",
      {"measures": ["orders.net_revenue"], "timeDimensions": [span("2026-10-01", "2026-10-31")], "filters": [{"member": "products.category", "operator": "equals", "values": ["home"]}]}, "orders.net_revenue"),
]
