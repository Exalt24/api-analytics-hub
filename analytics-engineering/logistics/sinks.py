"""Warehouse sinks for the logistics loaders: a BigQuery sink (load job into a staging table, then MERGE) and an in memory sink for tests.

A sink has one job: `merge(table, rows)` upserts rows by the table's key and keeps the row with the newer `ts_field`, so loading the same rows twice,
or a batch that overlaps the last one, changes nothing. That is what lets the loaders replay safely after a failure.
"""
from __future__ import annotations

import json
import os
import uuid
from dataclasses import dataclass, field
from datetime import datetime


@dataclass
class TableSpec:
    name: str
    key: str
    ts_field: str  # the column that decides which version of a row wins; also the partition column
    columns: list[tuple[str, str]]  # (name, BigQuery type)
    cluster: list[str] = field(default_factory=list)


SPECS = {
    "shipments": TableSpec("shipments", "shipment_id", "updated_at",
                           [("shipment_id", "STRING"), ("tenant_id", "STRING"), ("carrier", "STRING"), ("status", "STRING"), ("origin", "STRING"),
                            ("destination", "STRING"), ("created_at", "TIMESTAMP"), ("updated_at", "TIMESTAMP")], ["tenant_id", "carrier"]),
    "inventory_movements": TableSpec("inventory_movements", "movement_id", "updated_at",
                                     [("movement_id", "STRING"), ("tenant_id", "STRING"), ("sku", "STRING"), ("warehouse", "STRING"), ("qty", "INT64"),
                                      ("reason", "STRING"), ("shipment_id", "STRING"), ("moved_at", "TIMESTAMP"), ("updated_at", "TIMESTAMP")], ["tenant_id", "sku"]),
    "stream_events": TableSpec("stream_events", "event_id", "event_ts",
                               [("event_id", "STRING"), ("tenant_id", "STRING"), ("event_type", "STRING"), ("shipment_id", "STRING"), ("event_ts", "TIMESTAMP"),
                                ("payload", "STRING")], ["tenant_id", "event_type"]),
}


def _jsonable(row: dict) -> dict:
    return {k: (v.isoformat() if isinstance(v, datetime) else v) for k, v in row.items()}


def latest_per_key(rows: list[dict], spec: TableSpec) -> list[dict]:
    best: dict = {}
    for r in rows:
        k = r[spec.key]
        if k not in best or r[spec.ts_field] >= best[k][spec.ts_field]:
            best[k] = r
    return list(best.values())


class MemorySink:
    def __init__(self, fail_times: int = 0):
        self.tables: dict[str, dict] = {}
        self.fail_times = fail_times
        self.merges = 0

    def merge(self, spec: TableSpec, rows: list[dict]) -> int:
        if self.fail_times > 0:
            self.fail_times -= 1
            raise RuntimeError("sink unavailable")
        t = self.tables.setdefault(spec.name, {})
        for r in latest_per_key(rows, spec):
            old = t.get(r[spec.key])
            if old is None or r[spec.ts_field] >= old[spec.ts_field]:
                t[r[spec.key]] = dict(r)
        self.merges += 1
        return len(rows)

    def rows(self, name: str) -> dict:
        return self.tables.get(name, {})


class BigQuerySink:
    """Needs a project and either AE_BQ_ACCESS_TOKEN (gcloud auth print-access-token) or default credentials."""

    def __init__(self, project: str, dataset: str, token: str | None = None):
        from google.cloud import bigquery
        from google.oauth2.credentials import Credentials
        self.bq = bigquery
        token = token or os.environ.get("AE_BQ_ACCESS_TOKEN")
        self.client = bigquery.Client(project=project, credentials=Credentials(token) if token else None)
        self.project, self.dataset = project, dataset
        self.client.create_dataset(bigquery.Dataset(f"{project}.{dataset}"), exists_ok=True)
        self._ready: set[str] = set()

    def fq(self, name: str) -> str:
        return f"`{self.project}.{self.dataset}.{name}`"

    def ensure(self, spec: TableSpec, suffix: str = "") -> None:
        name = spec.name + suffix
        if name in self._ready:
            return
        bq = self.bq
        table = bq.Table(f"{self.project}.{self.dataset}.{name}", schema=[bq.SchemaField(c, t) for c, t in spec.columns])
        table.time_partitioning = bq.TimePartitioning(type_=bq.TimePartitioningType.DAY, field=spec.ts_field)
        if spec.cluster:
            table.clustering_fields = spec.cluster
        self.client.create_table(table, exists_ok=True)
        self._ready.add(name)

    def merge(self, spec: TableSpec, rows: list[dict]) -> int:
        if not rows:
            return 0
        bq = self.bq
        self.ensure(spec)
        rows = latest_per_key(rows, spec)
        stg = f"{spec.name}_stg_{uuid.uuid4().hex[:8]}"
        stg_table = bq.Table(f"{self.project}.{self.dataset}.{stg}", schema=[bq.SchemaField(c, t) for c, t in spec.columns])
        self.client.create_table(stg_table)
        try:
            cfg = bq.LoadJobConfig(schema=stg_table.schema, source_format=bq.SourceFormat.NEWLINE_DELIMITED_JSON, write_disposition="WRITE_TRUNCATE")
            self.client.load_table_from_json([_jsonable(r) for r in rows], stg_table, job_config=cfg).result()
            cols = [c for c, _ in spec.columns]
            sets = ", ".join(f"T.{c} = S.{c}" for c in cols)
            sql = (f"MERGE {self.fq(spec.name)} T USING {self.fq(stg)} S ON T.{spec.key} = S.{spec.key} "
                   f"WHEN MATCHED AND S.{spec.ts_field} >= T.{spec.ts_field} THEN UPDATE SET {sets} WHEN NOT MATCHED THEN INSERT ROW")
            self.client.query(sql).result()
        finally:
            self.client.delete_table(stg_table, not_found_ok=True)
        return len(rows)

    def count(self, name: str) -> int:
        return list(self.client.query(f"select count(*) c from {self.fq(name)}").result())[0].c

    def drop(self, name: str) -> None:
        self.client.delete_table(f"{self.project}.{self.dataset}.{name}", not_found_ok=True)
        self._ready.discard(name)
