#!/usr/bin/env python
"""Create a business glossary of the metric definitions in OpenMetadata through its REST API, link each term to the mart tables and columns it describes, and read it all back.

    python analytics-engineering/openmetadata/glossary.py apply   --out analytics-engineering/runs/openmetadata_readback.json
    python analytics-engineering/openmetadata/glossary.py verify                      # reads back and exits 1 if a term, a link or a description is missing

OpenMetadata runs locally in Docker (docker-compose.yml here; the unchanged upstream file is docker-compose.upstream.yml). Sign-in uses the default admin account of that
local container (admin@open-metadata.org with its default password), which only exists inside it. Every call is a create-or-update (PUT), so running it twice changes nothing.
The terms are the same definitions the Cube model and the dbt descriptions state; the table links need the tables to exist in OpenMetadata, which ingest_warehouse.py does
by running OpenMetadata's own Postgres connector against the marts.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

BASE = os.environ.get("OM_URL", "http://127.0.0.1:8585") + "/api/v1"
USER = os.environ.get("OM_USER", "admin@open-metadata.org")
PASSWORD = os.environ.get("OM_PASSWORD", "admin")  # the default of the throwaway local container
GLOSSARY = "AnalyticsMetrics"
SERVICE = "ae_warehouse"
SCHEMA_FQN = f"{SERVICE}.warehouse.analytics"

# name (no spaces, it is part of the address), display name, definition, synonyms, related term names, links as (table, column or None)
TERMS = [
    ("OrderLine", "Order line", "One product on one order. The grain of fct_orders: an order with three products is three order lines.", [], ["Order"], [("fct_orders", None)]),
    ("Order", "Order", "One purchase by one customer, made of one or more order lines. Counted as distinct order ids, refunded orders included.", ["Purchase"], ["OrderLine"], []),
    ("GrossRevenue", "Gross revenue", "Quantity times the price paid, summed, in dollars (stored as integer cents), before any refund. The hub calls this gross_sales.",
     ["Gross sales"], ["NetRevenue", "Refunds"], [("fct_orders", "line_gross_cents")]),
    ("Refunds", "Refunds", "Money returned to customers. In the marts a refund is counted on the day of the ORDER it belongs to and spread over that order's lines in proportion to line value; "
     "the hub's own report counts it on the day it was paid out (see RefundTiming).", ["Returns"], ["GrossRevenue", "NetRevenue", "RefundTiming"], [("fct_orders", "allocated_refund_cents")]),
    ("NetRevenue", "Net revenue", "Gross revenue minus refunds. When a report says just revenue, this is what it means. The marts and the hub's report agree on the total and differ by month "
     "because of RefundTiming.", ["Net sales", "Revenue"], ["GrossRevenue", "Refunds"], [("fct_orders", "line_net_cents"), ("dim_product", "net_cents")]),
    ("RefundTiming", "Refund timing", "The reason mart refunds and net revenue differ from the hub's report month by month: the report books a refund when it was paid out, the marts book it on "
     "the order's day. Over the whole period the two are equal.", [], ["Refunds", "NetRevenue"], [("fct_orders", "order_date")]),
    ("NewCustomer", "New customer", "A customer on the day of their first ever order. True on every line of that first order (is_first_order_for_customer). Counting distinct customers "
     "who ordered in a month also counts returning ones; this does not.", ["First time customer"], ["ReturningOrder"], [("fct_orders", "is_first_order_for_customer")]),
    ("ReturningOrder", "Returning order", "Any order after the customer's first, that is an order whose lines have is_first_order_for_customer false.", [], ["NewCustomer"], [("fct_orders", "customer_order_number")]),
    ("AverageOrderValue", "Average order value", "Gross revenue divided by orders. Refunds are not taken off; average net order value is net revenue divided by orders.", ["AOV"], ["GrossRevenue", "Order"], []),
    ("RefundRate", "Refund rate", "Refunds divided by gross revenue, a ratio of two sums for the period asked about, never an average of daily rates.", [], ["Refunds", "GrossRevenue"], []),
    ("AdSpend", "Ad spend", "Money spent on advertising by the ad platform's own report, in dollars (stored as integer cents), one row per account, campaign and day.", ["Ad cost"], ["Roas"], [("fct_ad_spend_daily", "spend_cents")]),
    ("Roas", "Return on ad spend", "Purchase value the AD PLATFORM claims divided by ad spend. It is the platform's own number, not the store's net revenue, and the platform can claim more than the store sold.",
     ["ROAS"], ["AdSpend"], [("fct_ad_spend_daily", "roas_7d"), ("fct_ad_spend_daily", "roas_1d")]),
    ("RollingSevenDay", "Rolling seven day figure", "A sum over the six days before a day plus the day itself, per campaign, over a calendar with no gaps (a day without delivery counts as zero).", ["7 day rolling"], [], [("fct_ad_spend_daily", "spend_7d_cents")]),
    ("CalendarDay", "Calendar day", "One row per day from the first to the last day the hub has a figure for, with no gaps (dim_date).", [], [], [("dim_date", None)]),
    ("Product", "Product", "One product in the catalogue, with its sales to date and its rank by net revenue inside its category (dim_product).", ["SKU"], [], [("dim_product", None)]),
]


class OM:
    def __init__(self):
        body = json.dumps({"email": USER, "password": base64.b64encode(PASSWORD.encode()).decode()}).encode()
        out = self.call("POST", "/users/login", body=body, auth=False)
        self.token = out["accessToken"]

    def call(self, method: str, path: str, payload=None, body: bytes | None = None, auth: bool = True, ctype: str = "application/json"):
        data = body if body is not None else (json.dumps(payload).encode() if payload is not None else None)
        headers = {"Content-Type": ctype}
        if auth:
            headers["Authorization"] = f"Bearer {self.token}"
        req = urllib.request.Request(BASE + path, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                raw = r.read()
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"{method} {path} -> {e.code} {e.read().decode()[:300]}") from None

    def get(self, path: str):
        return self.call("GET", path)


def q(s: str) -> str:
    return urllib.parse.quote(s, safe="")


def tag(term: str) -> dict:
    return {"tagFQN": f"{GLOSSARY}.{term}", "source": "Glossary", "labelType": "Manual", "state": "Confirmed"}


def apply(om: OM) -> dict:
    om.call("PUT", "/glossaries", {"name": GLOSSARY, "displayName": "Analytics metrics", "mutuallyExclusive": False,
            "description": "Business definitions of the metrics in the analytics marts (dbt project analytics-engineering/dbt, Cube model analytics-engineering/cube). Sample data."})
    for name, display, desc, synonyms, related, _ in TERMS:
        om.call("PUT", "/glossaryTerms", {"glossary": GLOSSARY, "name": name, "displayName": display, "description": desc, "synonyms": synonyms})
    # related terms need both ends to exist, so they go in a second pass
    for name, display, desc, synonyms, related, _ in TERMS:
        if related:
            om.call("PUT", "/glossaryTerms", {"glossary": GLOSSARY, "name": name, "displayName": display, "description": desc, "synonyms": synonyms,
                                              "relatedTerms": [f"{GLOSSARY}.{r}" for r in related]})
    linked = []
    by_table: dict[str, list[tuple[str | None, str]]] = {}
    for name, _, _, _, _, links in TERMS:
        for table, column in links:
            by_table.setdefault(table, []).append((column, name))
    for table, items in by_table.items():
        fqn = f"{SCHEMA_FQN}.{table}"
        entity = om.get(f"/tables/name/{q(fqn)}?fields=tags,columns")
        patch = []
        have_table = {t["tagFQN"] for t in entity.get("tags", [])}
        for column, term in items:
            if column is None:
                if f"{GLOSSARY}.{term}" not in have_table:
                    patch.append({"op": "add", "path": "/tags/-", "value": tag(term)})
                linked.append((term, table, None))
                continue
            idx = next((i for i, c in enumerate(entity["columns"]) if c["name"] == column), None)
            if idx is None:
                raise RuntimeError(f"{fqn} has no column {column}: was the warehouse ingested after the dbt build?")
            if f"{GLOSSARY}.{term}" not in {t["tagFQN"] for t in entity["columns"][idx].get("tags", [])}:
                patch.append({"op": "add", "path": f"/columns/{idx}/tags/-", "value": tag(term)})
            linked.append((term, table, column))
        if patch:
            om.call("PATCH", f"/tables/{entity['id']}", body=json.dumps(patch).encode(), ctype="application/json-patch+json")
    return {"linked": linked}


def read_back(om: OM) -> dict:
    """Everything the glossary holds, read from the API: the glossary, each term with its definition, synonyms and related terms, and each table's term links."""
    glossary = om.get(f"/glossaries/name/{q(GLOSSARY)}")
    terms = {}
    for name, *_ in TERMS:
        t = om.get(f"/glossaryTerms/name/{q(GLOSSARY + '.' + name)}?fields=relatedTerms,synonyms,usageCount")
        terms[name] = {"displayName": t["displayName"], "description": t["description"], "synonyms": t.get("synonyms", []),
                       "relatedTerms": sorted((r.get("term") or r)["name"] for r in t.get("relatedTerms", [])), "usageCount": t.get("usageCount")}
    tables = {}
    for table in sorted({t for *_, links in TERMS for t, _ in links}):
        e = om.get(f"/tables/name/{q(SCHEMA_FQN + '.' + table)}?fields=tags,columns")
        entry = {"tableTerms": sorted(t["tagFQN"].split(".")[-1] for t in e.get("tags", []) if t["source"] == "Glossary"), "columnTerms": {}}
        for c in e["columns"]:
            ts = sorted(t["tagFQN"].split(".")[-1] for t in c.get("tags", []) if t["source"] == "Glossary" and t.get("labelType") == "Manual")  # a term on a table is also shown on every column as Derived
            if ts:
                entry["columnTerms"][c["name"]] = ts
        tables[table] = entry
    return {"glossary": {"name": glossary["name"], "displayName": glossary["displayName"], "termCount": len(terms)}, "terms": terms, "tables": tables}


