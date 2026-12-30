"""Incremental load from the operational Postgres to the warehouse: a watermark on (updated_at, key), a lookback overlap and an idempotent MERGE.

Why this shape: the source is an operational database, so a full copy every run costs too much and a plain `updated_at > watermark` misses a row whose
transaction committed after a later row did. The loader re-reads a short lookback window behind the watermark every run, and the sink's keep-newest-per-key
upsert makes the overlap harmless. The watermark moves only AFTER the sink accepted the batch, so a failed load is retried from the same place, never skipped.

What it is not: change data capture. It does not read the write ahead log, so a row deleted at the source is not deleted in the warehouse, and a row
updated without touching updated_at is invisible. The source in the tests is a local Postgres standing in for AlloyDB (same wire protocol and SQL).

    python analytics-engineering/logistics/pg_to_bq.py --project <gcp project> --dataset logi_demo
"""
from __future__ import annotations

import argparse
from datetime import timedelta

from common import connect, utcnow
from sinks import SPECS, BigQuerySink, TableSpec

LOOKBACK = timedelta(minutes=5)
#: the tables that live in the operational Postgres. stream_events is written to BigQuery by the Pub/Sub consumer and has no source table to load from.
SOURCE_TABLES = ("shipments", "inventory_movements")


def _columns(spec: TableSpec) -> list[str]:
    return [c for c, _ in spec.columns]


def sync_table(conn, sink, name: str, batch: int = 500, lookback: timedelta = LOOKBACK) -> int:
    spec = SPECS[name]
    cols = _columns(spec)
    pipeline = f"pg_to_bq:{name}"
    with conn.cursor() as cur:
        cur.execute("insert into logi.pipeline_runs (pipeline, status) values (%s, 'failed') returning run_id", (pipeline,))
        run_id = cur.fetchone()[0]
        cur.execute("select watermark_ts, watermark_id from logi.load_state where pipeline = %s", (pipeline,))
        state = cur.fetchone()
    conn.commit()
    total, wm_ts, wm_id, error = 0, state[0] if state else None, state[1] if state else None, None
    try:
        start_ts = (wm_ts - lookback) if wm_ts else None
        page_ts, page_id = start_ts, ""
        while True:
            with conn.cursor() as cur:
                if page_ts is None:
                    cur.execute(f"select {', '.join(cols)} from logi.{name} order by {spec.ts_field}, {spec.key} limit %s", (batch,))
                else:
                    cur.execute(f"select {', '.join(cols)} from logi.{name} where ({spec.ts_field}, {spec.key}) > (%s, %s) order by {spec.ts_field}, {spec.key} limit %s",
                                (page_ts, page_id, batch))
                rows = [dict(zip(cols, r)) for r in cur.fetchall()]
            conn.commit()
            if not rows:
                break
            sink.merge(spec, rows)  # may raise: the watermark below has not moved yet
            total += len(rows)
            last = rows[-1]
            page_ts, page_id = last[spec.ts_field], last[spec.key]
            if wm_ts is None or (page_ts, page_id) > (wm_ts, wm_id or ""):
                wm_ts, wm_id = page_ts, page_id
            with conn.cursor() as cur:
                cur.execute("insert into logi.load_state (pipeline, watermark_ts, watermark_id) values (%s,%s,%s) on conflict (pipeline) do update set watermark_ts = excluded.watermark_ts, watermark_id = excluded.watermark_id",
                            (pipeline, wm_ts, wm_id))
            conn.commit()
    except Exception as exc:
        conn.rollback()
        error = f"{type(exc).__name__}: {exc}"
    with conn.cursor() as cur:
        cur.execute("update logi.pipeline_runs set status = %s, rows_loaded = %s, finished_at = %s, error = %s where run_id = %s",
                    ("failed" if error else "ok", total, utcnow(), error, run_id))
    conn.commit()
    if error:
        raise RuntimeError(error)
    return total


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", required=True)
    ap.add_argument("--dataset", default="logi_demo")
    a = ap.parse_args()
    c, s = connect(), BigQuerySink(a.project, a.dataset)
    for t in SOURCE_TABLES:
        print(t, sync_table(c, s, t))
