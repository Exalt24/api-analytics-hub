# NLQ check

Model: qwen3:14b. 32 questions, 96 trials. The model answers with a Cube query; the number is compared with SQL written by hand on the raw tables.

**Accuracy: 76 of 96 trials = 79.2%.**

- 95% Wilson interval, trials treated as independent: 70.0% to 86.1%
- 95% interval resampling whole questions (10,000 draws, seed 7): 64.6% to 91.7%. This is the one to trust, since the trials of one question are not independent.
- Trials by outcome: correct 76, cube_error 3, wrong_shape 14, wrong_value 3

## Per question

| Question id | Correct | Trials | Question |
|---|---|---|---|
| orders_total | 3 | 3 | How many orders were placed in total? |
| gross_total | 3 | 3 | What was total gross revenue? |
| refunds_total | 3 | 3 | How much was refunded in total? |
| net_total | 3 | 3 | What was total net revenue? |
| net_june | 3 | 3 | What was net revenue in June 2026? |
| orders_sep | 3 | 3 | How many orders were placed in September 2026? |
| aov | 3 | 3 | What is the average order value? |
| aov_net | 3 | 3 | What is the average order value after refunds? |
| new_customers_jul | 1 | 3 | How many new customers placed their first order in July 2026? |
| customers_aug | 3 | 3 | How many distinct customers ordered in August 2026? |
| net_by_channel | 3 | 3 | What was net revenue by sales channel? |
| top_channel | 3 | 3 | Which sales channel had the highest net revenue? |
| orders_by_month | 0 | 3 | How many orders were placed in each month? |
| net_by_category | 3 | 3 | What was net revenue by product category? |
| units_apparel | 3 | 3 | How many units of apparel did we sell? |
| refund_rate | 3 | 3 | What is the overall refund rate? |
| spend_total | 3 | 3 | How much did we spend on ads in total? |
| spend_oct | 3 | 3 | How much did we spend on ads in October 2026? |
| roas_total | 3 | 3 | What was our overall return on ad spend? |
| spend_by_campaign | 0 | 3 | How much did each campaign spend? |
| top_roas_campaign | 0 | 3 | Which campaign had the best return on ad spend? |
| ctr_total | 3 | 3 | What is the overall click through rate on ads? |
| gross_weekends | 0 | 3 | What was gross revenue on weekends? |
| net_paid_social_sep | 3 | 3 | What was net revenue from paid social orders in September 2026? |
| fully_refunded | 3 | 3 | How many orders were fully refunded? |
| returning_orders | 0 | 3 | How many orders came from returning customers? |
| net_on_day | 3 | 3 | What was net revenue on 15 August 2026? |
| revenue_q3 | 3 | 3 | What was revenue in the third quarter of 2026? |
| products_count | 3 | 3 | How many products do we sell? |
| spend_by_month | 3 | 3 | How much was spent on ads in each month? |
| units_total | 3 | 3 | How many units were sold in total? |
| net_home_oct | 0 | 3 | What was net revenue for home products in October 2026? |

## Failed trials (20), all kept

### new_customers_jul (trial 1): wrong_shape

Question: How many new customers placed their first order in July 2026?

Query the model wrote: `{"dimensions": ["orders.order_date"], "measures": ["orders.new_customers"], "timeDimensions": [{"dateRange": ["2026-07-01", "2026-07-31"], "dimension": "orders.order_date"}]}`

Got: `"31 rows"`; expected: `425.0`

What differs: dimensions ['orders.order_date'] instead of []

Note written with the question before the run (what the question was meant to probe, not a finding): a new customer is defined by the customer's first order, so counting distinct customers in July also counts returning ones

### new_customers_jul (trial 2): wrong_shape

Question: How many new customers placed their first order in July 2026?

Query the model wrote: `{"dimensions": ["orders.order_date"], "measures": ["orders.new_customers"], "timeDimensions": [{"dateRange": ["2026-07-01", "2026-07-31"], "dimension": "orders.order_date"}]}`

Got: `"31 rows"`; expected: `425.0`

What differs: dimensions ['orders.order_date'] instead of []

Note written with the question before the run (what the question was meant to probe, not a finding): a new customer is defined by the customer's first order, so counting distinct customers in July also counts returning ones

