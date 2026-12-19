"""BigQuery partitioning, clustering and cost: the same events in a flat table and in a partitioned, clustered one, the same query on both, bytes read from
the dry run and from the finished job.

The partitioned table is split by day on event_ts, clustered on tenant_id and event_type, and demands a partition filter, so a query that would scan every
day is refused instead of billed. A second guard is a per query byte cap (maximum_bytes_billed). The events are generated here (seeded, invented).
Runs against a BigQuery project the signed in account owns; the free sandbox is enough. Bytes are exact figures from the service, the dollar
figure is bytes at an on demand rate passed in (USD per TiB, check the current price) and is an estimate.

    python analytics-engineering/logistics/bq_partitioning.py --project analytics-hub-aeng-5921 --dataset logi_demo --rows 400000
"""
from __future__ import annotations

import argparse
import io
import json
import os
import random
from datetime import datetime, timedelta, timezone

QUERY = ("select event_type, count(*) as n from {t} where event_ts >= timestamp('{d0}') and event_ts < timestamp('{d1}') and tenant_id = '{tenant}' group by 1 order by 1")
SCHEMA = [("event_id", "STRING"), ("tenant_id", "STRING"), ("event_type", "STRING"), ("shipment_id", "STRING"), ("event_ts", "TIMESTAMP"), ("payload", "STRING")]
EVENT_TYPES = ["label_created", "picked_up", "in_transit", "customs_hold", "out_for_delivery", "delivered"]


def generate_events(n: int, days: int = 90, tenants: int = 40, seed: int = 11, end: datetime | None = None):
    rng = random.Random(seed)
    end = end or datetime(2026, 12, 15, tzinfo=timezone.utc)
    for i in range(n):
        ts = end - timedelta(seconds=rng.randint(0, days * 86400))
        yield {"event_id": f"ev-{i:07d}", "tenant_id": f"t{rng.randint(1, tenants):02d}", "event_type": rng.choice(EVENT_TYPES), "shipment_id": f"shp-{rng.randint(1, n // 4):06d}",
               "event_ts": ts.isoformat(), "payload": "x" * rng.randint(20, 60)}


def bytes_for(client, bq, sql: str, **cfg):
    dry = client.query(sql, job_config=bq.QueryJobConfig(dry_run=True, use_query_cache=False, **cfg))
    job = client.query(sql, job_config=bq.QueryJobConfig(use_query_cache=False, **cfg))
    rows = [tuple(r.values()) for r in job.result()]
    return {"dry_run_bytes": dry.total_bytes_processed, "billed_bytes": job.total_bytes_billed, "processed_bytes": job.total_bytes_processed, "rows": rows}


def main() -> dict:
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", required=True)
    ap.add_argument("--dataset", default="logi_demo")
    ap.add_argument("--rows", type=int, default=400000)
    ap.add_argument("--usd-per-tib", type=float, default=6.25)
    a = ap.parse_args()
    from google.api_core.exceptions import BadRequest
    from google.cloud import bigquery as bq
    from google.oauth2.credentials import Credentials
    token = os.environ.get("AE_BQ_ACCESS_TOKEN")
    client = bq.Client(project=a.project, credentials=Credentials(token) if token else None)
    client.create_dataset(bq.Dataset(f"{a.project}.{a.dataset}"), exists_ok=True)
    schema = [bq.SchemaField(c, t) for c, t in SCHEMA]
    ndjson = "\n".join(json.dumps(r) for r in generate_events(a.rows)).encode()
    for kind in ("flat", "pc"):
        ref = f"{a.project}.{a.dataset}.events_{kind}"
        client.delete_table(ref, not_found_ok=True)
        table = bq.Table(ref, schema=schema)
        if kind == "pc":
            table.time_partitioning = bq.TimePartitioning(type_=bq.TimePartitioningType.DAY, field="event_ts")
            table.clustering_fields = ["tenant_id", "event_type"]
            table.require_partition_filter = True
        client.create_table(table)
        cfg = bq.LoadJobConfig(schema=schema, source_format=bq.SourceFormat.NEWLINE_DELIMITED_JSON)
        client.load_table_from_file(io.BytesIO(ndjson), ref, job_config=cfg).result()
    q = {k: QUERY.format(t=f"`{a.project}.{a.dataset}.events_{k}`", d0="2026-12-01", d1="2026-12-08", tenant="t07") for k in ("flat", "pc")}
    flat, pc = bytes_for(client, bq, q["flat"]), bytes_for(client, bq, q["pc"])
    out = {"rows_loaded": a.rows, "query": QUERY, "flat": flat, "partitioned_clustered": pc, "same_answer": flat["rows"] == pc["rows"]}
    out["dry_run_ratio"] = round(flat["dry_run_bytes"] / max(pc["dry_run_bytes"], 1), 1)
    out["billed_ratio"] = round(flat["billed_bytes"] / max(pc["billed_bytes"], 1), 1)
    for k, v in (("flat", flat), ("partitioned_clustered", pc)):
        v["usd_estimate"] = round(v["billed_bytes"] / 2**40 * a.usd_per_tib, 8)
    try:
        client.query(f"select count(*) from `{a.project}.{a.dataset}.events_pc`").result()
        out["no_filter_refused"] = False
    except BadRequest as e:
        out["no_filter_refused"] = "partition" in str(e).lower() or "filter" in str(e).lower()
        out["no_filter_error"] = str(e)[:160]
    try:
        client.query(q["flat"], job_config=bq.QueryJobConfig(maximum_bytes_billed=1_000_000, use_query_cache=False)).result()
        out["byte_cap_refused"] = False
    except Exception as e:  # noqa: BLE001
        out["byte_cap_refused"] = "bytes billed" in str(e).lower() or "exceeded" in str(e).lower()
        out["byte_cap_error"] = str(e)[:160]
    for row in (flat, pc):
        row["rows"] = [list(r) for r in row["rows"]]
    print(json.dumps(out, indent=2, default=str))
    return out


if __name__ == "__main__":
    main()
