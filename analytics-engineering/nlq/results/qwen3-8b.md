# NLQ check

Model: qwen3:8b. 32 questions, 96 trials. The model answers with a Cube query; the number is compared with SQL written by hand on the raw tables.

**Accuracy: 83 of 96 trials = 86.5%.**

- 95% Wilson interval, trials treated as independent: 78.2% to 91.9%
- 95% interval resampling whole questions (10,000 draws, seed 7): 75.0% to 95.8%. This is the one to trust, since the trials of one question are not independent.
- Trials by outcome: correct 83, cube_error 2, wrong_shape 10, wrong_value 1

## Per question

| Question id | Correct | Trials | Question |
|---|---|---|---|
| orders_total | 3 | 3 | How many orders were placed in total? |
| gross_total | 1 | 3 | What was total gross revenue? |
| refunds_total | 3 | 3 | How much was refunded in total? |
| net_total | 3 | 3 | What was total net revenue? |
| net_june | 3 | 3 | What was net revenue in June 2026? |
| orders_sep | 3 | 3 | How many orders were placed in September 2026? |
| aov | 3 | 3 | What is the average order value? |
| aov_net | 3 | 3 | What is the average order value after refunds? |
| new_customers_jul | 3 | 3 | How many new customers placed their first order in July 2026? |
| customers_aug | 3 | 3 | How many distinct customers ordered in August 2026? |
| net_by_channel | 3 | 3 | What was net revenue by sales channel? |
| top_channel | 3 | 3 | Which sales channel had the highest net revenue? |
| orders_by_month | 3 | 3 | How many orders were placed in each month? |
| net_by_category | 3 | 3 | What was net revenue by product category? |
| units_apparel | 3 | 3 | How many units of apparel did we sell? |
| refund_rate | 3 | 3 | What is the overall refund rate? |
| spend_total | 3 | 3 | How much did we spend on ads in total? |
| spend_oct | 3 | 3 | How much did we spend on ads in October 2026? |
| roas_total | 3 | 3 | What was our overall return on ad spend? |
| spend_by_campaign | 3 | 3 | How much did each campaign spend? |
| top_spend_campaign | 2 | 3 | Which campaign spent the most on ads? |
| ctr_total | 3 | 3 | What is the overall click through rate on ads? |
| gross_weekends | 0 | 3 | What was gross revenue on weekends? |
| net_paid_social_sep | 3 | 3 | What was net revenue from paid social orders in September 2026? |
| fully_refunded | 3 | 3 | How many orders were fully refunded? |
| returning_orders | 0 | 3 | How many orders came from returning customers? |
| net_on_day | 3 | 3 | What was net revenue on 15 August 2026? |
| revenue_q3 | 3 | 3 | What was revenue in the third quarter of 2026? |
| products_count | 3 | 3 | How many products do we sell? |
| spend_by_month | 2 | 3 | How much was spent on ads in each month? |
| units_total | 3 | 3 | How many units were sold in total? |
| net_home_oct | 0 | 3 | What was net revenue for home products in October 2026? |

## Failed trials (13), all kept

### gross_total (trial 1): cube_error

Question: What was total gross revenue?

Query the model wrote: `{"measures": ["orders.gross_revenue"], "timeDimensions": [{"dateRange": ["2026-05-01", "2026-10-31"], "dimension": "ad_spend.date_day"}]}`

Got: `"Can't find join path to join 'ad_spend', 'orders'"`; expected: `null`

What differs: time [{'dimension': 'ad_spend.date_day', 'dateRange': ['2026-05-01', '2026-10-31']}] instead of []

### gross_total (trial 2): cube_error

Question: What was total gross revenue?

Query the model wrote: `{"measures": ["orders.gross_revenue"], "timeDimensions": [{"dateRange": ["2026-05-01", "2026-10-31"], "dimension": "ad_spend.date_day"}]}`

Got: `"Can't find join path to join 'ad_spend', 'orders'"`; expected: `null`

What differs: time [{'dimension': 'ad_spend.date_day', 'dateRange': ['2026-05-01', '2026-10-31']}] instead of []

### top_spend_campaign (trial 2): wrong_value

Question: Which campaign spent the most on ads?

Query the model wrote: `{"limit": 1, "measures": ["ad_spend.spend"], "order": [["ad_spend.spend", "desc"]], "timeDimensions": [{"dateRange": ["2026-05-01", "2026-10-31"], "dimension": "ad_spend.date_day"}]}`

