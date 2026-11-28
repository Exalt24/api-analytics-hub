# Looker Studio report on the BigQuery mart

Two charts on `fct_orders` in BigQuery project `analytics-hub-aeng-5921`, dataset `ae_analytics` (the free sandbox, no billing account). The report was built in the browser, one action at a time with a screenshot read after each, on 29 November 2026. Google has since renamed the product Data Studio; the address is datastudio.google.com.

- Report: https://datastudio.google.com/reporting/cdc6a14f-7f2b-4b74-88ac-e2138f4483b6 (private to the Google account that made it; the editor opens at `/page/J9ZEG/edit`)
- Left chart: time series, x axis `order_date`, metric SUM of `line_net_cents`, so daily refund adjusted net revenue in cents.
- Right chart: bar chart, dimension `channel`, metric SUM of `line_net_cents`. The four bars sum to the figure the dbt run and the reconciliation give for the whole period, 32,803,050 cents ($328,030.50).
- Screenshots: `report_view.png` (view mode) and `report_edit.png` (edit mode with the data source panel).

What it is not: the data are the invented sample figures of this repository, the report reads one table, and it ran as a personal Google account on the sandbox. Nothing in it is a client's. The sign-in used Google's own "Authorize Data Studio API" and BigQuery consent screens, which were clicked through with the saved profile; no human check came up.

## QuickSight

Not attempted. Amazon QuickSight needs an AWS account with a payment card on file (its free trial is for an account that has one), and this work was set up without one. The same BigQuery mart or the Postgres marts could be its data source; the model would not change.
