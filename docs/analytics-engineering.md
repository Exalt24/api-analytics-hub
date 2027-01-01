# Analytics engineering layer

`analytics-engineering/` models the hub's daily figures the way an analytics engineer would: a dbt Core project with staging models, four marts, 66 tests and a freshness check, run on Postgres and on BigQuery's free sandbox; a Cube semantic layer on the marts; a check that a local model can answer business questions by writing Cube queries; a reconciliation of the marts against the report numbers; a metric glossary in OpenMetadata; a two chart Looker Studio report; and freshness and test alerts to a Slack webhook.

**What ran where, and what it is.** Every figure is invented sample data. Postgres, Cube, Cube Store, OpenMetadata and the local model ran on one Windows machine in Docker. dbt also ran against BigQuery's free sandbox (project `analytics-hub-aeng-5921`, datasets `ae_raw` and `ae_analytics`, no billing account); the sandbox expires tables after 60 days by default, so those two datasets will go. The Looker Studio report ran as one personal Google account on that sandbox. The Slack webhook is a stand-in written from Slack's documentation, not Slack. None of it ran for a client, and QuickSight was not attempted (it needs an AWS account with a card).

## The data

The hub stores one figure per source, metric, day and currency. It holds no order lines and no campaigns, so `data/generate_raw.py` invents them: for every day it splits the hub's own daily figures (orders, gross sales, refunds, customers, ad spend, impressions, clicks, purchases, purchase value) into rows that add back to them exactly. The result is 6,911 orders in 10,341 lines, 68 refunds, 2,614 customers, 12 products and 552 campaign days, written to `data/raw/*.csv` with no randomness, so two runs give the same bytes. The four hub tables are copied from the CSV files the Power BI report reads (`powerbi/data`), which were written from the hub's Postgres tables; a plain schema holds the copy because the hub's own tables sit behind forced row level security. `data/load_warehouse.py` loads the same rows into a Postgres schema or a BigQuery dataset.

## 1. dbt Core project (`analytics-engineering/dbt`)

Seven staging views (one per source table, with `stg_hub__daily_figures` joining the source and metric names on), four mart tables, 66 data tests (59 generic, 7 singular), 10 sources and a freshness block on the three that load on a schedule (warn after 36 hours, error after 3 days).

| Mart | Grain | What is in it |
|---|---|---|
| `fct_orders` | one order line | gross, refund share and net revenue in cents; `is_first_order_for_customer` and `days_since_prior_order` from windows over the customer's orders; the order's refunds spread over its lines by a running share that adds back to the refund to the cent |
| `dim_product` | one product | units, gross and net sold, first and last sale, price band, rank by net revenue inside the category |
| `dim_date` | one calendar day | built from a date spine, no gaps |
| `fct_ad_spend_daily` | one ad account, campaign and day | gap filled with zero days, rolling seven day spend and purchase value (`rows between 6 preceding and current row`), ROAS, click through rate, share of the account's spend, rank inside the day |

Tests: `unique`, `not_null`, `relationships` and `accepted_values` on the keys and the closed lists, a `unique_combination` generic test for the composite grains, and seven singular tests: each day's orders, gross sales and distinct customers against the hub's own figures; every cent refunded lands on a line; no line below zero net; one first order per customer; campaign spend, clicks and purchase value against the hub's ad account; the rolling seven day spend against a self join; and money in whole cents.

```bash
docker run -d --name ae-warehouse -e POSTGRES_USER=ae -e POSTGRES_PASSWORD=ae -e POSTGRES_DB=warehouse -p 127.0.0.1:5441:5432 postgres:17-alpine
python -m venv analytics-engineering/dbt/.venv && analytics-engineering/dbt/.venv/Scripts/pip install dbt-core dbt-postgres dbt-bigquery psycopg2-binary pytest
python analytics-engineering/data/load_warehouse.py postgres
cd analytics-engineering/dbt && .venv/Scripts/dbt source freshness --profiles-dir . && .venv/Scripts/dbt build --profiles-dir . && .venv/Scripts/dbt docs generate --static --profiles-dir .
```

**Postgres run** ([build](../analytics-engineering/runs/postgres/dbt_build.txt), [freshness](../analytics-engineering/runs/postgres/dbt_source_freshness.txt)): `PASS=77 WARN=0 ERROR=0` (11 models and 66 tests), 3 of 3 sources fresh. dbt 1.12.7, dbt-postgres 1.11.0, Postgres 17.

