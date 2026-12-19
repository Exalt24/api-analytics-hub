"""Airflow DAG for the logistics slice: land events in Cloud Storage, transform them with the Beam pipeline, load BigQuery, check pipeline health.

Cloud Composer is Google's managed Airflow and runs a DAG file like this one from its bucket; this file has NOT been deployed to Composer (that needs a
Google Cloud project with billing). The tests import and parse it with Airflow itself and check its shape. The task callables import their work
lazily, so parsing the DAG needs only Airflow.
"""
from __future__ import annotations

import os
from datetime import date, datetime, timedelta

from airflow import DAG
from airflow.operators.python import PythonOperator


BUCKET = os.environ.get("LANDING_BUCKET", "logistics-landing")


def _land(ds, **ctx):
    """Copy the day's raw 3PL deliveries from the operational Postgres into Cloud Storage as one NDJSON batch."""
    import json
    from google.cloud import storage
    from common import connect
    from gcs_landing import land_batch
    with connect().cursor() as cur:
        cur.execute("select delivery_id, tenant_id, event_type, payload, received_at from logi.raw_3pl_events where received_at::date = %s", (ds,))
        rows = [{"event_id": r[0], "tenant_id": r[1], "event_type": r[2], "event_ts": r[4].isoformat(), "payload": json.dumps(r[3], sort_keys=True)} for r in cur.fetchall()]
    land_batch(storage.Client(), BUCKET, date.fromisoformat(ds), f"pg-{ds}", rows)


def _transform(ds, **ctx):
    """Validate, dead letter and keep the newest row per event with the Beam pipeline."""
    from beam_pipeline import run
    run(f"gs://{BUCKET}/events/dt={ds}/*.ndjson", f"gs://{BUCKET}/clean/dt={ds}/events")


def _load(**ctx):
    """Move the operational tables to BigQuery with the watermark loader."""
    from common import connect
    from pg_to_bq import sync_table
    from sinks import SPECS, BigQuerySink
    conn, sink = connect(), BigQuerySink(os.environ["GCP_PROJECT"], os.environ.get("BQ_DATASET", "logi_demo"))
    for name in SPECS:
        sync_table(conn, sink, name)


def _health(**ctx):
    """Post an alert when events are stale, volume dropped or a load failed."""
    from common import connect
    from monitor import run
    run(connect(), os.environ.get("SLACK_WEBHOOK_URL", ""))


default_args = {"owner": "logistics-data", "retries": 2, "retry_delay": timedelta(minutes=5), "execution_timeout": timedelta(minutes=30)}

with DAG(
    dag_id="logistics_daily",
    description="Land, transform, load and check the logistics events",
    start_date=datetime(2026, 12, 1),
    schedule="0 22 * * *",
    catchup=False,
    max_active_runs=1,
    default_args=default_args,
    tags=["logistics"],
) as dag:
    land = PythonOperator(task_id="land_events_in_gcs", python_callable=_land)
    transform = PythonOperator(task_id="transform_with_beam", python_callable=_transform)
    load = PythonOperator(task_id="load_to_bigquery", python_callable=_load)
    health = PythonOperator(task_id="check_pipeline_health", python_callable=_health, trigger_rule="all_done")
    land >> transform >> load >> health
