"""Tests for the reconciliation: the comparison on made-up figures (no database), and the real run on the marts, including a variance planted on purpose.

    python -m pytest analytics-engineering/reconcile/test_reconcile.py -q       (AE_REQUIRE_SERVICES=1 makes a missing warehouse fail instead of skip)
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import reconcile as rc  # noqa: E402

PG = os.environ.get("AE_PG_DSN", "postgresql://ae:ae@127.0.0.1:5441/warehouse")
REQUIRE = os.environ.get("AE_REQUIRE_SERVICES") == "1"


def figures(over=None):
    """Two months of figures in which report and marts agree, with the refunds timing effect built in; keyword overrides change the marts."""
    report = {"month": {}, "day": {}}
    mart = {"month": {}, "day": {}}
    for m in ("2026-05", "2026-06"):
        for name, v in (("orders", 100), ("gross sales", 500000), ("ad spend", 90000), ("ad purchase value", 400000)):
            report["month"][(m, name)] = mart["month"][(m, name)] = v
    # May: 4000 of refunds paid out, 5000 belong to May orders. June: 6000 paid out, 5000 belong to June orders.
    report["month"][("2026-05", "refunds")], mart["month"][("2026-05", "refunds")] = 4000, 5000
    report["month"][("2026-06", "refunds")], mart["month"][("2026-06", "refunds")] = 6000, 5000
    for m in ("2026-05", "2026-06"):
        report["month"][(m, "net sales")] = 500000 - report["month"][(m, "refunds")]
        mart["month"][(m, "net sales")] = 500000 - mart["month"][(m, "refunds")]
    timing = {"month": {"2026-05": (5000, 4000), "2026-06": (5000, 6000)}, "day": {}}
    for (period, name), v in (over or {}).items():
        mart["month"][(period, name)] = v
    return report, mart, timing


def by_key(findings):
    return {(f["figure"], f["period"]): f for f in findings}


def test_clean_figures_have_no_unexplained_variance():
    f = by_key(rc.compare(*figures()))
    assert f[("gross sales", "2026-05")]["status"] == "MATCH"
    assert f[("refunds", "2026-05")]["status"] == "EXPLAINED" and f[("net sales", "2026-05")]["status"] == "EXPLAINED"
    assert f[("refunds", "whole period")]["status"] == "MATCH" and f[("net sales", "whole period")]["status"] == "MATCH"
    assert not [x for x in f.values() if x["status"] == "UNEXPLAINED"]


def test_one_cent_off_gross_sales_is_caught():
    f = by_key(rc.compare(*figures({("2026-06", "gross sales"): 500001})))
    assert f[("gross sales", "2026-06")]["status"] == "UNEXPLAINED" and f[("gross sales", "2026-06")]["difference"] == 1
    assert f[("gross sales", "whole period")]["status"] == "UNEXPLAINED"


def test_orders_and_ad_figures_must_match_exactly():
    f = by_key(rc.compare(*figures({("2026-05", "orders"): 101, ("2026-05", "ad spend"): 90001, ("2026-06", "ad purchase value"): 399999})))
    assert f[("orders", "2026-05")]["status"] == "UNEXPLAINED"
    assert f[("ad spend", "2026-05")]["status"] == "UNEXPLAINED"
    assert f[("ad purchase value", "2026-06")]["status"] == "UNEXPLAINED"


def test_a_refund_gap_that_is_not_the_timing_effect_is_unexplained():
    # the timing says the marts should be 1000 above the report in May; make them 1001 above
    f = by_key(rc.compare(*figures({("2026-05", "refunds"): 5001})))
    assert f[("refunds", "2026-05")]["status"] == "UNEXPLAINED"
    # and a refund gap in the opposite direction to the timing effect is not explained by it either
    f = by_key(rc.compare(*figures({("2026-05", "refunds"): 3000})))
    assert f[("refunds", "2026-05")]["status"] == "UNEXPLAINED"


def test_net_sales_gap_must_mirror_the_refund_timing():
    f = by_key(rc.compare(*figures({("2026-06", "net sales"): 495001})))  # report 494000; timing says the marts are 1000 higher in June, not 1001
    assert f[("net sales", "2026-06")]["status"] == "UNEXPLAINED"


def test_a_month_missing_from_the_marts_is_unexplained():
    report, mart, timing = figures()
    for name in ("orders", "gross sales", "refunds", "net sales", "ad spend", "ad purchase value"):
        del mart["month"][("2026-06", name)]
    f = by_key(rc.compare(report, mart, timing))
    assert f[("gross sales", "2026-06")]["status"] == "UNEXPLAINED" and "no figure" in f[("gross sales", "2026-06")]["why"]


def test_the_whole_period_must_agree_even_when_every_month_is_explained():
    # each month's refund gap equals its own timing effect, but the timing effects do not cancel: the marts hold 1000 more refunds in total than the report
    report, mart, timing = figures()
    timing["month"]["2026-06"] = (6000, 6000)
    mart["month"][("2026-06", "refunds")] = 6000
    mart["month"][("2026-06", "net sales")] = 494000
    f = by_key(rc.compare(report, mart, timing))
    assert f[("refunds", "2026-05")]["status"] == "EXPLAINED" and f[("refunds", "2026-06")]["status"] == "MATCH"
    assert f[("refunds", "whole period")]["status"] == "UNEXPLAINED" and f[("net sales", "whole period")]["status"] == "UNEXPLAINED"


def test_overclaim_days_must_be_found_on_both_sides():
    report = {"day": {("2026-06-10", "net sales"): 1000, ("2026-06-10", "ad purchase value"): 92234}}
    mart = {"day": {("2026-06-10", "net sales"): 1000, ("2026-06-10", "ad purchase value"): 92234}}
    assert rc.compare_overclaims(report, mart, {"day": {}})[0]["status"] == "MATCH"
    mart_missing = {"day": {("2026-06-10", "net sales"): 99999, ("2026-06-10", "ad purchase value"): 92234}}
    out = rc.compare_overclaims(report, mart_missing, {"day": {}})
    assert out[0]["status"] == "UNEXPLAINED" and "do not" in out[0]["why"]
    mart_timing = {"day": {("2026-06-10", "net sales"): 900, ("2026-06-10", "ad purchase value"): 92234}}
    assert rc.compare_overclaims(report, mart_timing, {"day": {"2026-06-10": (100, 0)}})[0]["status"] == "EXPLAINED"
    assert rc.compare_overclaims(report, mart_timing, {"day": {"2026-06-10": (99, 0)}})[0]["status"] == "UNEXPLAINED"


def test_plain_english_names_the_figure_the_amount_and_the_reason():
    f = rc.compare(*figures({("2026-06", "gross sales"): 591200}))
    text = rc.render(f, [], "test")
    assert "Gross sales for 2026-06: the report shows $5,000.00, the marts show $5,912.00, so the marts are $912.00 higher" in text
    assert "UNEXPLAINED" in text and "refund timing" in text


# ---------------------------------------------------------------------------- against the real warehouse

@pytest.fixture(scope="module")
def conn():
    psycopg2 = pytest.importorskip("psycopg2")
    try:
        c = psycopg2.connect(PG)
    except Exception as exc:  # noqa: BLE001
        if REQUIRE:
            raise
        pytest.skip(f"warehouse not reachable: {exc}")
    c.autocommit = True
    yield c
    with c.cursor() as cur:
        cur.execute("drop schema if exists ae_plant cascade")
    c.close()


def run_cli(schema: str):
    env = dict(os.environ)
    return subprocess.run([sys.executable, str(HERE / "reconcile.py"), "--schema", schema], capture_output=True, text=True, env=env, timeout=120)


def test_real_marts_reconcile_with_only_the_refund_timing_gap(conn):
    p = run_cli("analytics")
    assert p.returncode == 0, p.stdout[-2000:] + p.stderr
    assert "0 unexplained" in p.stdout and "12 differ for the known refund timing reason" in p.stdout
    assert "2026-06-10" in p.stdout and "2026-08-04" in p.stdout and "2026-09-28" in p.stdout


def plant(conn, sql: str):
    with conn.cursor() as cur:
        cur.execute("drop schema if exists ae_plant cascade")
        cur.execute("create schema ae_plant")
        for t in ("fct_orders", "fct_ad_spend_daily", "dim_date", "dim_product"):
            cur.execute(f"create table ae_plant.{t} as select * from analytics.{t}")
        cur.execute(sql)


def test_a_planted_912_dollar_variance_in_september_is_caught_and_named(conn):
    # one order line in September carries $912.00 more gross and net revenue than the source says
    plant(conn, "update ae_plant.fct_orders set line_gross_cents = line_gross_cents + 91200, line_net_cents = line_net_cents + 91200 "
                "where order_line_id = (select min(order_line_id) from ae_plant.fct_orders where order_date between '2026-09-01' and '2026-09-30')")
    p = run_cli("ae_plant")
    assert p.returncode == 1, "the planted variance was not caught"
    assert "Gross sales for 2026-09: the report shows" in p.stdout and "$912.00 higher" in p.stdout
    assert "Net sales for 2026-09" in p.stdout and "UNEXPLAINED" in p.stdout
    assert "RECONCILIATION FAILED" in p.stderr


def test_one_cent_of_planted_ad_spend_is_caught(conn):
    plant(conn, "update ae_plant.fct_ad_spend_daily set spend_cents = spend_cents + 1 where campaign_id = 'cmp_brand' and date_day = '2026-07-15'")
    p = run_cli("ae_plant")
    assert p.returncode == 1 and "Ad spend for 2026-07" in p.stdout


def test_a_dropped_order_is_caught(conn):
    plant(conn, "delete from ae_plant.fct_orders where order_id = 'O000100'")
    p = run_cli("ae_plant")
    assert p.returncode == 1 and "Orders for 2026-" in p.stdout


def test_refund_timing_never_explains_a_gap_in_a_figure_it_does_not_touch():
    # May's timing effect is 1000 cents, so a gross sales or orders gap of exactly that size must still be reported, not waved through as refund timing
    f = by_key(rc.compare(*figures({("2026-05", "gross sales"): 499000, ("2026-05", "orders"): 99000, ("2026-05", "ad spend"): 91000})))
    for name in ("gross sales", "orders", "ad spend"):
        assert f[(name, "2026-05")]["status"] == "UNEXPLAINED", name