**BigQuery run** ([build](../analytics-engineering/runs/bigquery/dbt_build.txt), [freshness](../analytics-engineering/runs/bigquery/dbt_source_freshness.txt)): the same project with `-t bq_token`, `PASS=77`, 3 of 3 sources fresh, 48 seconds. `data/compare_engines.py` runs 23 aggregate figures over the four marts on both warehouses (row counts, sums of money, the first order flag, the day gap sum, the weekday sum, rolling sums, the ROAS sum rounded to four places) and they all agree ([output](../analytics-engineering/runs/bigquery_vs_postgres.txt)). Docs: `runs/dbt-docs/dbt_docs_postgres.html` and `dbt_docs_bigquery.html` (each one self contained file, plus `catalog_*.json`).

**SQL differences handled** (one macro each in `dbt/macros/dialect.sql`, a Postgres body and a BigQuery body):

| Difference | Postgres | BigQuery |
|---|---|---|
| integer division | `sum()` of a bigint is `numeric`, so `/` keeps fractions | `/` returns a float; `DIV` truncates on both |
| a ratio with a zero denominator | `case when b = 0 then null else a::numeric / b end` | `SAFE_DIVIDE` |
| ISO weekday | `extract(isodow ...)` | `DAYOFWEEK` runs Sunday 1 to Saturday 7, so `mod(dow + 5, 7) + 1` |
| start of the week | `date_trunc('week', d)` (Monday) | `date_trunc(d, isoweek)` |
| a column of dates | `generate_series(...)` | `unnest(generate_date_array(...))` |
| month and day names | `to_char(d, 'Month')` pads with blanks, so trimmed | `format_date('%B', d)` |
| date arithmetic and truncation | `dbt.dateadd`, `dbt.date_trunc`, `dbt.datediff` | the same calls |
| a typed null | `dbt.type_string()`, `dbt.type_bigint()` | the same calls |

No `FILTER (where ...)` clause is used (BigQuery has none; `case when` inside the aggregate instead) and no `date + integer`. One thing the BigQuery run could not show: the sandbox's own limits (60 day expiry, a daily query quota) were not reached.

**A defect the tests first missed.** The first refund split used `/`, which on Postgres divides numeric sums and left fractions of a cent on every line. The total check passed because fractional pieces still add back to the refund. `assert_money_is_whole_cents` was added, and the fix is `div()`.

**Mutation check** (`dbt/mutation_check.py`, [output](../analytics-engineering/runs/dbt_mutation_check.txt)): 66 mutants, one for each test. A mutant damages a copy of the raw tables (a duplicated row, a null, a value outside the list, an orphan key, a price a cent off) or edits a copy of the project (a window frame shifted a day, a column replaced by a constant, a join made to repeat rows) and builds into a separate schema; the test named for it must fail. **66 of 66 caught**, after one structural fix: the hub staging model had inner joins, which silently dropped the orphan rows its own `not_null` and `relationships` tests were meant to see, so they are left joins now.

## 2. Cube semantic layer (`analytics-engineering/cube`)

Cube 1.8.34 and Cube Store 1.8.34 from the open source images, against the Postgres marts. Four cubes (`orders`, `products`, `dates`, `ad_spend`) with measures, dimensions, joins and a described definition on each measure, and one pre-aggregation (`orders.daily_by_channel`: gross, refunds, net, units and lines by day, channel and status). `average_order_value` is gross over orders and says so; `average_net_order_value` is separate. The pre-aggregation holds only additive measures because Postgres here has no approximate distinct count.

`cube/test_cube_api.py` signs a token with the container's throwaway secret, queries the REST API and compares every figure with plain SQL run on the raw tables, written separately from the dbt models: totals, net revenue by channel, monthly new customers and orders, net revenue by product category (with the refund split redone in SQL), average order value gross and net, ad spend, ROAS and click through rate by campaign, and a rollup query whose response must name `daily_by_channel` as the pre-aggregation used (a distinct count query must not). 8 tests pass ([output](../analytics-engineering/runs/cube_tests.txt)). The expected SQL once kept fractions of a cent for the same reason the dbt split did.

