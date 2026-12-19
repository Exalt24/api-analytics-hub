"""Shared pieces for the logistics slice: the Postgres connection, the schema and the warehouse sinks.

The source database here is a local Postgres (LOGI_DSN, default port 5452). AlloyDB speaks the Postgres wire protocol and SQL, so the same
loader code reads from either; nothing here talks to a real AlloyDB cluster.
"""
from __future__ import annotations

import os
from datetime import datetime, timezone

import psycopg2

DSN = os.environ.get("LOGI_DSN", "postgresql://postgres:pw@localhost:5452/logi")

SCHEMA_SQL = """
create schema if not exists logi;
create table if not exists logi.shipments (
  shipment_id text primary key, tenant_id text not null, carrier text not null, status text not null,
  origin text not null, destination text not null, created_at timestamptz not null, updated_at timestamptz not null);
create table if not exists logi.inventory_movements (
  movement_id text primary key, tenant_id text not null, sku text not null, warehouse text not null, qty integer not null,
  reason text not null check (reason in ('receipt','pick','adjustment','return')), shipment_id text,
  moved_at timestamptz not null, updated_at timestamptz not null);
create table if not exists logi.wms_snapshot (
  tenant_id text not null, sku text not null, warehouse text not null, on_hand integer not null, snapshot_at timestamptz not null,
  primary key (tenant_id, sku, warehouse));
create table if not exists logi.raw_3pl_events (
  delivery_id text primary key, tenant_id text not null, event_type text not null, payload jsonb not null, received_at timestamptz not null default now());
create table if not exists logi.pipeline_runs (
  run_id bigserial primary key, pipeline text not null, status text not null check (status in ('ok','failed')),
  rows_loaded integer not null default 0, started_at timestamptz not null default now(), finished_at timestamptz, error text);
create table if not exists logi.load_state (
  pipeline text primary key, watermark_ts timestamptz, watermark_id text);
create table if not exists logi.alert_state (
  alert_key text primary key, last_sent_at timestamptz not null);

create or replace view logi.mart_inventory_reconciliation as
with ledger as (
  select tenant_id, sku, warehouse, sum(qty)::int as ledger_on_hand from logi.inventory_movements group by 1, 2, 3)
select coalesce(l.tenant_id, w.tenant_id) as tenant_id, coalesce(l.sku, w.sku) as sku, coalesce(l.warehouse, w.warehouse) as warehouse,
       l.ledger_on_hand, w.on_hand as wms_on_hand, coalesce(l.ledger_on_hand, 0) - coalesce(w.on_hand, 0) as variance,
       case when w.on_hand is null then 'missing_in_wms' when l.ledger_on_hand is null then 'missing_in_ledger'
            when l.ledger_on_hand = w.on_hand then 'match' else 'variance' end as status
from ledger l full join logi.wms_snapshot w using (tenant_id, sku, warehouse);

create or replace view logi.mart_shipment_cycle as
select tenant_id, carrier, count(*) as shipments, count(*) filter (where status = 'delivered') as delivered,
       round(avg(extract(epoch from (updated_at - created_at)) / 3600) filter (where status = 'delivered')::numeric, 1) as avg_hours_to_deliver
from logi.shipments group by 1, 2;
"""


def connect(dsn: str | None = None):
    conn = psycopg2.connect(dsn or DSN)
    conn.autocommit = False
    return conn


def init_schema(conn) -> None:
    with conn.cursor() as cur:
        cur.execute(SCHEMA_SQL)
    conn.commit()


def reset(conn) -> None:
    with conn.cursor() as cur:
        cur.execute("drop schema if exists logi cascade")
    conn.commit()
    init_schema(conn)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)
