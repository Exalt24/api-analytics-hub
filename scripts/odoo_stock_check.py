"""Read warehouses, locations and on-hand stock from a real Odoo 19 server through the JSON-2 API and compare them with what the script wrote.

    ODOO_BASE_URL=http://127.0.0.1:18069 ODOO_DATABASE=proof ODOO_API_KEY=... python scripts/odoo_stock_check.py [--no-seed]

`--no-seed` reads without writing, so a change made in Odoo behind the script's back (a quantity edited by hand) is what the checks see.

The server is the Community image in Docker with the Inventory app installed (`-i sale_management,stock`; the steps are in docs/COMMERCE_ERP_SOURCES.md, section
Odoo Inventory). The script writes its own data through the same API: a second warehouse, three storable products and a counted quantity for each product in
each warehouse (an inventory adjustment, which Odoo books as a stock move from the virtual inventory location). It then reads the stock back three ways and
requires them to agree with the plan: the quants (one row per product and location), the product's `qty_available` asked once per warehouse, and the stock
moves the adjustments created. It prints one line per check and exits 1 on any difference. It needs a throwaway database: it creates records.
"""
from __future__ import annotations

import json
import os
import sys

import httpx

# product name -> {warehouse code: counted quantity}; the main warehouse keeps Odoo's default code, the second one is made here
PLAN = {
    "Stock proof widget": {"MAIN": 40, "W2": 15},
    "Stock proof gadget": {"MAIN": 7, "W2": 0},
    "Stock proof sprocket": {"MAIN": 0, "W2": 120},
}
SECOND = {"name": "Stock proof second warehouse", "code": "W2"}


def rpc(http: httpx.Client, model: str, method: str, body: dict):
    r = http.post("/json/2/%s/%s" % (model, method), content=json.dumps(body).encode())
    if r.status_code != 200:
        detail = r.json().get("message", "")[:200] if r.headers.get("content-type", "").startswith("application/json") else "html"
        raise SystemExit("%s.%s answered HTTP %d (%s)" % (model, method, r.status_code, detail))
    return r.json()


def warehouses(http: httpx.Client) -> dict[str, dict]:
    rows = rpc(http, "stock.warehouse", "search_read", {"domain": [], "fields": ["name", "code", "lot_stock_id"]})
    return {row["code"]: row for row in rows}


def locations(http: httpx.Client) -> dict[str, int]:
    """Plan name (MAIN or W2) to the id of that warehouse's stock location."""
    have = warehouses(http)
    main = next(code for code in have if code != SECOND["code"])
    codes = {main: "MAIN", SECOND["code"]: "W2"}
    return {codes[c]: have[c]["lot_stock_id"][0] for c in have if c in codes}


def seed(http: httpx.Client) -> dict[str, int]:
    if SECOND["code"] not in warehouses(http):
        rpc(http, "stock.warehouse", "create", {"vals_list": [SECOND]})
    stock_location = locations(http)

    products: dict[str, int] = {}
    for name in PLAN:
        found = rpc(http, "product.product", "search", {"domain": [["name", "=", name]]})
        products[name] = found[0] if found else rpc(
            http, "product.product", "create", {"vals_list": [{"name": name, "type": "consu", "is_storable": True}]})[0]

    # a counted quantity per product and location, applied as an inventory adjustment
    ctx = {"inventory_mode": True}
    for name, per in PLAN.items():
        for wh, qty in per.items():
            quant = rpc(http, "stock.quant", "create", {"context": ctx, "vals_list": [
                {"product_id": products[name], "location_id": stock_location[wh], "inventory_quantity": qty}]})
            rpc(http, "stock.quant", "action_apply_inventory", {"context": ctx, "ids": quant})
    return stock_location