## 3. Natural language query check (`analytics-engineering/nlq`)

`harness.py` gives a local model (Ollama, grammar constrained to a Cube query shape) the list of Cube measures and dimensions with their descriptions and one of 32 fixed business questions. The model must answer with a Cube query, not SQL. The harness runs it and compares the number with a hand written SQL answer on the raw tables. Installed models were `qwen3:14b`, `qwen3:8b`, `qwen3.5:9b` and smaller ones; `qwen3:14b` is the largest dense model installed that runs fully on the 16 GB GPU, so it is the headline (the qwen3.5 models were not tried). Thinking was switched off so the answer is the query alone. Temperature 0.4, seeds 1000 to 1002, 3 trials per question, 96 trials.

Before any model was blamed, a perfect-model run (the oracle query for each question) scored 32 of 32, which shows the questions, the expected SQL, the Cube model and the comparison agree (`test_harness.py` runs it).

| Run | Correct | Accuracy | 95% interval, whole questions resampled | Wilson, trials independent |
|---|---|---|---|---|
| qwen3:14b | 85 of 96 | **88.5%** | 77.1% to 97.9% | 80.6% to 93.5% |
| qwen3:8b | 83 of 96 | 86.5% | 75.0% to 95.8% | 78.2% to 91.9% |
| qwen3:14b, first grading (see below) | 76 of 96 | 79.2% | 64.6% to 91.7% | 70.0% to 86.1% |

The first interval is the one to trust: the three trials of a question are not independent. The two models are not distinguishable at this sample size.

**What was changed after seeing the first results, in the open.** The first grading counted a month label of "June" and an extra `campaign_id` column beside `campaign_name` as wrong answers, and one question (the campaign with the best ROAS) turned out to be a three way tie because the invented campaigns split the account's figures in fixed shares. The comparison now accepts a month name as that month and an extra id column; the tie question was replaced by "which campaign spent the most". The model's stored outputs were graded again without asking it anything (`regrade`), and the replacement question was asked fresh. The strict first run is kept as `nlq/results/qwen3-14b-run1-strict.*`. A single number question still must come back as one number.

**All 11 failed trials of qwen3:14b are kept** ([report](../analytics-engineering/nlq/results/qwen3-14b.md), every query and answer in the `.jsonl`). None chose a wrong measure. All were over grouping or a dimension misused, on four questions:

| Question | Trials failed | What the model did | What it shows about the definitions |
|---|---|---|---|
| New customers in July | 2 of 3 | right measure (`new_customers`), plus `order_date` as a dimension: 31 daily rows | the definition worked; nothing tells the model that "how many" wants no split, and `order_date` serves as both the filter and a group |
| Gross revenue on weekends | 3 of 3 | grouped by `dates.is_weekend` instead of filtering on it (the right number is in the `true` row) | a boolean dimension invites grouping; filtering is the same fact stated the other way |
| Orders from returning customers | 3 of 3 | right filter on `is_first_order`, plus `customer_id` as a dimension: 681 rows | the question counts orders but says customers, and `customer_id` is an obvious dimension |
| Net revenue for home products in October | 3 of 3 | used `dates.month_name` (a string) as the time dimension: a Postgres type error | the layer offers two ways to say a month, a time dimension with a range and a text label; a text column should not look like a time field |

qwen3:8b failed 13 trials on six questions: three of the same four (weekends, returning orders, home products in October) and total gross revenue (2 trials), monthly ad spend (1) and the top spending campaign (1). For total gross revenue it put `ad_spend.date_day` in the time range of an orders measure, which Cube refused ("can't find join path"), because the two fact cubes join the calendar but not each other. The ambiguous questions did not hurt: "what was revenue" (gross and net both exist) and "average order value" with and without refunds were right 3 of 3 for both models, which suggests the written measure descriptions did their job; this is 32 questions and two models, not proof.

## 4. Reconciliation (`analytics-engineering/reconcile`)

