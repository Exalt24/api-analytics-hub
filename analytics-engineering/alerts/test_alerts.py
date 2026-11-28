"""Tests for the dbt alert script and its stand-in Slack webhook.

The unit tests and the seeded property test need nothing running. The scenario tests run the real `dbt source freshness` and `dbt test` against copies of the raw tables in
the local Postgres warehouse: a planted stale source, a planted failing test, both, neither, and a webhook that is down.

    python -m pytest analytics-engineering/alerts/test_alerts.py -q       (AE_REQUIRE_SERVICES=1 makes a missing warehouse fail instead of skip)
"""
from __future__ import annotations

import json
import os
import random
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import dbt_alerts as da  # noqa: E402
import fake_slack  # noqa: E402

PG = os.environ.get("AE_PG_DSN", "postgresql://ae:ae@127.0.0.1:5441/warehouse")
REQUIRE = os.environ.get("AE_REQUIRE_SERVICES") == "1"
RAW = ["metric_snapshot", "metric", "platform_connection", "sync_run", "orders", "order_lines", "refunds", "products", "customers", "ads_campaign_daily"]


# ---------------------------------------------------------------------------- the stand-in webhook

@pytest.fixture()
def slack(tmp_path):
    log = tmp_path / "posts.jsonl"
    srv = fake_slack.make_server(0, log)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    url = f"http://127.0.0.1:{srv.server_address[1]}/services/T000/B000/XXXX"
    yield url, log
    srv.shutdown()


def raw_post(url, body: bytes, ctype="application/json"):
    req = urllib.request.Request(url, data=body, headers={"Content-Type": ctype})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def test_stand_in_applies_slacks_payload_rules(slack):
    url, log = slack
    assert raw_post(url, json.dumps({"text": "hello"}).encode()) == (200, "ok")
    assert raw_post(url, json.dumps({"blocks": [{"type": "section"}]}).encode()) == (200, "ok")
    for bad in (b"not json", b"[]", b'{"text": "  "}', b"{}", b'"text"'):
        assert raw_post(url, bad) == (400, "invalid_payload"), bad
    assert raw_post(url.replace("/services/", "/other/"), b'{"text": "x"}')[0] == 404
    assert len(log.read_text(encoding="utf-8").splitlines()) == 2


# ---------------------------------------------------------------------------- parsing and the message

SOURCES = {"results": [
    {"unique_id": "source.analytics_hub.hub.metric_snapshot", "status": "error", "max_loaded_at": "2026-11-18T00:00:00+00:00", "max_loaded_at_time_ago_in_s": 950400.0,
     "criteria": {"warn_after": {"count": 36, "period": "hour"}, "error_after": {"count": 3, "period": "day"}}},
    {"unique_id": "source.analytics_hub.shop.orders", "status": "pass", "max_loaded_at_time_ago_in_s": 60.0, "criteria": {}},
    {"unique_id": "source.analytics_hub.ads.ads_campaign_daily", "status": "warn", "max_loaded_at_time_ago_in_s": 150000.0,
     "criteria": {"warn_after": {"count": 36, "period": "hour"}, "error_after": {"count": 3, "period": "day"}}},
    {"unique_id": "source.analytics_hub.hub.sync_run", "status": "runtime error", "max_loaded_at_time_ago_in_s": None, "criteria": {}}]}
RUN_RESULTS = {"results": [
    {"unique_id": "model.analytics_hub.fct_orders", "status": "error", "failures": None},
    {"unique_id": "test.analytics_hub.assert_daily_sales_match_hub.abc123", "status": "fail", "failures": 3, "message": "Got 3 results, configured to fail if != 0"},
    {"unique_id": "test.analytics_hub.unique_fct_orders_order_line_id.def456", "status": "pass", "failures": 0},
    {"unique_id": "test.analytics_hub.not_null_dim_date_date_day.f00", "status": "warn", "failures": 1}]}


def test_freshness_and_test_parsing():
    stale = da.parse_freshness(SOURCES)
    assert [(p["name"], p["status"]) for p in stale] == [("hub.metric_snapshot", "error"), ("ads.ads_campaign_daily", "warn"), ("hub.sync_run", "runtime error")]
    assert stale[0]["age"] == "11 days 0 hours" and stale[0]["limit"] == "3 day" and stale[2]["age"] == "never loaded"
    tests = da.parse_tests(RUN_RESULTS)
    assert [(p["name"], p["status"], p["rows"]) for p in tests] == [("assert_daily_sales_match_hub", "fail", 3), ("not_null_dim_date_date_day", "warn", 1)]
    assert da.parse_freshness({}) == [] and da.parse_tests({"results": []}) == []


def test_message_names_every_problem_and_says_where():
    msg = da.build_message(da.parse_freshness(SOURCES) + da.parse_tests(RUN_RESULTS), "target mut")
    text = msg["text"]
    for needle in ("hub.metric_snapshot", "ads.ads_campaign_daily", "hub.sync_run", "assert_daily_sales_match_hub", "not_null_dim_date_date_day", "Stale sources (3)", "Failing tests (2)",
                   "3 row(s) returned", "target mut", "dbt checks failed"):
        assert needle in text, needle


