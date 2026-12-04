"""Run the Odoo connector against a real Odoo 19 server and compare it with what Odoo itself reports.

    ODOO_BASE_URL=http://127.0.0.1:18069 ODOO_DATABASE=proof ODOO_API_KEY=... python scripts/odoo_live_check.py

The server is the Community image in Docker with demo data off (the steps are in docs/COMMERCE_ERP_SOURCES.md, section Odoo). The script writes its own
test data through the same JSON-2 API: one partner, one product and eight sales orders on three days in October 2026 in different states (confirmed, locked, quotation, cancelled), dates set with a
write after the confirmation (a confirmation stamps the order with the time it happens). It then reads every order back with `read`, works out the expected
daily counts and totals from Odoo's own `amount_total`, and runs the connector over the window twice: once with the real page size and once with a page size of
two, so the paging runs against a real server. It prints one line per check and exits 1 on any difference. It needs a throwaway database: it creates records.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.connectors import odoo as odoo_module  # noqa: E402
from app.connectors.odoo import OdooConnector  # noqa: E402

START, END = date(2026, 10, 1), date(2026, 10, 4)
# (date_order, quantity, unit price, final state wanted)
PLAN = [("2026-10-01 00:00:00", 3, "10.10", "sale"), ("2026-10-01 23:59:59", 1, "0.10", "sale"), ("2026-10-02 08:30:00", 2, "250.00", "sale"),
        ("2026-10-02 09:00:00", 1, "999.00", "draft"), ("2026-10-02 10:00:00", 1, "999.00", "cancel"), ("2026-10-03 12:00:00", 4, "19.99", "locked"),
        ("2026-09-30 23:59:59", 1, "5.00", "sale"), ("2026-10-04 00:00:00", 1, "5.00", "sale")]


def rpc(http: httpx.Client, model: str, method: str, body: dict):
    r = http.post("/json/2/%s/%s" % (model, method), content=json.dumps(body).encode())
    if r.status_code != 200:
        raise SystemExit("%s.%s answered HTTP %d (%s)" % (model, method, r.status_code, (r.json().get("name") if r.headers.get("content-type", "").startswith("application/json") else "html")))
    return r.json()


def seed(http: httpx.Client) -> list[int]:
    partner = rpc(http, "res.partner", "create", {"vals_list": [{"name": "Connector proof customer"}]})[0]
    product = rpc(http, "product.product", "create", {"vals_list": [{"name": "Connector proof widget", "list_price": 1, "type": "consu"}]})[0]
    ids = []
    for placed, qty, price, state in PLAN:
        line = [0, 0, {"product_id": product, "product_uom_qty": qty, "price_unit": float(price)}]
        oid = rpc(http, "sale.order", "create", {"vals_list": [{"partner_id": partner, "order_line": [line]}]})[0]
        if state in ("sale", "locked", "cancel"):
            rpc(http, "sale.order", "action_confirm", {"ids": [oid]})
        if state == "locked":                      # Odoo 19 has no `done` state: a locked order stays in `sale` with `locked` true
            rpc(http, "sale.order", "action_lock", {"ids": [oid]})
        if state == "cancel":
            rpc(http, "sale.order", "action_cancel", {"ids": [oid]})
        rpc(http, "sale.order", "write", {"ids": [oid], "vals": {"date_order": placed}})
        ids.append(oid)
    return ids


def expected(http: httpx.Client) -> tuple[dict, dict, str]:
    """Odoo's own figures for EVERY order in the database, read one by one with `read` after a bare `search`, so the connector's domain is not what decides the answer."""
    ids = rpc(http, "sale.order", "search", {"domain": []})
    rows = rpc(http, "sale.order", "read", {"ids": ids, "fields": ["date_order", "state", "amount_total", "currency_id"]})
    count: dict[date, int] = {}
    amount: dict[date, int] = {}
    currency = ""
    for row in rows:
        day = date.fromisoformat(row["date_order"][:10])
        if row["state"] not in ("sale", "done") or not START <= day < END:
            continue
        currency = row["currency_id"][1]
        count[day] = count.get(day, 0) + 1
        amount[day] = amount.get(day, 0) + int((Decimal(str(row["amount_total"])) * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))
    return count, amount, currency


async def run_connector(base: str, key: str, database: str | None):
    conn = OdooConnector(base_url=base, api_key=key, database=database)
    label = await conn.verify()
    pages = [page async for page in conn.fetch(window_start=START, window_end=END)]
    await conn.aclose()
    return label, pages


def main() -> int:
    base, key, database = os.environ.get("ODOO_BASE_URL", ""), os.environ.get("ODOO_API_KEY", ""), os.environ.get("ODOO_DATABASE") or None
    if not base or not key:
        print("set ODOO_BASE_URL and ODOO_API_KEY (and ODOO_DATABASE)")
        return 2
    headers = {"Authorization": "bearer " + key, "Content-Type": "application/json; charset=utf-8", "User-Agent": "odoo_live_check"}
    if database:
        headers["X-Odoo-Database"] = database
    failures = 0
    with httpx.Client(base_url=base, headers=headers, timeout=120) as http:
        ids = seed(http)
        count, amount, currency = expected(http)
        print("seeded %d orders; Odoo's own figures for the whole database: %s" % (len(ids), {str(d): (count[d], amount[d]) for d in sorted(count)}))
        for page_size in (odoo_module.PAGE_SIZE, 2):
            odoo_module.PAGE_SIZE = page_size
            label, pages = asyncio.run(run_connector(base, key, database))
            got = {(p.metric_key, p.observed_on): p for page in pages for p in page.points}
            ok = True
            day = START
            while day < END:
                ok &= got[("odoo_orders", day)].value_numeric == count.get(day, 0)
                ok &= got[("odoo_order_amount", day)].value_numeric == amount.get(day, 0) and got[("odoo_order_amount", day)].currency == currency
                day += timedelta(days=1)
            calls = sum(page.api_calls for page in pages)
            print("%s | page size %d | api calls %d | %s" % ("OK  " if ok else "FAIL", page_size, calls, label))
            failures += 0 if ok else 1
        odoo_module.PAGE_SIZE = 1000
        bad = OdooConnector(base_url=base, api_key="not-a-real-key", database=database)
        try:
            asyncio.run(bad.verify())
            print("FAIL | a wrong key was accepted")
            failures += 1
        except Exception as exc:  # noqa: BLE001 - the type is the check
            print("OK   | a wrong key is %s" % type(exc).__name__)
    print("odoo live check: %s" % ("PASS" if not failures else "%d FAILED" % failures))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