`reconcile.py` compares the mart figures with the report numbers (the CSV the Power BI report reads) for orders, gross sales, refunds, net sales, ad spend and ad purchase value, every month and the whole period, 42 comparisons, and writes a variance table and plain English sentences ([output](../analytics-engineering/runs/reconciliation.md)). 30 agree to the cent and 12 differ for one reason: the report counts a refund on the day the money went back, the marts count it on the day of the order it belongs to. "Explained" means the difference equals that timing effect worked out separately from the raw refunds and orders, so the explanation is checked against the numbers (for example, refunds in August: report $405.00, marts $280.00, and $405.00 paid out in August against $280.00 belonging to August orders). The whole period agrees exactly. It also checks the three days the ad platform claims more purchase value than the store's net sales: the marts find the same three (10 June, 4 August, 28 September), one of them $4.44 different, explained by the same effect on that day.

**Planted variance.** One order line in September carrying $912.00 too much gross and net: the script exits 1 and names it ("Gross sales for 2026-09: the report shows $61,567.50, the marts show $62,479.50, so the marts are $912.00 higher", [output](../analytics-engineering/runs/reconciliation_planted_variance.md)). A cent of ad spend and a dropped order are caught the same way. 14 tests, and `reconcile/mutation_check.py` breaks the guard 17 ways (tolerance widened, every difference counted as a match, any refund gap explained, a sign or direction flipped, the exit code forced to zero, the whole period or the last month skipped, an over-claim day missing on one side, a wrong column read): 17 of 17 caught, after the first pass missed a timing effect applied to figures it does not touch, which now has a test ([output](../analytics-engineering/runs/reconcile_mutation_check.txt)).

## 5. OpenMetadata (`analytics-engineering/openmetadata`)

The documented 2.1.1 quickstart compose (server, ingestion, MySQL, Elasticsearch; the unchanged file is `docker-compose.upstream.yml`) with container names starting `ae-`, only ports 8585 and 8586 published and a named volume for MySQL. Measured with `docker stats` when idle after the work: 1.48 GiB (ingestion) + 1.23 GiB (server) + 0.75 GiB (MySQL) + 1.76 GiB (Elasticsearch) = about 5.2 GiB, on a Docker VM with 15.6 GiB and a machine with 26 GB free ([saved](../analytics-engineering/runs/openmetadata_memory.txt)). It fits comfortably here; a machine with 8 GB would not run it beside much else.

`ingest_warehouse.py` runs OpenMetadata's own Postgres connector, then its dbt connector (model and column descriptions, tests, lineage) from the files dbt wrote, inside the ingestion container ([output](../analytics-engineering/runs/openmetadata_ingest.txt)). `glossary.py` then creates the glossary `AnalyticsMetrics` through the REST API: 15 terms (gross revenue, refunds, net revenue, refund timing, new customer, returning order, average order value, refund rate, ad spend, ROAS, rolling seven day figure and others) with definitions that match the Cube descriptions, synonyms and related terms, linked to 3 tables and 11 columns (for example `fct_orders.line_net_cents` carries Net revenue). It reads everything back through the API and checks each definition and link ([read back](../analytics-engineering/runs/openmetadata_readback.json)). Four tests: one changes a definition and removes a link, expects both noticed, and expects `apply` to repair them. Two details found on the way: OpenMetadata makes a related term in both directions, and a glossary term set on a table also appears on every column as a derived tag, which the first read back counted as 48 column links instead of 11.

CI does not start OpenMetadata.

## 6. Looker Studio

Two charts on `fct_orders` in BigQuery, built in the browser one action at a time with a screenshot read after each: [looker/README.md](../analytics-engineering/looker/README.md), screenshots `report_view.png` and `report_edit.png`. Private to the Google account. The bars sum to the same net revenue as the dbt run. QuickSight: not attempted, it needs an AWS account with a card.

## 7. Freshness and test alerts (`analytics-engineering/alerts`)

`dbt_alerts.py` runs `dbt source freshness` and `dbt test`, reads `sources.json` and `run_results.json` and posts one Slack message naming each stale source (with its age and limit) and each failing test (with its row count). A clean run posts nothing. An alert that cannot be delivered exits 2 and still prints the failure; the webhook address comes from the environment and is never printed. `fake_slack.py` applies the two payload rules of Slack's webhook that matter here and is not Slack. 10 tests: parsing, a seeded property test (300 random mixes of stale sources and failing tests, each named once under its own heading), and the real scenarios on copies of the raw tables: a planted stale source, a planted failing test, both at once, neither, a webhook that is down and one that answers 500 ([a posted message](../analytics-engineering/runs/alerts_demo.txt)).

