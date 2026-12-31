"""INVENTED stock, sales, suppliers and purchase orders for the demo tenant, so the Inventory page shows a plan.

Called by seed_demo.py. Everything goes through app/inventory, the same functions a real sync and a person's entries use: the figures are a fixed formula, the plan,
the labels, the shortages and the alerts are whatever those functions work out from them. Running it again leaves one set of data and one set of orders.
"""
from __future__ import annotations

from datetime import date, timedelta

import asyncpg

from app.inventory import alerts, order_store, store
from app.inventory.reader import LocationLevel, OrderLine, VariantStock

SALES_DAYS = 120
STOCK_DAYS = 60
BY = "demo seed"

#: sku, product, variant, unit cost and price in cents, units on a usual day, units on the shelf today, supplier, minimum order, pack size
CATALOGUE = (
    ("TEE-BLK-M", "Everyday Tee", "Black / M", 850, 2400, 9, 0, "Harbor Textiles", 48, 12),
    ("TEE-BLK-L", "Everyday Tee", "Black / L", 850, 2400, 6, 40, "Harbor Textiles", 48, 12),
    ("TEE-WHT-M", "Everyday Tee", "White / M", 850, 2400, 4, 260, "Harbor Textiles", 48, 12),
    ("HOOD-GRY-M", "Pullover Hoodie", "Grey / M", 2100, 5800, 3, 35, "Harbor Textiles", 24, 6),
    ("SOCK-3PK", "Crew Socks 3-pack", "Default Title", 400, 1400, 5, 410, "Harbor Textiles", 60, 12),
    ("CAP-NVY", "Twill Cap", "Navy", 600, 2200, 2, 30, "Pacific Goods", 60, 12),
    ("TOTE-NAT", "Canvas Tote", "Natural", 500, 1800, 2, 150, "Pacific Goods", 50, 10),
    ("BEAN-OLV", "Rib Beanie", "Olive", 550, 2000, 0, 90, "Pacific Goods", 50, 10),
)
SUPPLIERS = (("Harbor Textiles", 21, 4.0), ("Pacific Goods", 30, 5.0))
#: days since this variant ran out: no sales and nothing on the shelf from then on
OUT_FOR = {"TEE-BLK-M": 3}


def units_sold(sku: str, usual: int, days_ago: int) -> int:
    if days_ago <= OUT_FOR.get(sku, 0):
        return 0
    if usual == 0:
        return 1 if days_ago % 16 == 0 else 0  # the slow mover
    units = max(usual + (days_ago % 3) - 1, 0)
    if sku == "CAP-NVY" and days_ago <= 28:
        units *= 2  # the riser
    return units


def stock_history(sku: str, usual: int, on_hand: int) -> dict[int, int]:
    """Units on the shelf by days ago: today's figure, plus what sold since, with a delivery wherever that would pile up too high."""
    levels = {0: on_hand}
    ceiling = max(usual * 45, on_hand, 60)
    for days_ago in range(1, STOCK_DAYS + 1):
        level = levels[days_ago - 1] + units_sold(sku, usual, days_ago)
        levels[days_ago] = level - ceiling // 2 if level > ceiling else level
    return levels


def variant(n: int, row: tuple, available: int) -> VariantStock:
    sku, product, name, cost = row[:4]
    return VariantStock("gid://shopify/ProductVariant/%d" % n, "gid://shopify/InventoryItem/%d" % n, "gid://shopify/Product/%d" % n, product, name, sku, True, cost, "USD",
                        (LocationLevel("gid://shopify/Location/1", "Main", available, available, 0, 0),))


async def seed_inventory(conn: asyncpg.Connection, tenant_id: str, today: date) -> dict[str, int]:
    """Write the invented inventory for the tenant `conn` is scoped to (app.tenant_id already set), plan it, and return what the plan holds."""
    async with conn.transaction():
        now = [variant(n, row, row[6]) for n, row in enumerate(CATALOGUE, 1)]
        ids = await store.upsert_variants(conn, tenant_id, now)
        history = [stock_history(row[0], row[5], row[6]) for row in CATALOGUE]
        for days_ago in range(STOCK_DAYS, -1, -1):
            await store.save_snapshots(conn, tenant_id, today - timedelta(days=days_ago), [variant(n, row, history[n - 1][days_ago]) for n, row in enumerate(CATALOGUE, 1)], ids)

        lines = []
        for n, row in enumerate(CATALOGUE, 1):
            sku, price, usual = row[0], row[4], row[5]
            for days_ago in range(1, SALES_DAYS + 1):
                units = units_sold(sku, usual, days_ago)
                if units:
                    day = today - timedelta(days=days_ago)
                    lines.append(OrderLine("demo-order-%s-%d" % (day, n), "demo-line-%s-%d" % (day, n), now[n - 1].variant_gid, sku, day, units, units * price, "USD"))
        await store.replace_order_lines(conn, tenant_id, today - timedelta(days=SALES_DAYS), today, lines, ids)

        for name, lead, deviation in SUPPLIERS:
            await store.upsert_supplier(conn, tenant_id, name=name, lead_time_days=lead, lead_time_sd_days=deviation, note="sample data")
        for row in CATALOGUE:
            await store.assign_supplier(conn, row[0], row[7], moq=row[8], pack_size=row[9])
        if not await conn.fetchval("select count(*) from inventory_promo where entered_by = $1", BY):
            await store.add_promo(conn, tenant_id, ref=None, starts_on=today + timedelta(days=10), ends_on=today + timedelta(days=16), factor=1.3, entered_by=BY, note="sample data")
        await store.make_plan(conn, tenant_id, today)

        # one order already placed and one still a draft, so the order list shows both states
        if not await conn.fetchval("select count(*) from inventory_purchase_order"):
            placed = await order_store.create_from_plan(conn, "Harbor Textiles", BY)
            await order_store.move(conn, placed, "ordered", BY, on=today - timedelta(days=4), expected_on=today + timedelta(days=12))
            await store.make_plan(conn, tenant_id, today)
            await order_store.create_from_plan(conn, "Pacific Goods", BY)

        rows = await store.plan_lines(conn, today)
        await alerts.raise_alerts(conn, tenant_id, today, rows, await store.snapshot_series(conn, today))
        return {
            "variants": len(rows),
            "shortages": sum(1 for r in rows if r["shortage"]),
            "orders": await conn.fetchval("select count(*) from inventory_purchase_order"),
            "alerts": await conn.fetchval("select count(*) from inventory_alert"),
        }
