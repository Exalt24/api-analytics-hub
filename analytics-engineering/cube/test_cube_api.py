"""Query the Cube REST API and check every figure against plain SQL run on the RAW tables, written separately from the dbt models.

The expected values come from raw.orders, raw.order_lines, raw.refunds and raw.ads_campaign_daily (not from the marts and not through Cube), so a mistake in a dbt
model or in a cube's SQL shows up as a difference. Needs the warehouse on 5441 (dbt build run) and `docker compose -f analytics-engineering/cube/compose.yaml up -d`.
Set AE_REQUIRE_SERVICES=1 to make an unreachable service FAIL instead of skip.

    python -m pytest analytics-engineering/cube/test_cube_api.py -q
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import time
import urllib.error
import urllib.request
from decimal import Decimal

import pytest

CUBE = os.environ.get("AE_CUBE_URL", "http://127.0.0.1:4000")
PG = os.environ.get("AE_PG_DSN", "postgresql://ae:ae@127.0.0.1:5441/warehouse")
SECRET = os.environ.get("CUBEJS_API_SECRET", "ae-local-throwaway-secret")
REQUIRE = os.environ.get("AE_REQUIRE_SERVICES") == "1"


def token() -> str:
    def b64(b: bytes) -> str:
        return base64.urlsafe_b64encode(b).rstrip(b"=").decode()

    head = b64(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
    body = b64(json.dumps({"iat": int(time.time()), "exp": int(time.time()) + 3600}).encode())
    sig = hmac.new(SECRET.encode(), f"{head}.{body}".encode(), hashlib.sha256).digest()
    return f"{head}.{body}.{b64(sig)}"


def api(path: str, payload: dict | None = None) -> dict:
    url = f"{CUBE}/cubejs-api/v1/{path}"
    if payload is not None:
        url += "?query=" + urllib.request.quote(json.dumps(payload))
    req = urllib.request.Request(url, headers={"Authorization": token()})
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.loads(r.read())


def load(query: dict) -> dict:
    """Cube answers 'Continue wait' while it builds a pre-aggregation or queues a query; ask again until it has the answer."""
    for _ in range(180):
        try:
            out = api("load", query)
        except urllib.error.HTTPError as e:
            out = json.loads(e.read())
        if out.get("error") == "Continue wait" or "pre-aggregation partitions were built yet" in str(out.get("error")):
            time.sleep(1)
            continue
        assert "error" not in out, out
        return out
    raise AssertionError("Cube kept saying Continue wait")


@pytest.fixture(scope="module")
def pg():
    psycopg2 = pytest.importorskip("psycopg2")
    try:
        conn = psycopg2.connect(PG)
    except Exception as exc:  # noqa: BLE001
        if REQUIRE:
            raise
        pytest.skip(f"warehouse not reachable: {exc}")
    yield conn
    conn.close()


@pytest.fixture(scope="module", autouse=True)
def cube_up():
    try:
        api("meta")
    except Exception as exc:  # noqa: BLE001
        if REQUIRE:
            raise
        pytest.skip(f"Cube not reachable: {exc}")


def q(pg, sql: str) -> list[tuple]:
    with pg.cursor() as cur:
        cur.execute(sql)
        return cur.fetchall()


def num(v) -> Decimal:
    return Decimal(str(v))


# ---- plain SQL on the raw tables
LINES = "(select o.order_id, o.customer_id, o.channel, o.placed_at::date as d, l.product_id, l.quantity, l.quantity * l.unit_price_cents as gross from raw.orders o join raw.order_lines l using (order_id))"
REFUNDS = "(select o.channel, o.placed_at::date as d, r.amount_cents from raw.refunds r join raw.orders o using (order_id))"


def test_totals_match_plain_sql(pg):
    out = load({"measures": ["orders.gross_revenue", "orders.refunds", "orders.net_revenue", "orders.orders", "orders.units", "orders.order_lines", "orders.customers"]})
    row = out["data"][0]
    gross, units, lines, orders, customers = q(pg, f"select sum(gross), sum(quantity), count(*), count(distinct order_id), count(distinct customer_id) from {LINES} t")[0]
    refunds = q(pg, "select sum(amount_cents) from raw.refunds")[0][0]
    assert num(row["orders.gross_revenue"]) == num(gross) / 100
    assert num(row["orders.refunds"]) == num(refunds) / 100
    assert num(row["orders.net_revenue"]) == (num(gross) - num(refunds)) / 100
    assert int(row["orders.orders"]) == orders and int(row["orders.units"]) == units and int(row["orders.order_lines"]) == lines and int(row["orders.customers"]) == customers


def test_net_revenue_by_channel_matches_plain_sql(pg):
    out = load({"measures": ["orders.net_revenue", "orders.gross_revenue", "orders.refunds"], "dimensions": ["orders.channel"]})
    got = {r["orders.channel"]: (num(r["orders.gross_revenue"]), num(r["orders.refunds"]), num(r["orders.net_revenue"])) for r in out["data"]}
    gross = dict(q(pg, f"select channel, sum(gross) from {LINES} t group by channel"))
    refunds = dict(q(pg, f"select channel, sum(amount_cents) from {REFUNDS} t group by channel"))
    assert set(got) == set(gross) and len(got) == 4
    for ch, (g, r, n) in got.items():
        want_r = num(refunds.get(ch, 0))
        assert g == num(gross[ch]) / 100 and r == want_r / 100 and n == (num(gross[ch]) - want_r) / 100, ch


def test_monthly_new_customers_and_orders_match_plain_sql(pg):
    query = {"measures": ["orders.new_customers", "orders.orders", "orders.net_revenue"],
             "timeDimensions": [{"dimension": "orders.order_date", "granularity": "month", "dateRange": ["2026-05-01", "2026-10-31"]}], "order": {"orders.order_date": "asc"}}
    out = load(query)
    want = q(pg, """
        with first_day as (select customer_id, min(placed_at::date) as d from raw.orders group by customer_id)
        select date_trunc('month', d)::date as m, count(*) from first_day group by 1 order by 1""")
    orders = dict(q(pg, "select date_trunc('month', placed_at)::date, count(*) from raw.orders group by 1"))
    got = [(r["orders.order_date.month"][:10], int(r["orders.new_customers"]), int(r["orders.orders"])) for r in out["data"]]
    assert len(got) == 6
    for (m, new, n), (wm, wnew) in zip(got, want):
        assert m == wm.isoformat() and new == wnew and n == orders[wm], m


def test_join_to_products_net_revenue_by_category(pg):
    out = load({"measures": ["orders.net_revenue", "orders.units"], "dimensions": ["products.category"]})
    got = {r["products.category"]: (num(r["orders.net_revenue"]), int(r["orders.units"])) for r in out["data"]}
    want_gross = dict(q(pg, f"select p.category, sum(t.gross) from {LINES} t join raw.products p using (product_id) group by 1"))
    want_units = dict(q(pg, f"select p.category, sum(t.quantity) from {LINES} t join raw.products p using (product_id) group by 1"))
    # a refund lands on its order's lines in proportion to line value, so the plain SQL does the same split per line, in whole cents (div(), because sum() of a bigint is numeric and a plain / would keep fractions of a cent)
    want_refund = dict(q(pg, """
        with l as (select o.order_id, l.order_line_id, l.product_id, l.quantity * l.unit_price_cents as gross,
                          sum(l.quantity * l.unit_price_cents) over (partition by o.order_id) as og,
                          sum(l.quantity * l.unit_price_cents) over (partition by o.order_id order by l.order_line_id) as run
                   from raw.orders o join raw.order_lines l using (order_id)),
             r as (select order_id, sum(amount_cents) as refunded from raw.refunds group by order_id)
        select p.category, sum(div(2 * coalesce(r.refunded, 0) * l.run + l.og, 2 * l.og) - div(2 * coalesce(r.refunded, 0) * (l.run - l.gross) + l.og, 2 * l.og))
        from l left join r using (order_id) join raw.products p using (product_id) group by 1"""))
    assert set(got) == {"apparel", "home", "outdoor", "stationery"}
    for cat, (net, units) in got.items():
        assert net == (num(want_gross[cat]) - num(want_refund[cat])) / 100 and units == want_units[cat], cat


def test_average_order_value_is_gross_not_net(pg):
    out = load({"measures": ["orders.average_order_value", "orders.average_net_order_value"]})
    gross, orders = q(pg, f"select sum(gross), count(distinct order_id) from {LINES} t")[0]
    refunds = q(pg, "select sum(amount_cents) from raw.refunds")[0][0]
    row = out["data"][0]
    assert abs(num(row["orders.average_order_value"]) - num(gross) / 100 / orders) < Decimal("0.0001")
    assert abs(num(row["orders.average_net_order_value"]) - (num(gross) - num(refunds)) / 100 / orders) < Decimal("0.0001")


def test_ad_spend_and_roas_match_plain_sql(pg):
    out = load({"measures": ["ad_spend.spend", "ad_spend.purchase_value", "ad_spend.roas", "ad_spend.clicks", "ad_spend.click_through_rate"], "dimensions": ["ad_spend.campaign_name"]})
    want = {r[0]: r[1:] for r in q(pg, "select campaign_name, sum(spend_cents), sum(purchase_value_cents), sum(clicks), sum(impressions) from raw.ads_campaign_daily group by 1")}
    assert set(r["ad_spend.campaign_name"] for r in out["data"]) == set(want) and len(want) == 3
    for r in out["data"]:
        spend, value, clicks, impressions = want[r["ad_spend.campaign_name"]]
        assert num(r["ad_spend.spend"]) == num(spend) / 100 and num(r["ad_spend.purchase_value"]) == num(value) / 100 and int(r["ad_spend.clicks"]) == clicks
        assert abs(num(r["ad_spend.roas"]) - num(value) / num(spend)) < Decimal("0.0001")
        assert abs(num(r["ad_spend.click_through_rate"]) - num(clicks) / num(impressions)) < Decimal("0.0001")


def test_preaggregation_is_used_and_gives_the_same_answer(pg):
    query = {"measures": ["orders.net_revenue", "orders.gross_revenue"], "dimensions": ["orders.channel"],
             "timeDimensions": [{"dimension": "orders.order_date", "granularity": "day", "dateRange": ["2026-06-01", "2026-06-30"]}]}
    out = load(query)
    assert out.get("usedPreAggregations"), "the query should be answered from the daily_by_channel rollup"
    assert any("daily_by_channel" in k for k in out["usedPreAggregations"])
    want = q(pg, f"select sum(gross) from {LINES} t where d between '2026-06-01' and '2026-06-30'")[0][0]
    assert sum(num(r["orders.gross_revenue"]) for r in out["data"]) == num(want) / 100
    # a distinct count cannot come from the rollup, so this query goes to the table; it must still be right
    plain = load({"measures": ["orders.orders"], "timeDimensions": [{"dimension": "orders.order_date", "dateRange": ["2026-06-01", "2026-06-30"]}]})
    assert not plain.get("usedPreAggregations")
    assert int(plain["data"][0]["orders.orders"]) == q(pg, "select count(*) from raw.orders where placed_at::date between '2026-06-01' and '2026-06-30'")[0][0]


def test_the_semantic_layer_describes_its_measures():
    meta = api("meta")
    cubes = {c["name"]: c for c in meta["cubes"]}
    assert {"orders", "products", "dates", "ad_spend"} <= set(cubes)
    described = [m["name"] for c in cubes.values() for m in c["measures"] if m.get("description")]
    assert "orders.average_order_value" in described and "orders.refunds" in described and "ad_spend.roas" in described
