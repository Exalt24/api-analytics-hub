"""Invented warehouse and carrier data for the logistics slice: shipments, inventory movements and a WMS snapshot with planted count variances.

Every row is generated from a seed; nothing here comes from a real carrier, warehouse or customer.

    python analytics-engineering/logistics/generate.py --shipments 400 --variances 6
"""
from __future__ import annotations

import argparse
import random
from datetime import datetime, timedelta, timezone

from common import connect, init_schema

TENANTS = ["acme", "borealis", "cedar"]
CARRIERS = ["fastlane", "oceanic", "skyhop"]
WAREHOUSES = ["WH-CEB", "WH-MNL"]
SKUS = [f"SKU-{i:03d}" for i in range(1, 21)]
STATUSES = ["label_created", "in_transit", "out_for_delivery", "delivered"]


def build(shipments: int, variances: int, seed: int = 7, now: datetime | None = None):
    rng = random.Random(seed)
    now = now or datetime.now(timezone.utc)
    ship_rows, moves = [], []
    for t in TENANTS:
        for wh in WAREHOUSES:
            for sku in SKUS:
                moves.append((f"rcpt-{t}-{wh}-{sku}", t, sku, wh, rng.randint(200, 400), "receipt", None, now - timedelta(days=30), now - timedelta(days=30)))
    for i in range(shipments):
        t, c = rng.choice(TENANTS), rng.choice(CARRIERS)
        created = now - timedelta(hours=rng.randint(2, 24 * 20))
        status = rng.choice(STATUSES)
        updated = created + timedelta(hours=rng.randint(1, 96)) if status == "delivered" else created + timedelta(hours=rng.randint(0, 6))
        sid = f"shp-{i:05d}"
        ship_rows.append((sid, t, c, status, rng.choice(WAREHOUSES), f"city-{rng.randint(1, 40)}", created, min(updated, now)))
        for _ in range(rng.randint(1, 3)):
            sku, wh = rng.choice(SKUS), rng.choice(WAREHOUSES)
            moves.append((f"pick-{sid}-{sku}-{wh}", t, sku, wh, -rng.randint(1, 5), "pick", sid, created, created))
    seen, uniq = set(), []
    for m in moves:  # a shipment may draw the same sku twice from one warehouse; keep one movement per id
        if m[0] not in seen:
            seen.add(m[0])
            uniq.append(m)
    ledger: dict[tuple, int] = {}
    for m in uniq:
        ledger[(m[1], m[2], m[3])] = ledger.get((m[1], m[2], m[3]), 0) + m[4]
    keys = sorted(ledger)
    wrong = set(rng.sample(keys, variances))
    snap = [(t, sku, wh, ledger[(t, sku, wh)] + (rng.choice([-7, -3, 4, 9]) if (t, sku, wh) in wrong else 0), now) for (t, sku, wh) in keys]
    return ship_rows, uniq, snap, wrong


def load(conn, shipments: int, variances: int, seed: int = 7):
    ship, moves, snap, wrong = build(shipments, variances, seed)
    with conn.cursor() as cur:
        cur.executemany("insert into logi.shipments values (%s,%s,%s,%s,%s,%s,%s,%s) on conflict do nothing", ship)
        cur.executemany("insert into logi.inventory_movements values (%s,%s,%s,%s,%s,%s,%s,%s,%s) on conflict do nothing", moves)
        cur.executemany("insert into logi.wms_snapshot values (%s,%s,%s,%s,%s) on conflict (tenant_id, sku, warehouse) do update set on_hand = excluded.on_hand, snapshot_at = excluded.snapshot_at", snap)
    conn.commit()
    return len(ship), len(moves), len(snap), wrong


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--shipments", type=int, default=400)
    ap.add_argument("--variances", type=int, default=6)
    a = ap.parse_args()
    c = connect()
    init_schema(c)
    print(load(c, a.shipments, a.variances)[:3])