### orders_by_month (trial 1): wrong_shape

Question: How many orders were placed in each month?

Query the model wrote: `{"dimensions": ["dates.month_name"], "measures": ["orders.orders"], "timeDimensions": [{"dateRange": ["2026-05-01", "2026-10-31"], "dimension": "orders.order_date"}]}`

Got: `{"groups": ["August", "July", "June", "May", "October", "September"]}`; expected: `{"groups": ["2026-05", "2026-06", "2026-07", "2026-08", "2026-09", "2026-10"]}`

What differs: dimensions ['dates.month_name'] instead of []; time [{'dimension': 'orders.order_date', 'dateRange': ['2026-05-01', '2026-10-31']}] instead of [{'dimension': 'orders.order_date', 'granularity': 'month'}]

### orders_by_month (trial 2): wrong_shape

Question: How many orders were placed in each month?

Query the model wrote: `{"dimensions": ["dates.month_name"], "measures": ["orders.orders"], "timeDimensions": [{"dateRange": ["2026-05-01", "2026-10-31"], "dimension": "orders.order_date"}]}`

Got: `{"groups": ["August", "July", "June", "May", "October", "September"]}`; expected: `{"groups": ["2026-05", "2026-06", "2026-07", "2026-08", "2026-09", "2026-10"]}`

What differs: dimensions ['dates.month_name'] instead of []; time [{'dimension': 'orders.order_date', 'dateRange': ['2026-05-01', '2026-10-31']}] instead of [{'dimension': 'orders.order_date', 'granularity': 'month'}]

### orders_by_month (trial 3): wrong_shape

Question: How many orders were placed in each month?

Query the model wrote: `{"dimensions": ["dates.month_name"], "measures": ["orders.orders"], "timeDimensions": [{"dateRange": ["2026-05-01", "2026-10-31"], "dimension": "orders.order_date"}]}`

Got: `{"groups": ["August", "July", "June", "May", "October", "September"]}`; expected: `{"groups": ["2026-05", "2026-06", "2026-07", "2026-08", "2026-09", "2026-10"]}`

What differs: dimensions ['dates.month_name'] instead of []; time [{'dimension': 'orders.order_date', 'dateRange': ['2026-05-01', '2026-10-31']}] instead of [{'dimension': 'orders.order_date', 'granularity': 'month'}]

### spend_by_campaign (trial 1): wrong_shape

Question: How much did each campaign spend?

Query the model wrote: `{"dimensions": ["ad_spend.campaign_id", "ad_spend.campaign_name"], "measures": ["ad_spend.spend"]}`

Got: `"rows are not one key and one number"`; expected: `{"Brand search": 2982.32, "Prospecting": 7455.8, "Retargeting": 4473.48}`

What differs: dimensions ['ad_spend.campaign_id', 'ad_spend.campaign_name'] instead of ['ad_spend.campaign_name']

### spend_by_campaign (trial 2): wrong_shape

Question: How much did each campaign spend?

Query the model wrote: `{"dimensions": ["ad_spend.campaign_id", "ad_spend.campaign_name"], "measures": ["ad_spend.spend"]}`

Got: `"rows are not one key and one number"`; expected: `{"Brand search": 2982.32, "Prospecting": 7455.8, "Retargeting": 4473.48}`

What differs: dimensions ['ad_spend.campaign_id', 'ad_spend.campaign_name'] instead of ['ad_spend.campaign_name']

### spend_by_campaign (trial 3): wrong_shape

Question: How much did each campaign spend?

Query the model wrote: `{"dimensions": ["ad_spend.campaign_id", "ad_spend.campaign_name"], "measures": ["ad_spend.spend"]}`

Got: `"rows are not one key and one number"`; expected: `{"Brand search": 2982.32, "Prospecting": 7455.8, "Retargeting": 4473.48}`

What differs: dimensions ['ad_spend.campaign_id', 'ad_spend.campaign_name'] instead of ['ad_spend.campaign_name']

### top_roas_campaign (trial 1): wrong_value

Question: Which campaign had the best return on ad spend?