Got: `null`; expected: `"Prospecting"`

What differs: dimensions [] instead of ['ad_spend.campaign_name']; time [{'dimension': 'ad_spend.date_day', 'dateRange': ['2026-05-01', '2026-10-31']}] instead of []

Note written with the question before the run (what the question was meant to probe, not a finding): replaces a first draft that asked for the best ROAS: the three campaigns split the account's figures in fixed shares, so their ROAS is identical, 'best' was a tie and any answer was right

### gross_weekends (trial 1): wrong_shape

Question: What was gross revenue on weekends?

Query the model wrote: `{"dimensions": ["dates.is_weekend"], "measures": ["orders.gross_revenue"], "order": [["dates.is_weekend", "desc"]], "timeDimensions": [{"dateRange": ["2026-05-01", "2026-10-31"], "dimension": "dates.date_day"}]}`

Got: `"2 rows"`; expected: `84317.0`

What differs: dimensions ['dates.is_weekend'] instead of []; time [{'dimension': 'dates.date_day', 'dateRange': ['2026-05-01', '2026-10-31']}] instead of []; filters [] instead of [{'member': 'dates.is_weekend', 'operator': 'equals', 'values': ['true']}]

### gross_weekends (trial 2): wrong_shape

Question: What was gross revenue on weekends?

Query the model wrote: `{"dimensions": ["dates.is_weekend"], "measures": ["orders.gross_revenue"], "order": [["dates.is_weekend", "asc"]], "timeDimensions": [{"dateRange": ["2026-05-01", "2026-10-31"], "dimension": "dates.date_day"}]}`

Got: `"2 rows"`; expected: `84317.0`

What differs: dimensions ['dates.is_weekend'] instead of []; time [{'dimension': 'dates.date_day', 'dateRange': ['2026-05-01', '2026-10-31']}] instead of []; filters [] instead of [{'member': 'dates.is_weekend', 'operator': 'equals', 'values': ['true']}]

### gross_weekends (trial 3): wrong_shape

Question: What was gross revenue on weekends?

Query the model wrote: `{"dimensions": ["dates.is_weekend"], "measures": ["orders.gross_revenue"], "order": [["dates.is_weekend", "asc"]], "timeDimensions": [{"dateRange": ["2026-05-01", "2026-10-31"], "dimension": "dates.date_day"}]}`

Got: `"2 rows"`; expected: `84317.0`

What differs: dimensions ['dates.is_weekend'] instead of []; time [{'dimension': 'dates.date_day', 'dateRange': ['2026-05-01', '2026-10-31']}] instead of []; filters [] instead of [{'member': 'dates.is_weekend', 'operator': 'equals', 'values': ['true']}]

### returning_orders (trial 1): wrong_shape

Question: How many orders came from returning customers?

Query the model wrote: `{"dimensions": ["orders.channel", "orders.customer_id", "orders.is_first_order"], "filters": [{"member": "orders.is_first_order", "operator": "notEquals", "values": ["true"]}], "measures": ["orders.orders"], "order": [["orders.customer_id", "asc"]], "timeDimensions": [{"dateRange": ["2026-05-01", "2026-10-31"], "dimension": "orders.order_date"}]}`

Got: `"1894 rows"`; expected: `4297.0`

What differs: dimensions ['orders.channel', 'orders.customer_id', 'orders.is_first_order'] instead of []; time [{'dimension': 'orders.order_date', 'dateRange': ['2026-05-01', '2026-10-31']}] instead of []; filters [{'member': 'orders.is_first_order', 'operator': 'notEquals', 'values': ['true']}] instead of [{'member': 'orders.is_first_order', 'operator': 'equals', 'values': ['false']}]

Note written with the question before the run (what the question was meant to probe, not a finding): a returning customer's order is any order after their first; the model has to find is_first_order and negate it

### returning_orders (trial 2): wrong_shape

Question: How many orders came from returning customers?

Query the model wrote: `{"dimensions": ["orders.customer_id", "orders.is_first_order"], "filters": [{"member": "orders.is_first_order", "operator": "notEquals", "values": ["true"]}], "measures": ["orders.orders"], "order": [["orders.customer_id", "asc"]], "timeDimensions": [{"dateRange": ["2026-05-01", "2026-10-31"], "dimension": "orders.order_date"}]}`