def main() -> int:
    base, key, database = os.environ.get("ODOO_BASE_URL", ""), os.environ.get("ODOO_API_KEY", ""), os.environ.get("ODOO_DATABASE") or None
    if not base or not key:
        print("set ODOO_BASE_URL and ODOO_API_KEY (and ODOO_DATABASE)")
        return 2
    headers = {"Authorization": "bearer " + key, "Content-Type": "application/json; charset=utf-8", "User-Agent": "odoo_stock_check"}
    if database:
        headers["X-Odoo-Database"] = database
    failures = 0

    def check(label: str, ok: bool, detail: str = "") -> None:
        nonlocal failures
        failures += 0 if ok else 1
        print("%s | %s%s" % ("OK  " if ok else "FAIL", label, ("  [" + detail + "]") if detail and not ok else ""))

    with httpx.Client(base_url=base, headers=headers, timeout=180) as http:
        stock_location = locations(http) if "--no-seed" in sys.argv else seed(http)
        have = warehouses(http)
        print("warehouses: " + ", ".join("%s (%s)" % (w["name"], w["code"]) for w in have.values()))
        check("two warehouses, each with its own stock location", len(have) >= 2 and len(set(stock_location.values())) == 2)

        # 1. the quants: one row per product and location
        names = list(PLAN)
        quants = rpc(http, "stock.quant", "search_read", {
            "domain": [["product_id.name", "in", names], ["location_id.usage", "=", "internal"]],
            "fields": ["product_id", "location_id", "quantity"]})
        by_loc = {loc: wh for wh, loc in stock_location.items()}
        got: dict[tuple[str, str], float] = {}
        for q in quants:
            wh = by_loc.get(q["location_id"][0])
            if wh:
                got[(q["product_id"][1], wh)] = got.get((q["product_id"][1], wh), 0) + q["quantity"]
        for name, per in PLAN.items():
            for wh, qty in per.items():
                check("quant %s in %s is %d" % (name, wh, qty), got.get((name, wh), 0) == qty, "read %s" % got.get((name, wh), 0))

        # 2. the same stock asked a different way: qty_available for one warehouse at a time
        for wh, loc in stock_location.items():
            wh_id = next(w["id"] for w in have.values() if w["lot_stock_id"][0] == loc)
            rows = rpc(http, "product.product", "search_read", {
                "domain": [["name", "in", names]], "fields": ["name", "qty_available"], "context": {"warehouse_id": wh_id}})
            seen = {r["name"]: r["qty_available"] for r in rows}
            ok = all(seen.get(name, None) == per.get(wh, 0) for name, per in PLAN.items())
            check("qty_available per warehouse %s agrees with the plan" % wh, ok, str(seen))

        # 3. the stock moves the adjustments made: done, from the inventory adjustment location into the stock location
        # (a second run, or a run after a hand edit, adds moves in and out, so the test is moves in minus moves out)
        moves = rpc(http, "stock.move", "search_read", {
            "domain": [["product_id.name", "in", names], ["state", "=", "done"],
                       "|", ["location_dest_id", "in", list(stock_location.values())], ["location_id", "in", list(stock_location.values())]],
            "fields": ["product_id", "location_id", "location_dest_id", "quantity"]})
        moved: dict[tuple[str, str], float] = {}
        for m in moves:
            name = m["product_id"][1]
            if m["location_dest_id"][0] in by_loc:
                key = (name, by_loc[m["location_dest_id"][0]])
                moved[key] = moved.get(key, 0) + m["quantity"]
            if m["location_id"][0] in by_loc:
                key = (name, by_loc[m["location_id"][0]])
                moved[key] = moved.get(key, 0) - m["quantity"]
        for name, per in PLAN.items():
            for wh, qty in per.items():
                if qty:
                    check("moves into %s for %s net to %d" % (wh, name, qty), moved.get((name, wh), 0) == qty, "read %s" % moved.get((name, wh), 0))

        # 4. a wrong key is refused, not read as empty stock
        bad = httpx.post(base + "/json/2/stock.warehouse/search_read", content=b'{"domain": []}',
                         headers={**headers, "Authorization": "bearer wrong"}, timeout=30)
        check("a wrong key is HTTP 401", bad.status_code == 401, str(bad.status_code))
    print("odoo stock check: %s" % ("PASS" if not failures else "FAIL (%d)" % failures))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