Query the model wrote: `{"dimensions": ["ad_spend.campaign_id", "ad_spend.campaign_name"], "limit": 1, "measures": ["ad_spend.roas"], "order": [["ad_spend.roas", "desc"]], "timeDimensions": [{"dateRange": ["2026-05-01", "2026-10-31"], "dimension": "ad_spend.date_day"}]}`

Got: `"cmp_prospecting"`; expected: `"Prospecting"`

What differs: dimensions ['ad_spend.campaign_id', 'ad_spend.campaign_name'] instead of ['ad_spend.campaign_name']; time [{'dimension': 'ad_spend.date_day', 'dateRange': ['2026-05-01', '2026-10-31']}] instead of []

### top_roas_campaign (trial 2): wrong_value

Question: Which campaign had the best return on ad spend?

Query the model wrote: `{"dimensions": ["ad_spend.campaign_id", "ad_spend.campaign_name"], "limit": 1, "measures": ["ad_spend.roas"], "order": [["ad_spend.roas", "desc"]], "timeDimensions": [{"dateRange": ["2026-05-01", "2026-10-31"], "dimension": "ad_spend.date_day"}]}`

Got: `"cmp_prospecting"`; expected: `"Prospecting"`

What differs: dimensions ['ad_spend.campaign_id', 'ad_spend.campaign_name'] instead of ['ad_spend.campaign_name']; time [{'dimension': 'ad_spend.date_day', 'dateRange': ['2026-05-01', '2026-10-31']}] instead of []

### top_roas_campaign (trial 3): wrong_value

Question: Which campaign had the best return on ad spend?

Query the model wrote: `{"dimensions": ["ad_spend.campaign_id", "ad_spend.campaign_name"], "limit": 1, "measures": ["ad_spend.roas"], "order": [["ad_spend.roas", "desc"]], "timeDimensions": [{"dateRange": ["2026-05-01", "2026-10-31"], "dimension": "ad_spend.date_day"}]}`

Got: `"cmp_prospecting"`; expected: `"Prospecting"`

What differs: dimensions ['ad_spend.campaign_id', 'ad_spend.campaign_name'] instead of ['ad_spend.campaign_name']; time [{'dimension': 'ad_spend.date_day', 'dateRange': ['2026-05-01', '2026-10-31']}] instead of []

### gross_weekends (trial 1): wrong_shape

Question: What was gross revenue on weekends?

Query the model wrote: `{"dimensions": ["dates.is_weekend"], "measures": ["orders.gross_revenue"], "timeDimensions": [{"dateRange": ["2026-05-01", "2026-10-31"], "dimension": "orders.order_date"}]}`

Got: `"2 rows"`; expected: `84317.0`

What differs: dimensions ['dates.is_weekend'] instead of []; time [{'dimension': 'orders.order_date', 'dateRange': ['2026-05-01', '2026-10-31']}] instead of []; filters [] instead of [{'member': 'dates.is_weekend', 'operator': 'equals', 'values': ['true']}]

### gross_weekends (trial 2): wrong_shape

Question: What was gross revenue on weekends?

Query the model wrote: `{"dimensions": ["dates.is_weekend"], "measures": ["orders.gross_revenue"], "timeDimensions": [{"dateRange": ["2026-05-01", "2026-10-31"], "dimension": "orders.order_date"}]}`

Got: `"2 rows"`; expected: `84317.0`

What differs: dimensions ['dates.is_weekend'] instead of []; time [{'dimension': 'orders.order_date', 'dateRange': ['2026-05-01', '2026-10-31']}] instead of []; filters [] instead of [{'member': 'dates.is_weekend', 'operator': 'equals', 'values': ['true']}]

### gross_weekends (trial 3): wrong_shape

Question: What was gross revenue on weekends?

Query the model wrote: `{"dimensions": ["dates.is_weekend"], "measures": ["orders.gross_revenue"], "timeDimensions": [{"dateRange": ["2026-05-01", "2026-10-31"], "dimension": "orders.order_date"}]}`

Got: `"2 rows"`; expected: `84317.0`

What differs: dimensions ['dates.is_weekend'] instead of []; time [{'dimension': 'orders.order_date', 'dateRange': ['2026-05-01', '2026-10-31']}] instead of []; filters [] instead of [{'member': 'dates.is_weekend', 'operator': 'equals', 'values': ['true']}]

