"""Checks a GoAffPro sales export against the Shopify orders it pays commission on, and writes a review list. It pays and changes nothing.

    python -m app.affiliate.reconcile fetch --shop my-store.myshopify.com --since 2026-12-01 --out orders.json     # token as below
    python -m app.affiliate.reconcile check --sales goaffpro_sales.csv --orders orders.json --rate 15 \
        --coupon CREATOR10=sample.creator@example.com --out review.csv

The expected commission is the rate times the order's subtotal after discounts (no shipping, no tax), rounded to cents.

HOLD kinds keep a sale out of the payout total; REVIEW kinds are listed but still counted:
  hold    missing order      the sale names an order Shopify did not return
  hold    cancelled, not paid, refunded
  hold    wrong commission   differs from rate times subtotal by more than a cent
  hold    wrong code         the export's discount code is not on the order
  hold    self referral      the buyer's email is the affiliate's own
  hold    duplicate          one order appears twice in the export (every copy is held)
  review  coupon only        attributed by the code alone, with no tracked link: check the code was not posted on a coupon site
  review  not attributed     an order used a creator's code and the export has no sale for it
  review  test order

It stops, writing nothing, on a missing column, an unreadable amount or a sale with no Shopify order id.
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import json
import os
import time
import sys
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path

import httpx

from app.connectors import env_access, shopify_access
from app.connectors.base import ConnectorError

API_VERSION = "2026-07"
CENT = Decimal("0.01")
REQUIRED = ("Order Number", "Affiliate Email", "Affiliate Commission", "Discount codes", "Conversion Source", "Shopify Order ID")
REVIEW_HEADER = ("action", "kind", "order", "affiliate", "expected", "goaffpro", "approve")
PAID = frozenset({"PAID"})

ORDERS_QUERY = """
query AffiliateOrders($after: String, $q: String!) {
  orders(first: 100, after: $after, query: $q, sortKey: CREATED_AT) {
    pageInfo { hasNextPage endCursor }
    nodes {
      legacyResourceId name email test cancelledAt displayFinancialStatus discountCodes
      subtotalPriceSet { shopMoney { amount } }
      totalRefundedSet { shopMoney { amount } }
    }
  }
}
"""


class Unreadable(ValueError):
    """The input cannot be read for certain, so no review list is written."""


@dataclass(frozen=True)
class Item:
    action: str
    kind: str
    order: str
    affiliate: str
    expected: str = ""
    goaffpro: str = ""


def money(text, where: str) -> Decimal:
    try:
        value = Decimal(str(text).strip())
    except InvalidOperation:
        raise Unreadable("%s: %r is not an amount" % (where, text)) from None
    if not value.is_finite() or value < 0:
        raise Unreadable("%s: %r is not an amount" % (where, text))
    return value


def cents(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def read_sales(path: Path) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        missing = [name for name in REQUIRED if name not in (reader.fieldnames or [])]
        if missing:
            raise Unreadable("the sales export is missing the column(s): %s" % ", ".join(missing))
        rows = [{key: (value or "").strip() for key, value in row.items() if key} for row in reader]
    kept = [(number, row) for number, row in enumerate(rows, start=2) if any(row.values())]  # cells cleared in a spreadsheet leave a row of commas
    for number, row in kept:
        if not row["Shopify Order ID"]:
            raise Unreadable("sales line %d has no Shopify order id" % number)
    return [row for _, row in kept]


def _codes(text: str) -> set[str]:
    return {code.strip().upper() for code in text.split(",") if code.strip()}


def check(sales: list[dict], orders: list[dict], *, rate: Decimal, coupons: dict[str, str]) -> tuple[list[Item], dict[str, Decimal]]:
    """The review items, and per affiliate email the commission of the sales with nothing held against them."""
    if not Decimal(0) < rate <= Decimal(100):
        raise Unreadable("the rate is a percentage above 0 and at most 100")
    by_id = {str(order["legacyResourceId"]): order for order in orders}
    seen: dict[str, int] = {}
    for row in sales:
        seen[row["Shopify Order ID"]] = seen.get(row["Shopify Order ID"], 0) + 1
    items: list[Item] = []
    payable: dict[str, Decimal] = {}
    for row in sales:
        affiliate = row["Affiliate Email"].lower()
        paid_as = cents(money(row["Affiliate Commission"], "order %s commission" % row["Order Number"]))
        order = by_id.get(row["Shopify Order ID"])
        holds: list[tuple[str, str, str]] = []
        if seen[row["Shopify Order ID"]] > 1:
            holds.append(("duplicate", "", str(paid_as)))
        if order is None:
            holds.append(("missing order", "", str(paid_as)))
        else:
            subtotal = money(order["subtotalPriceSet"]["shopMoney"]["amount"], "order %s subtotal" % order["name"])
            expected = cents(subtotal * rate / 100)
            if order.get("cancelledAt"):
                holds.append(("cancelled", "", str(paid_as)))
            if money(order["totalRefundedSet"]["shopMoney"]["amount"], "order %s refunds" % order["name"]) > 0:
                holds.append(("refunded", str(expected), str(paid_as)))
            elif order.get("displayFinancialStatus") not in PAID:
                holds.append(("not paid", "", str(paid_as)))
            if abs(expected - paid_as) > CENT:
                holds.append(("wrong commission", str(expected), str(paid_as)))
            on_order = {code.upper() for code in order.get("discountCodes") or []}
            if _codes(row["Discount codes"]) - on_order:
                holds.append(("wrong code", ",".join(sorted(on_order)), row["Discount codes"]))
            if (order.get("email") or "").strip().lower() == affiliate:
                holds.append(("self referral", "", str(paid_as)))
            if order.get("test"):
                items.append(Item("review", "test order", row["Order Number"], affiliate, str(expected), str(paid_as)))
        if row["Conversion Source"].lower() == "coupon-code":
            items.append(Item("review", "coupon only", row["Order Number"], affiliate, goaffpro=row["Discount codes"]))
        items.extend(Item("hold", kind, row["Order Number"], affiliate, a, b) for kind, a, b in holds)
        if not holds:
            payable[affiliate] = payable.get(affiliate, Decimal("0.00")) + paid_as
    wanted = {code.upper(): email.lower() for code, email in coupons.items()}
    for order in orders:
        if str(order["legacyResourceId"]) in seen or order.get("cancelledAt"):
            continue
        for code in order.get("discountCodes") or []:
            if code.upper() in wanted:
                items.append(Item("review", "not attributed", order["name"], wanted[code.upper()], goaffpro=code))
    return items, payable


def _safe(cell: str) -> str:
    """Affiliate fields are someone else's text: keep a spreadsheet from running them as a formula."""
    return "'" + cell if cell[:1] in ("=", "+", "-", "@", "\t", "\r") else cell