## 8. Incremental model (`analytics-engineering/dbt_incremental`)

A small separate dbt project (so the four marts and the 66 tests above stay as they were) with one incremental model, `fct_orders_incremental`, one row per order, on Postgres. Each run reads only the raw orders loaded since the newest row already in the table, less a lookback (`lookback_hours`, 6 by default), and replaces what it finds by `order_id` (`delete+insert` on the unique key). A new order is added, a changed order (the same `order_id` with a later `_loaded_at`, for example a refund moving `financial_status`) replaces its old row, and a row read twice leaves one row.

`test_incremental.py` runs it against the throwaway warehouse: a first build holds every raw order; then a new order, a changed order and an order placed months ago that landed late are written to the raw table; an incremental run adds the two new orders and replaces the changed one without a duplicate; the table is identical to a `--full-refresh` rebuild from every raw row; and a second incremental run changes nothing. The raw table is put back afterwards. Four guards broken by hand (no unique key, append instead of replace, a watermark moved ahead of the newest row, a filter that reads nothing new) were each caught ([the saved output](test-runs/2026-12-10-incremental-mutation.txt)).

What it does not do: a raw row that lands later than the lookback behind the newest row is not picked up until a `--full-refresh`; the delete+insert strategy and the interval syntax are Postgres only (not run on BigQuery); the data is the invented sample store.

## 9. Aquatics mart and a second company (`analytics-engineering/aquatics`, `dbt_aquatics`)

A second dbt project, built and tested on generated sample data: a seeded generator for a company with three lines of business that share one customer and location table (a swim school, lifeguard staffing and pool service), 10 marts, 121 tests with a mutant for each, and a Power BI project over the marts. The same code then onboards a second company from its JSON file alone and proves that the first company's rows, checksums and permissions are unchanged. [Aquatics mart](aquatics-mart.md), [second company onboarding](second-company-onboarding.md).

## 10. Dagster pipeline (`analytics-engineering/orchestration`)

Three Dagster assets in a line, `raw_tables`, `dbt_marts` and `reconciliation`, a job over all three and a daily schedule at 22:00 UTC (six in the morning in Manila). `dbt_marts` runs `dbt build` and then reads `run_results.json`: any node that is not a success fails the asset and the failure lists the node ids. `reconciliation` fails when the script exits 1. [Asset table, commands and limits](../analytics-engineering/orchestration/README.md).

`test_pipeline.py` runs the real assets on the throwaway Postgres warehouse: the graph is a line, a full run gives 77 passing dbt nodes and a reconciliation, a duplicated raw order fails `dbt_marts`, and a $912 variance planted in `fct_orders` fails `reconciliation`, each put back by a fresh run afterwards. Four breakages made by hand in `pipeline.py` (dbt failures ignored, the dependency edge removed, the reconciliation exit code ignored, a failed test counted as a success) each turned a test red, 4 of 4 caught ([passing run](test-runs/2026-12-19-dagster-pipeline.txt)). Dagster 1.13, Python 3.13.

## 11. LookML (`analytics-engineering/looker/lookml`)

A model with two explores (`orders`, `ad_spend`) and four views over the marts, in LookML: dimensions, time dimension groups, joins with relationships, and measures that turn cents into dollars (net revenue, gross, refunds, new customers, ROAS, click through rate). Looker is not installed here (it needs a licensed instance), so `test_lookml.py` stands in: it parses the files with the `lkml` library, resolves every `${}` reference and join field, looks each column up in the warehouse, turns every dimension and measure into SQL and runs it on Postgres, and checks that the net revenue measure equals a hand written sum over `fct_orders` and that new customers equals a direct distinct count. 8 tests pass ([run](test-runs/2026-12-19-lookml-checks.txt)); four breakages made by hand (a renamed column, a misspelled join field, a removed primary key, the net revenue measure pointed at gross) each failed at least one test, 4 of 4 caught. This shows the files parse and compute the right figures on Postgres, and it does not show them rendering in Looker.

## 12. Logistics slice (`analytics-engineering/logistics`)