### returning_orders (trial 1): wrong_shape

Question: How many orders came from returning customers?

Query the model wrote: `{"dimensions": ["orders.customer_id", "orders.is_first_order"], "filters": [{"member": "orders.is_first_order", "operator": "equals", "values": ["false"]}], "measures": ["orders.orders"]}`

Got: `"681 rows"`; expected: `4297.0`

What differs: dimensions ['orders.customer_id', 'orders.is_first_order'] instead of []

Note written with the question before the run (what the question was meant to probe, not a finding): a returning customer's order is any order after their first; the model has to find is_first_order and negate it

### returning_orders (trial 2): wrong_shape

Question: How many orders came from returning customers?

Query the model wrote: `{"dimensions": ["orders.customer_id", "orders.is_first_order"], "filters": [{"member": "orders.is_first_order", "operator": "equals", "values": ["false"]}], "measures": ["orders.orders"]}`

Got: `"681 rows"`; expected: `4297.0`

What differs: dimensions ['orders.customer_id', 'orders.is_first_order'] instead of []

Note written with the question before the run (what the question was meant to probe, not a finding): a returning customer's order is any order after their first; the model has to find is_first_order and negate it

### returning_orders (trial 3): wrong_shape

Question: How many orders came from returning customers?

Query the model wrote: `{"dimensions": ["orders.customer_id"], "filters": [{"member": "orders.is_first_order", "operator": "equals", "values": ["false"]}], "measures": ["orders.orders"]}`

Got: `"681 rows"`; expected: `4297.0`

What differs: dimensions ['orders.customer_id'] instead of []

Note written with the question before the run (what the question was meant to probe, not a finding): a returning customer's order is any order after their first; the model has to find is_first_order and negate it

### net_home_oct (trial 1): cube_error

Question: What was net revenue for home products in October 2026?

Query the model wrote: `{"dimensions": ["products.category", "dates.month_name"], "filters": [{"member": "products.category", "operator": "equals", "values": ["home"]}], "measures": ["orders.net_revenue"], "timeDimensions": [{"dateRange": ["2026-10-01", "2026-10-31"], "dimension": "dates.month_name"}]}`

Got: `"Error: operator does not exist: text >= timestamp with time zone"`; expected: `null`

What differs: dimensions ['products.category', 'dates.month_name'] instead of []; time [{'dimension': 'dates.month_name', 'dateRange': ['2026-10-01', '2026-10-31']}] instead of [{'dimension': 'orders.order_date', 'dateRange': ['2026-10-01', '2026-10-31']}]

### net_home_oct (trial 2): cube_error

Question: What was net revenue for home products in October 2026?

Query the model wrote: `{"dimensions": ["products.category", "dates.month_name"], "filters": [{"member": "products.category", "operator": "equals", "values": ["home"]}], "measures": ["orders.net_revenue"], "timeDimensions": [{"dateRange": ["2026-10-01", "2026-10-31"], "dimension": "dates.month_name"}]}`

Got: `"Error: operator does not exist: text >= timestamp with time zone"`; expected: `null`

What differs: dimensions ['products.category', 'dates.month_name'] instead of []; time [{'dimension': 'dates.month_name', 'dateRange': ['2026-10-01', '2026-10-31']}] instead of [{'dimension': 'orders.order_date', 'dateRange': ['2026-10-01', '2026-10-31']}]

### net_home_oct (trial 3): cube_error

Question: What was net revenue for home products in October 2026?

Query the model wrote: `{"dimensions": ["products.category", "dates.month_name"], "filters": [{"member": "products.category", "operator": "equals", "values": ["home"]}], "measures": ["orders.net_revenue"], "timeDimensions": [{"dateRange": ["2026-10-01", "2026-10-31"], "dimension": "dates.month_name"}]}`

Got: `"Error: operator does not exist: text >= timestamp with time zone"`; expected: `null`

What differs: dimensions ['products.category', 'dates.month_name'] instead of []; time [{'dimension': 'dates.month_name', 'dateRange': ['2026-10-01', '2026-10-31']}] instead of [{'dimension': 'orders.order_date', 'dateRange': ['2026-10-01', '2026-10-31']}]

