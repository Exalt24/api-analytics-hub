#!/usr/bin/env python
"""Run the same aggregate checks over the marts on Postgres and on BigQuery and print both side by side. Exit 1 if any figure differs.

A dbt build that passes on both warehouses shows each one agrees with its own tests; this shows the two warehouses agree with each other.
Needs the Postgres warehouse on 5441 and, for BigQuery, AE_BQ_ACCESS_TOKEN (gcloud auth print-access-token) and AE_BQ_PROJECT.
"""
from __future__ import annotations

import os
import sys

# one query per mart, written in the SQL both engines share
CHECKS = {
    "fct_orders": """select count(*) as row_count, sum(line_gross_cents) as gross_cents, sum(allocated_refund_cents) as refund_cents, sum(line_net_cents) as net_cents,
        sum(case when is_first_order_for_customer then 1 else 0 end) as first_order_lines, sum(coalesce(days_since_prior_order, 0)) as days_since_prior_sum,
        count(distinct customer_id) as customers from {t}fct_orders""",
    "dim_product": "select count(*) as row_count, sum(units_sold) as units, sum(net_cents) as net_cents, sum(net_revenue_rank_in_category) as rank_sum from {t}dim_product",
    "dim_date": """select count(*) as row_count, sum(iso_weekday) as weekday_sum, sum(case when is_weekend then 1 else 0 end) as weekend_days,
        sum(case when is_month_end then 1 else 0 end) as month_ends, count(distinct week_start) as weeks, count(distinct month_name) as month_names from {t}dim_date""",
    "fct_ad_spend_daily": """select count(*) as row_count, sum(spend_7d_cents) as spend_7d, sum(purchase_value_7d_cents) as value_7d, sum(round(roas_7d, 4)) as roas_7d_sum,
        sum(spend_rank_in_account_day) as rank_sum, sum(case when is_gap_filled then 1 else 0 end) as gap_days from {t}fct_ad_spend_daily""",
}


def postgres() -> dict:
    import psycopg2

    conn = psycopg2.connect(os.environ.get("AE_PG_DSN", "postgresql://ae:ae@127.0.0.1:5441/warehouse"))
    out = {}
    with conn, conn.cursor() as cur:
        for name, sql in CHECKS.items():
            cur.execute(sql.format(t="analytics."))
            out[name] = {d[0]: row for d, row in zip(cur.description, cur.fetchone())}
    return out


def bigquery() -> dict:
    from google.cloud import bigquery
    from google.oauth2.credentials import Credentials

    project, dataset = os.environ["AE_BQ_PROJECT"], os.environ.get("AE_BQ_DATASET", "ae_analytics")
    client = bigquery.Client(project=project, credentials=Credentials(os.environ["AE_BQ_ACCESS_TOKEN"]))
    out = {}
    for name, sql in CHECKS.items():
        row = list(client.query(sql.format(t=f"`{project}.{dataset}`.")).result())[0]
        out[name] = dict(row.items())
    return out


def norm(v):
    return round(float(v), 4) if v is not None else None


def main() -> int:
    pg, bq = postgres(), bigquery()
    bad = 0
    for mart in CHECKS:
        for col in pg[mart]:
            a, b = norm(pg[mart][col]), norm(bq[mart][col])
            same = a == b
            bad += not same
            print(f"{'ok  ' if same else 'DIFF'} {mart}.{col}: postgres={a} bigquery={b}")
    print("the two warehouses agree on every figure" if not bad else f"{bad} figure(s) differ")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
