#!/usr/bin/env python
"""Compare the dbt mart figures with the hub's source-of-truth report numbers and write a variance table in plain English.

The report numbers are the ones the Power BI report reads: powerbi/data/fact_snapshot.csv, the hub's own daily figures (orders, gross sales, refunds, net sales, ad spend,
ad purchase value). The mart figures are summed from fct_orders and fct_ad_spend_daily in the warehouse. Every month and the whole period are compared, and each
difference is one of three things:

  MATCH        the two agree to the cent.
  EXPLAINED    they differ, and the difference is exactly the known cause: the report counts a refund on the day the money went back, the marts count it on the day of
               the order it belongs to. The size of that timing effect is worked out separately from the raw refunds and orders, so "explained" means the numbers
               agree with the explanation, not that someone said so.
  UNEXPLAINED  anything else. The script exits 1 and names the figure, the period, the amount and what it is compared with.

It also checks the days the ad platform claims more purchase value than the store's net sales (the three planted over-claim days): the marts must find the same days.

    python analytics-engineering/reconcile/reconcile.py --md analytics-engineering/runs/reconciliation.md
    python analytics-engineering/reconcile/reconcile.py --schema ae_plant      # against a tampered copy of the marts (the test plants one)
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = Path(os.environ.get("AE_REPO_ROOT", HERE.parent.parent))  # overridable so the mutation check can run a copy of this file
REPORT_DIR = REPO / "powerbi" / "data"
PG = os.environ.get("AE_PG_DSN", "postgresql://ae:ae@127.0.0.1:5441/warehouse")

TOLERANCE_CENTS = 0  # money is integer cents: a difference of one cent is a difference
# (name in this script, platform, metric key in the hub, is money)
METRICS = [
    ("orders", "shopify", "orders", False),
    ("gross sales", "shopify", "gross_sales", True),
    ("refunds", "shopify", "refunds", True),
    ("net sales", "shopify", "net_sales", True),
    ("ad spend", "meta", "ad_spend", True),
    ("ad purchase value", "meta", "ad_purchase_value", True),
]
TIMING_METRICS = ("refunds", "net sales")  # the two that move with refund timing


def usd(cents) -> str:
    sign = "-" if cents < 0 else ""
    return f"{sign}${abs(cents) / 100:,.2f}"


def fmt(name: str, v) -> str:
    if v is None:
        return "nothing"
    money = next(m for n, _, _, m in METRICS if n == name)
    return usd(v) if money else f"{v:,}"


# ---------------------------------------------------------------------------- loading

def load_report() -> dict:
    """{'month': {(period, name): value}, 'day': {(day, name): value}} from the CSV the Power BI report reads."""
    platform = {r["connection_id"]: r["platform"] for r in csv.DictReader((REPORT_DIR / "dim_connection.csv").open(encoding="utf-8", newline=""))}
    wanted = {(p, k): n for n, p, k, _ in METRICS}
    out = {"month": {}, "day": {}}
    for r in csv.DictReader((REPORT_DIR / "fact_snapshot.csv").open(encoding="utf-8", newline="")):
        name = wanted.get((platform[r["connection_id"]], r["metric_key"]))
        if not name:
            continue
        v = int(r["value"])
        for grain, key in (("month", r["observed_on"][:7]), ("day", r["observed_on"])):
            out[grain][(key, name)] = out[grain].get((key, name), 0) + v
    return out


def _rows(conn, sql):
    with conn.cursor() as cur:
        cur.execute(sql)
        return cur.fetchall()


def load_mart(conn, schema: str) -> dict:
    out = {"month": {}, "day": {}}
    for grain, fmt_ in (("month", "YYYY-MM"), ("day", "YYYY-MM-DD")):
        for k, orders, gross, refunds, net in _rows(conn, f"select to_char(order_date, '{fmt_}'), count(distinct order_id), sum(line_gross_cents), sum(allocated_refund_cents), sum(line_net_cents) from {schema}.fct_orders group by 1"):
            out[grain].update({(k, "orders"): int(orders), (k, "gross sales"): int(gross), (k, "refunds"): int(refunds), (k, "net sales"): int(net)})
        for k, spend, value in _rows(conn, f"select to_char(date_day, '{fmt_}'), sum(spend_cents), sum(purchase_value_cents) from {schema}.fct_ad_spend_daily group by 1"):
            out[grain].update({(k, "ad spend"): int(spend), (k, "ad purchase value"): int(value)})
    return out


def load_timing(conn) -> dict:
    """Refund cents by the day of the ORDER and by the day the refund was PAID OUT, straight from the raw tables (not from the marts): {'month': {period: (by_order, by_refund)}, ...}."""
    out = {"month": {}, "day": {}}
    for grain, fmt_ in (("month", "YYYY-MM"), ("day", "YYYY-MM-DD")):
        by_order = {k: int(v) for k, v in _rows(conn, f"select to_char(o.placed_at, '{fmt_}'), sum(r.amount_cents) from raw.refunds r join raw.orders o using (order_id) group by 1")}
        by_refund = {k: int(v) for k, v in _rows(conn, f"select to_char(refunded_at, '{fmt_}'), sum(amount_cents) from raw.refunds group by 1")}
        for k in set(by_order) | set(by_refund):
            out[grain][k] = (by_order.get(k, 0), by_refund.get(k, 0))
    return out


# ---------------------------------------------------------------------------- the comparison (pure: tested without a database)

def timing_effect(timing: dict, grain: str, period: str, name: str):
    """What the mart minus the report should be for this figure if refund timing is the only difference; None for a figure that timing does not touch."""
    if name not in TIMING_METRICS:
        return None
    by_order, by_refund = timing[grain].get(period, (0, 0))
    shift = by_order - by_refund  # the marts book the refund on the order's day, the report on the payout day
    return shift if name == "refunds" else -shift


def compare(report: dict, mart: dict, timing: dict) -> list[dict]:
    """One finding per period and figure, months first, then the whole period."""
    findings = []
    months = sorted({p for (p, _) in report["month"]} | {p for (p, _) in mart["month"]})
    for name, _, _, _ in METRICS:
        for period in months:
            findings.append(judge(report["month"].get((period, name)), mart["month"].get((period, name)), "month", period, name, timing))
        total_r = sum(report["month"].get((p, name), 0) for p in months)
        total_m = sum(mart["month"].get((p, name), 0) for p in months)
        findings.append(judge(total_r, total_m, "total", "whole period", name, timing))
    return findings


def judge(report_v, mart_v, grain: str, period: str, name: str, timing: dict) -> dict:
    row = {"figure": name, "period": period, "report": report_v, "mart": mart_v, "grain": grain}
    if report_v is None or mart_v is None:
        row.update(difference=None, status="UNEXPLAINED", why=f"the {'report' if report_v is None else 'marts'} have no figure for {period}")
        return row
    diff = mart_v - report_v
    row["difference"] = diff
    if abs(diff) <= TOLERANCE_CENTS:
        row.update(status="MATCH", why="")
        return row
    if grain == "month":
        expected = timing_effect(timing, "month", period, name)
        if expected is not None and abs(diff - expected) <= TOLERANCE_CENTS:
            by_order, by_refund = timing["month"][period]
            row.update(status="EXPLAINED", why=(f"refund timing. The report counts a refund on the day the money went back ({usd(by_refund)} in {period}); the marts count it on the day of the "
                                                 f"order it belongs to ({usd(by_order)} for orders placed in {period}). The gap is exactly the difference between those two, worked out from the raw refunds"))
            return row
    row.update(status="UNEXPLAINED", why="this is not the refund timing effect" if name in TIMING_METRICS else "this figure is not touched by refund timing, so the two should agree exactly")
    return row


def overclaim_days(net_by_day: dict, value_by_day: dict) -> dict:
    """{day: cents the ad platform claims above the store's net sales that day}, only days where the claim is higher."""
    return {d: value_by_day[d] - net_by_day.get(d, 0) for d in value_by_day if value_by_day[d] > net_by_day.get(d, 0)}


def compare_overclaims(report: dict, mart: dict, timing: dict) -> list[dict]:
    r_days = overclaim_days({d: v for (d, n), v in report["day"].items() if n == "net sales"}, {d: v for (d, n), v in report["day"].items() if n == "ad purchase value"})
    m_days = overclaim_days({d: v for (d, n), v in mart["day"].items() if n == "net sales"}, {d: v for (d, n), v in mart["day"].items() if n == "ad purchase value"})
    out = []
    for day in sorted(set(r_days) | set(m_days)):
        r, m = r_days.get(day), m_days.get(day)
        row = {"day": day, "report": r, "mart": m}
        if r is None or m is None:
            row.update(status="UNEXPLAINED", why=f"the {'marts' if r is None else 'report'} list this day as an over-claim and the {'report' if r is None else 'marts'} do not")
        else:
            shift = timing["day"].get(day, (0, 0))
            expected = shift[0] - shift[1]  # the marts' net sales are lower by the refunds booked to the order's day, so the over-claim is higher by that
            diff = m - r
            if abs(diff) <= TOLERANCE_CENTS:
                row.update(status="MATCH", why="")
            elif abs(diff - expected) <= TOLERANCE_CENTS:
                row.update(status="EXPLAINED", why=f"the same refund timing effect on that day ({usd(expected)})")
            else:
                row.update(status="UNEXPLAINED", why="the over-claim differs by more than refund timing explains")
        row["difference"] = None if r is None or m is None else m - r
        out.append(row)
    return out


# ---------------------------------------------------------------------------- the plain English table

def sentence(f: dict) -> str:
    name, period = f["figure"], f["period"]
    where = "for the whole period" if f["grain"] == "total" else f"for {period}"
    if f["status"] == "MATCH":
        return f"{name.capitalize()} {where}: report and marts both show {fmt(name, f['report'])}."
    if f["difference"] is None:
        return f"{name.capitalize()} {where}: {f['why']}."
    side = "higher" if f["difference"] > 0 else "lower"
    amount = fmt(name, abs(f["difference"])) if name != "orders" else f"{abs(f['difference']):,}"
    return f"{name.capitalize()} {where}: the report shows {fmt(name, f['report'])}, the marts show {fmt(name, f['mart'])}, so the marts are {amount} {side}. Why: {f['why']}."


def render(findings: list[dict], overclaims: list[dict], source: str) -> str:
    counts = {s: sum(1 for f in findings if f["status"] == s) for s in ("MATCH", "EXPLAINED", "UNEXPLAINED")}
    lines = ["# Reconciliation: marts against the report numbers", "",
             f"Compared: {source}. Report numbers: powerbi/data/fact_snapshot.csv (what the Power BI report reads). Mart numbers: fct_orders and fct_ad_spend_daily. Sample data.", "",
             f"**{len(findings)} comparisons: {counts['MATCH']} match, {counts['EXPLAINED']} differ for the known refund timing reason, {counts['UNEXPLAINED']} unexplained.**", "",
             "## Variances", "", "| Figure | Period | Report | Marts | Difference | Status |", "|---|---|---|---|---|---|"]
    for f in findings:
        if f["status"] != "MATCH":
            d = "" if f["difference"] is None else (fmt(f["figure"], f["difference"]) if f["figure"] != "orders" else f"{f['difference']:,}")
            lines.append(f"| {f['figure']} | {f['period']} | {fmt(f['figure'], f['report'])} | {fmt(f['figure'], f['mart'])} | {d} | {f['status']} |")
    if counts["EXPLAINED"] + counts["UNEXPLAINED"] == 0:
        lines.append("| none | | | | | |")
    lines += ["", "## In plain English", ""]
    for f in findings:
        if f["status"] != "MATCH":
            lines += [f"- {sentence(f)}"]
    if counts["EXPLAINED"] + counts["UNEXPLAINED"] == 0:
        lines.append("- Every figure matches.")
    matched = [f for f in findings if f["status"] == "MATCH"]
    per_figure = {}
    for f in matched:
        per_figure[f["figure"]] = per_figure.get(f["figure"], 0) + 1
    lines += ["", f"Agree to the cent ({len(matched)} comparisons): " + "; ".join(f"{n} {k}" for k, n in per_figure.items()) + " (each figure is compared for every month and for the whole period).", "",
              "## Days the ad platform claims more than the store sold", ""]
    if not overclaims:
        lines.append("None on either side.")
    for o in overclaims:
        if o["status"] == "MATCH":
            lines.append(f"- {o['day']}: report and marts both show the ad platform claiming {usd(o['report'])} more purchase value than the store's net sales.")
        elif o["difference"] is None:
            lines.append(f"- {o['day']}: {o['why']}.")
        else:
            lines.append(f"- {o['day']}: the report shows {usd(o['report'])} over, the marts show {usd(o['mart'])} over ({o['status'].lower()}: {o['why']}).")
    return "\n".join(lines) + "\n"


def run(schema: str, dsn: str):
    import psycopg2

    conn = psycopg2.connect(dsn)
    try:
        report, mart, timing = load_report(), load_mart(conn, schema), load_timing(conn)
    finally:
        conn.close()
    return compare(report, mart, timing), compare_overclaims(report, mart, timing)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--schema", default="analytics")
    ap.add_argument("--dsn", default=PG)
    ap.add_argument("--md", help="write the plain English report here")
    ap.add_argument("--json", help="write the findings as JSON here")
    args = ap.parse_args()
    findings, overclaims = run(args.schema, args.dsn)
    text = render(findings, overclaims, f"warehouse schema {args.schema}")
    print(text)
    if args.md:
        Path(args.md).write_text(text, encoding="utf-8")
    if args.json:
        Path(args.json).write_text(json.dumps({"findings": findings, "overclaims": overclaims}, indent=1, default=str), encoding="utf-8")
    unexplained = [f for f in findings if f["status"] == "UNEXPLAINED"] + [o for o in overclaims if o["status"] == "UNEXPLAINED"]
    if unexplained:
        print(f"RECONCILIATION FAILED: {len(unexplained)} unexplained variance(s)", file=sys.stderr)
    return 1 if unexplained else 0


if __name__ == "__main__":
    sys.exit(main())