def test_property_every_problem_appears_once_under_its_own_heading():
    """Seeded random worlds: any mix of stale sources and failing tests, some sharing name stems, yields a message naming each problem once under the right heading."""
    for seed in range(300):
        rng = random.Random(seed)
        problems = []
        for i in range(rng.randint(1, 12)):
            stem = rng.choice(["orders", "orders_total", "refund", "refund_2"])
            if rng.random() < 0.5:
                problems.append({"kind": "freshness", "name": f"src{i}.{stem}", "status": rng.choice(["warn", "error"]), "age": "1 hours 0 minutes", "limit": "3 day", "last_loaded": None})
            else:
                problems.append({"kind": "test", "name": f"test{i}_{stem}", "status": rng.choice(["fail", "warn"]), "rows": rng.choice([None, 0, 7]), "message": ""})
        text = da.build_message(problems, "w")["text"]
        stale_part, _, test_part = text.partition("*Failing tests")
        for p in problems:
            assert text.count(f"`{p['name']}`") == 1, (seed, p)
            assert (f"`{p['name']}`" in stale_part) == (p["kind"] == "freshness"), (seed, p)
            assert (f"`{p['name']}`" in test_part) == (p["kind"] == "test"), (seed, p)
        assert (f"Stale sources ({sum(p['kind'] == 'freshness' for p in problems)})" in text) == any(p["kind"] == "freshness" for p in problems)
        assert (f"Failing tests ({sum(p['kind'] == 'test' for p in problems)})" in text) == any(p["kind"] == "test" for p in problems)


# ---------------------------------------------------------------------------- scenarios against the real warehouse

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
        cur.execute("drop schema if exists raw_alert cascade")
        cur.execute("drop schema if exists ae_mut cascade")
    c.close()


def prepare(conn, plant_after_build: list[str] = (), plant_before_build: list[str] = ()):
    """Copy the raw tables to raw_alert, plant some damage, build the marts from it into ae_mut, then plant what must happen only AFTER the build (a stale source)."""
    with conn.cursor() as cur:
        cur.execute("drop schema if exists raw_alert cascade")
        cur.execute("create schema raw_alert")
        for t in RAW:
            cur.execute(f"create table raw_alert.{t} as select * from raw.{t}")
        for s in plant_before_build:
            cur.execute(s)
    out = subprocess.run([str(da.DBT), "run", "--target", "mut", "--vars", "{raw_schema: raw_alert}", "--profiles-dir", str(da.DBT_DIR), "--project-dir", str(da.DBT_DIR), "--quiet"],
                         cwd=da.DBT_DIR, capture_output=True, text=True, env=dict(os.environ, DBT_USE_COLORS="0"))
    assert out.returncode == 0, out.stdout[-1500:]
    with conn.cursor() as cur:
        for s in plant_after_build:
            cur.execute(s)


def run_alerts(url: str | None):
    env = dict(os.environ)
    env.pop("SLACK_WEBHOOK_URL", None)
    if url:
        env["SLACK_WEBHOOK_URL"] = url
    return subprocess.run([sys.executable, str(HERE / "dbt_alerts.py"), "--target", "mut", "--vars", "{raw_schema: raw_alert}"], capture_output=True, text=True, env=env, timeout=300)


def posts(log: Path) -> list[str]:
    return [json.loads(ln)["payload"]["text"] for ln in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []


def test_clean_run_posts_nothing(conn, slack):
    url, log = slack
    prepare(conn)
    p = run_alerts(url)
    assert p.returncode == 0, p.stdout[-1500:] + p.stderr
    assert "all passed" in p.stdout and posts(log) == []


def test_planted_stale_source_is_posted(conn, slack):
    url, log = slack
    prepare(conn, plant_after_build=["update raw_alert.metric_snapshot set synced_at = now() - interval '10 days'"])
    p = run_alerts(url)
    assert p.returncode == 1, p.stdout[-1500:] + p.stderr
    (text,) = posts(log)
    assert "Stale sources (1)" in text and "`hub.metric_snapshot`: error" in text and "10 days" in text and "Failing tests" not in text


def test_planted_failing_test_is_posted(conn, slack):
    url, log = slack
    prepare(conn, plant_before_build=["update raw_alert.order_lines set unit_price_cents = unit_price_cents + 500 where order_line_id = 'L000007'"])
    p = run_alerts(url)
    assert p.returncode == 1, p.stdout[-1500:] + p.stderr
    (text,) = posts(log)
    assert "Failing tests" in text and "`assert_daily_sales_match_hub`: fail" in text and "Stale sources" not in text


def test_stale_source_and_failing_test_arrive_in_one_message(conn, slack):
    url, log = slack
    prepare(conn, plant_before_build=["update raw_alert.refunds set amount_cents = amount_cents + 100000 where refund_id = 'R00003'"],
            plant_after_build=["update raw_alert.orders set _loaded_at = now() - interval '40 hours'"])
    p = run_alerts(url)
    assert p.returncode == 1
    (text,) = posts(log)
    assert "`shop.orders`: warn" in text and "`assert_no_negative_net_line`: fail" in text and "`assert_refunds_fully_allocated`: fail" in text


def test_an_alert_that_cannot_be_delivered_exits_two_and_still_prints_the_failure(conn):
    prepare(conn, plant_after_build=["update raw_alert.metric_snapshot set synced_at = now() - interval '10 days'"])
    for url in (None, "http://127.0.0.1:9/services/T000/B000/XXXX"):
        p = run_alerts(url)
        assert p.returncode == 2 and "ALERT NOT DELIVERED" in p.stderr and "hub.metric_snapshot" in p.stdout
        assert "XXXX" not in p.stderr + p.stdout, "the webhook address must never be printed"


def test_a_webhook_that_refuses_the_message_is_a_delivery_failure(conn, tmp_path):
    srv = fake_slack.make_server(0, tmp_path / "p.jsonl", fail_with=500)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        prepare(conn, plant_after_build=["update raw_alert.metric_snapshot set synced_at = now() - interval '10 days'"])
        p = run_alerts(f"http://127.0.0.1:{srv.server_address[1]}/services/T000/B000/XXXX")
        assert p.returncode == 2 and "ALERT NOT DELIVERED" in p.stderr
    finally:
        srv.shutdown()