Got: `"681 rows"`; expected: `4297.0`

What differs: dimensions ['orders.customer_id', 'orders.is_first_order'] instead of []; time [{'dimension': 'orders.order_date', 'dateRange': ['2026-05-01', '2026-10-31']}] instead of []; filters [{'member': 'orders.is_first_order', 'operator': 'notEquals', 'values': ['true']}] instead of [{'member': 'orders.is_first_order', 'operator': 'equals', 'values': ['false']}]

Note written with the question before the run (what the question was meant to probe, not a finding): a returning customer's order is any order after their first; the model has to find is_first_order and negate it

### returning_orders (trial 3): wrong_shape

Question: How many orders came from returning customers?

Query the model wrote: `{"dimensions": ["orders.channel", "orders.customer_id", "orders.order_date", "orders.is_first_order"], "filters": [{"member": "orders.is_first_order", "operator": "notEquals", "values": ["true"]}], "measures": ["orders.orders"], "order": [["orders.order_date", "asc"]], "timeDimensions": [{"dateRange": ["2026-05-01", "2026-10-31"], "dimension": "orders.order_date"}]}`

Got: `"3765 rows"`; expected: `4297.0`

What differs: dimensions ['orders.channel', 'orders.customer_id', 'orders.order_date', 'orders.is_first_order'] instead of []; time [{'dimension': 'orders.order_date', 'dateRange': ['2026-05-01', '2026-10-31']}] instead of []; filters [{'member': 'orders.is_first_order', 'operator': 'notEquals', 'values': ['true']}] instead of [{'member': 'orders.is_first_order', 'operator': 'equals', 'values': ['false']}]

Note written with the question before the run (what the question was meant to probe, not a finding): a returning customer's order is any order after their first; the model has to find is_first_order and negate it

### spend_by_month (trial 2): wrong_shape

Question: How much was spent on ads in each month?

Query the model wrote: `{"limit": 12, "measures": ["ad_spend.spend"], "order": [["ad_spend.date_day", "asc"]], "timeDimensions": [{"dateRange": ["2026-05-01", "2026-10-31"], "dimension": "ad_spend.date_day"}]}`

Got: `"rows have no group label or no number"`; expected: `{"2026-07": 2475.6, "2026-06": 2300.5, "2026-08": 2551.7, "2026-09": 2584.5, "2026-10": 2744.8, "2026-05": 2254.5}`

What differs: time [{'dimension': 'ad_spend.date_day', 'dateRange': ['2026-05-01', '2026-10-31']}] instead of [{'dimension': 'ad_spend.date_day', 'granularity': 'month'}]

### net_home_oct (trial 1): wrong_shape

Question: What was net revenue for home products in October 2026?

Query the model wrote: `{"dimensions": ["products.category", "orders.order_date"], "filters": [{"member": "products.category", "operator": "equals", "values": ["home"]}], "measures": ["orders.net_revenue"], "timeDimensions": [{"dateRange": ["2026-10-01", "2026-10-31"], "dimension": "orders.order_date"}]}`

Got: `"31 rows"`; expected: `17115.5`

What differs: dimensions ['products.category', 'orders.order_date'] instead of []

### net_home_oct (trial 2): wrong_shape

Question: What was net revenue for home products in October 2026?

Query the model wrote: `{"dimensions": ["products.category", "orders.order_date"], "filters": [{"member": "products.category", "operator": "equals", "values": ["home"]}], "measures": ["orders.net_revenue"], "timeDimensions": [{"dateRange": ["2026-10-01", "2026-10-31"], "dimension": "orders.order_date"}]}`

Got: `"31 rows"`; expected: `17115.5`

What differs: dimensions ['products.category', 'orders.order_date'] instead of []

### net_home_oct (trial 3): wrong_shape

Question: What was net revenue for home products in October 2026?

Query the model wrote: `{"dimensions": ["products.category", "orders.order_date"], "filters": [{"member": "products.category", "operator": "equals", "values": ["home"]}], "measures": ["orders.net_revenue"], "timeDimensions": [{"dateRange": ["2026-10-01", "2026-10-31"], "dimension": "orders.order_date"}]}`

Got: `"31 rows"`; expected: `17115.5`

What differs: dimensions ['products.category', 'orders.order_date'] instead of []