def write_review(items: list[Item], path: Path) -> None:
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(REVIEW_HEADER)
        for item in items:
            writer.writerow([_safe(c) for c in (item.action, item.kind, item.order, item.affiliate, item.expected, item.goaffpro)] + [""])


#: How many times in a row one page is waited for before the run gives up.
THROTTLE_WAITS = 10


def _throttled(response: httpx.Response) -> float | None:
    """The seconds to wait when Shopify refused for the query budget, or None when it did not."""
    if response.status_code == 429:
        after = response.headers.get("Retry-After", "")
        return min(float(after), 30.0) if after.replace(".", "", 1).isdigit() else 2.0
    if response.status_code != 200:
        return None
    body = response.json()
    if not any((e.get("extensions") or {}).get("code") == "THROTTLED" for e in body.get("errors") or []):
        return None
    cost = (body.get("extensions") or {}).get("cost") or {}
    status = cost.get("throttleStatus") or {}
    short = float(cost.get("requestedQueryCost", 0)) - float(status.get("currentlyAvailable", 0))
    return min(max(short / max(float(status.get("restoreRate", 50)), 1.0), 1.0), 30.0)


def fetch_orders(shop: str, token: str, since: str, client: httpx.Client) -> list[dict]:
    url = "https://%s/admin/api/%s/graphql.json" % (shop, API_VERSION)
    orders: list[dict] = []
    after = None
    waits = 0
    while True:
        response = client.post(url, headers={"X-Shopify-Access-Token": token},
                               json={"query": ORDERS_QUERY, "variables": {"after": after, "q": "created_at:>=%s status:any" % since}})
        # a busy store answers that the budget for queries is spent: it refills by the second, and the pages already read are kept meanwhile
        wait = _throttled(response)
        if wait is not None and waits < THROTTLE_WAITS:
            waits += 1
            time.sleep(wait)
            continue
        response.raise_for_status()
        body = response.json()
        if body.get("errors"):
            raise Unreadable("Shopify refused the query: %s" % body["errors"][0].get("message"))
        page = body["data"]["orders"]
        orders.extend(page["nodes"])
        if not page["pageInfo"]["hasNextPage"]:
            return orders
        after = page["pageInfo"]["endCursor"]
        waits = 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check a GoAffPro sales export against Shopify orders.")
    commands = parser.add_subparsers(dest="command", required=True)
    pull = commands.add_parser(
        "fetch", help="save the Shopify orders since a date (SHOPIFY_CLIENT_ID and SHOPIFY_CLIENT_SECRET, SHOPIFY_TOKEN_FILE, or SHOPIFY_ACCESS_TOKEN)")
    pull.add_argument("--shop", required=True)
    pull.add_argument("--since", required=True)
    pull.add_argument("--out", required=True, type=Path)
    run = commands.add_parser("check", help="write the review list")
    run.add_argument("--sales", required=True, type=Path, help="GoAffPro sales export (CSV)")
    run.add_argument("--orders", required=True, type=Path, help="orders saved by fetch (JSON)")
    run.add_argument("--rate", required=True, help="commission percent, for example 15")
    run.add_argument("--coupon", action="append", default=[], metavar="CODE=EMAIL")
    run.add_argument("--out", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "fetch":
            renewing = shopify_access.from_env(args.shop)
            token = asyncio.run(renewing.access()) if renewing else os.environ.get("SHOPIFY_ACCESS_TOKEN")
            if not token:
                raise Unreadable("set SHOPIFY_ACCESS_TOKEN, or %s" % env_access.ways(shopify_access.SHOPIFY, "SHOPIFY"))
            with httpx.Client(timeout=30.0) as client:
                orders = fetch_orders(args.shop, token, args.since, client)
            args.out.write_text(json.dumps(orders, indent=1), encoding="utf-8")
            print("%d orders saved to %s" % (len(orders), args.out))
            return 0
        if args.out.resolve() in (args.sales.resolve(), args.orders.resolve()):
            raise Unreadable("--out must not be one of the input files")
        coupons = dict(pair.split("=", 1) for pair in args.coupon)
        items, payable = check(read_sales(args.sales), json.loads(args.orders.read_text(encoding="utf-8")),
                               rate=money(args.rate, "--rate"), coupons=coupons)
        write_review(items, args.out)
    except (Unreadable, ConnectorError, OSError, ValueError, KeyError, csv.Error, httpx.HTTPError) as error:
        print("Stopped, nothing written: %s" % error, file=sys.stderr)
        return 2
    for action in ("hold", "review"):
        print("%-7s %d" % (action, sum(1 for item in items if item.action == action)))
    for email, total in sorted(payable.items()):
        print("payable %s %s" % (email, total))
    print("review list: %s" % args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
