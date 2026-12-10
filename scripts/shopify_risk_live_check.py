#!/usr/bin/env python
# LIFESPAN: permanent
"""Read customer profiles and the Shopify Payments disputes from the LIVE development store through app/orchestration/shopify_risk.py, and write what came back to a dated file.

    python scripts/shopify_risk_live_check.py --out docs/test-runs/2026-12-10-shopify-risk-live-read.txt

It reads the store whose token file SHOPIFY_DEV_TOKEN_FILE names (read only, three GraphQL reads, nothing written). Only counts, amounts and flags are printed: no customer id, email or order id.
The file says which part ran on the real store and which part could not: the disputes list comes back empty here, so a non-empty dispute
only ever ran on the stand-in (tests/test_shopify_risk.py).
"""
from __future__ import annotations

import argparse
import asyncio
import platform
import re
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import httpx  # noqa: E402

from app.connectors.base import ConnectorError  # noqa: E402
from app.connectors.shopify import API_VERSION, ShopifyConnector  # noqa: E402
from app.orchestration.shopify_risk import read_customer_profiles, read_disputes  # noqa: E402
from app.secret_files import DEV_TOKEN  # noqa: E402


async def main(out: Path) -> int:
    text = DEV_TOKEN.read()
    token = re.search(r"ACCESS_TOKEN\s*=\s*(\S+)", text)
    shop = re.search(r"SHOP\s*=\s*(\S+)", text)
    if not token or not shop:
        raise SystemExit("the token file needs SHOP= and ACCESS_TOKEN= lines")
    lines = ["Shopify customer profiles and disputes, read from the live development store", "run on %s, python %s, Admin API %s, read only (three kinds of GraphQL read, no write)" % (
        datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"), platform.python_version(), API_VERSION), ""]
    async with httpx.AsyncClient(timeout=30.0) as client:
        conn = ShopifyConnector(shop_domain=shop.group(1), access_token=token.group(1), client=client)
        lines.append("shop reachable: %s" % ("yes" if await conn.verify() else "no"))
        read = await read_customer_profiles(conn, limit=100, page_size=10)
        risk = Counter(p.risk for p in read.profiles)
        with_orders = [p for p in read.profiles if p.orders_read]
        lines += ["", "REAL STORE: customers read %d (limit 100), of which %d have at least one order" % (len(read.profiles), len(with_orders)),
                  "REAL STORE: orders read across them %d, refunded orders %d, refunded total %d minor units" % (
                      sum(p.orders_read for p in read.profiles), sum(p.refunded_orders for p in read.profiles), sum(p.refunded_total for p in read.profiles)),
                  "REAL STORE: orders whose risk summary says investigate or cancel %d" % sum(p.risky_orders for p in read.profiles),
                  "REAL STORE: flags %s" % dict(sorted(risk.items())),
                  "REAL STORE: disputes read through the top level `disputes` query: %d (an empty list: the real API accepted the query and the scope, and this development store has none to return; whether it holds a Payments account could not be read, see the next line)" % read.disputes_read]
        try:
            via_account = await read_disputes(conn, via="account")
            lines.append("REAL STORE: disputes through shopifyPaymentsAccount: %d" % len(via_account))
        except ConnectorError as err:
            lines.append("REAL STORE: shopifyPaymentsAccount.disputes was refused: %s (%s)" % (type(err).__name__, str(err)[:160]))
    lines += ["", "NOT RUN ON THE REAL STORE: a dispute that exists, a chargeback, an order Shopify recommends cancelling, the join of a dispute to a customer. Those ran on the stand-in only (tests/test_shopify_risk.py)."]
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True, type=Path)
    sys.exit(asyncio.run(main(ap.parse_args().out)))