def check(readback: dict) -> list[str]:
    """What is missing or different between what was meant and what the API returned."""
    problems = []
    if readback["glossary"]["name"] != GLOSSARY:
        problems.append("glossary missing")
    for name, display, desc, synonyms, related, links in TERMS:
        t = readback["terms"].get(name)
        if not t:
            problems.append(f"term {name} missing")
            continue
        if t["description"].strip() != desc.strip():
            problems.append(f"term {name}: description differs")
        if t["displayName"] != display:
            problems.append(f"term {name}: display name differs")
        if sorted(t["synonyms"]) != sorted(synonyms):
            problems.append(f"term {name}: synonyms differ")
        if not set(related) <= set(t["relatedTerms"]):  # OpenMetadata makes a relation two ways, so a term may hold more than the ones declared on it
            problems.append(f"term {name}: related terms {t['relatedTerms']} are missing {sorted(set(related) - set(t['relatedTerms']))}")
        for table, column in links:
            got = readback["tables"].get(table, {})
            ok = name in got.get("tableTerms", []) if column is None else name in got.get("columnTerms", {}).get(column, [])
            if not ok:
                problems.append(f"term {name} is not linked to {table}" + (f".{column}" if column else ""))
    return problems


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("cmd", choices=["apply", "verify"])
    ap.add_argument("--out", help="write the read-back JSON here")
    args = ap.parse_args()
    om = OM()
    if args.cmd == "apply":
        res = apply(om)
        print(f"glossary {GLOSSARY}: {len(TERMS)} terms written, {len(res['linked'])} links to tables and columns")
    rb = read_back(om)
    if args.out:
        Path(args.out).write_text(json.dumps(rb, indent=1, sort_keys=True), encoding="utf-8")
    problems = check(rb)
    for p in problems:
        print("PROBLEM:", p)
    print(f"read back: {rb['glossary']['termCount']} terms; links on {sum(len(t['columnTerms']) for t in rb['tables'].values())} columns and "
          f"{sum(len(t['tableTerms']) for t in rb['tables'].values())} tables; {len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