Shipments, inventory movements and a WMS count snapshot (invented, seeded), with a reconciliation mart that compares the ledger's on hand quantity with the WMS count and finds exactly the six variances planted in it. Around it: a signed 3PL webhook receiver (HMAC over timestamp and body, stale and forged deliveries refused, dedupe by delivery id, raw event and projection in one transaction), an incremental Postgres to BigQuery load (watermark plus lookback overlap, watermark moved only after the sink accepted the batch), a Pub/Sub micro-batch consumer (acknowledge after load, dead letter with a reason) and a pipeline monitor that posts freshness, volume, failed run and load lag alerts once per cooldown. The BigQuery part ran on the free sandbox: 400,000 events in a flat table and in one partitioned by day and clustered by tenant and event type, the same query reading 10.6 MB against 0.82 MB, a query with no partition filter refused and a byte cap that stops a runaway query ([partitioning run](test-runs/2026-12-19-bigquery-partitioning.txt), [end to end run](test-runs/2026-12-19-logistics-end-to-end.txt)). The 3PL sender, Pub/Sub (emulator) and Slack are stand-ins, the source Postgres is a local container standing in for AlloyDB, and the sandbox refuses DML so the BigQuery upsert is a rewrite, not a MERGE. 40 tests, and 11 guards broken one at a time each turned the suite red. The same folder also holds two bounded contexts (a `Shipment` and a `StockLedger` aggregate joined only by an anti-corruption layer), data products with an owner, a column contract and a contract test per domain, Kubernetes manifests validated with kubeconform (never applied to a cluster), and a Cloud Storage landing step, an Apache Beam pipeline and an Airflow DAG run against the fake-gcs emulator, Beam's local runner and Airflow's DAG parser (not Dataflow or Composer); 21 guards now broken one at a time, all caught. [Details and limits](../analytics-engineering/logistics/README.md).

## Tests and CI

| Suite | Count | Needs |
|---|---|---|
| `logistics/test_logistics.py` and `test_stream_emulator.py` | 38 and 2 | local Postgres, and the Pub/Sub emulator for the 2 |
| `logistics/domain`, `data_products`, `k8s`, `gcp` | 34, 7, 5 and 7 | none; Postgres for the contracts; kubeconform optional; Docker for the GCP group (`gcp/run_dev.ps1`) |
| `orchestration/test_pipeline.py` | 6 | warehouse and the dbt virtualenv |
| `looker/lookml/test_lookml.py` | 8 | warehouse with the marts built |
| dbt build, Postgres and BigQuery | 66 tests each | warehouse |
| `dbt/mutation_check.py` | 66 mutants | warehouse, about 8 minutes |
| `cube/test_cube_api.py` | 8 | Cube and Cube Store |
| `nlq/test_harness.py` | 9 (8 offline, the oracle run needs Cube) | |
| `reconcile/test_reconcile.py` and `mutation_check.py` | 14 tests, 17 mutants | warehouse |
| `alerts/test_alerts.py` | 10 | warehouse |
| `openmetadata/test_glossary.py` | 4 (2 offline) | OpenMetadata |
| `aquatics/test_generator.py` | 37 | nothing |
| `aquatics/test_powerbi_aquatics.py` | 23 | nothing (one test needs the warehouse) |
| `aquatics/test_second_company.py` | 19 | warehouse and the hub database |
| `dbt_aquatics` build, and its `mutation_check.py` | 121 tests, 124 mutants | warehouse, about 18 minutes |
| `aquatics/mutation_check.py` | 30 mutants | 17 offline, 13 need both databases |

`.github/workflows/analytics-engineering.yml` is a separate Linux workflow with a timeout, run only when this folder changes: a Postgres service, the loader, `dbt build` and source freshness, and the reconciliation, alert, glossary-offline and NLQ-offline tests. It does not start Cube, OpenMetadata, BigQuery or Ollama and does not run the 8 minute dbt mutation check.

## Limits

- Invented data: the order, refund, customer and campaign rows are split from the hub's own daily figures by a script, so their daily totals match by construction; the reconciliation's finding is about the refund timing, not about a real shop.
- BigQuery: the free sandbox only, one project, tables expire after 60 days. The dbt project ran there once through a short lived access token from `gcloud auth print-access-token`.
- The NLQ check is 32 questions, one temperature and two models; the intervals are wide.
- Cube and OpenMetadata ran locally in Docker, with throwaway credentials that exist only in those containers.
- The Looker Studio report is private and one table deep; QuickSight was not attempted.
- The Slack webhook is a stand-in written from Slack's documentation.


