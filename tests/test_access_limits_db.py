"""A key's own limits through the running API: an end date, no downloads, and reports only from a month on."""
from __future__ import annotations

import asyncio
import os
import pathlib
import uuid
from contextlib import AsyncExitStack
from datetime import datetime, timedelta, timezone

import httpx
import psycopg
import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
DSN = os.environ.get("ANALYTICS_TEST_DSN", "postgresql://analytics:analytics@127.0.0.1:5433/analytics")


def _reachable() -> bool:
    try:
        with psycopg.connect(DSN, connect_timeout=3):
            return True
    except Exception:
        return False


pytestmark = pytest.mark.skipif(not _reachable(), reason="Postgres not reachable, run docker compose up -d")

from app import access_rules  # noqa: E402
from app.api.auth import Principal, Role, generate_key, hash_key  # noqa: E402


def key(**limits):
    return Principal("t1", Role.VIEWER, "k1", **limits)


def test_a_key_with_no_limits_may_do_all_of_it():
    for action in (access_rules.USE, access_rules.DOWNLOAD_FILE):
        assert access_rules.check(key(), action).allowed
    assert access_rules.check(key(), access_rules.DOWNLOAD_REPORT, month="2001-01").allowed


@pytest.mark.parametrize("days,allowed", [(1, True), (0, True), (-1, False)])
def test_a_key_works_through_its_last_day(days, allowed):
    last = (datetime.now(timezone.utc).date() + timedelta(days=days)).isoformat()
    assert access_rules.check(key(stops_on=last), access_rules.USE).allowed is allowed


@pytest.mark.parametrize("month,allowed", [("2026-02", False), ("2026-03", True), ("2026-04", True)])
def test_a_key_sees_reports_from_its_first_month(month, allowed):
    assert access_rules.check(key(reports_from="2026-03"), access_rules.READ_REPORT, month=month).allowed is allowed


@pytest.fixture(scope="module")
def world():
    tenant = str(uuid.uuid4())
    admin = generate_key()
    with psycopg.connect(DSN, autocommit=True) as conn, conn.cursor() as cur:
        cur.execute("drop schema if exists public cascade; create schema public")
        for name in ("001_init.sql", "002_control_plane.sql", "003_api_keys.sql", "004_observability.sql", "009_report_runs.sql", "016_esign.sql", "036_report_schedule.sql",
                     "020_inventory_planning.sql", "021_purchase_orders.sql",
                     "033_ordered_since_plan.sql", "053_key_limits.sql", "081_api_key_zone.sql", "053_receipt_correction.sql", "060_inventory_from_store.sql", "061_order_line_store.sql", "066_variant_listed_on.sql"):
            cur.execute((ROOT / "migrations" / name).read_text(encoding="utf-8"))
        cur.execute("select set_config('app.tenant_id', %s, false)", (tenant,))
        cur.execute("insert into tenant (id, slug, name) values (%s, 'limits', 'Limits Co')", (tenant,))
        cur.execute("insert into api_key (tenant_id, key_hash, label, role) values (%s, %s, 'owner', 'admin')", (tenant, hash_key(admin)))
    return {"admin": admin}


@pytest.fixture(scope="module")
def call(world):
    saved = dict(os.environ)
    os.environ["DATABASE_URL"] = DSN
    os.environ.setdefault("DASHBOARD_ORIGIN", "http://localhost:3000")
    from app.api.main import app as fastapi_app

    loop = asyncio.new_event_loop()
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=fastapi_app), base_url="http://test")
    stack = AsyncExitStack()
    loop.run_until_complete(stack.enter_async_context(fastapi_app.router.lifespan_context(fastapi_app)))

    def run(method, url, key=None, **kw):
        return loop.run_until_complete(getattr(client, method)(url, headers={"Authorization": "Bearer " + (key or world["admin"])}, **kw))

    yield run
    loop.run_until_complete(stack.aclose())
    loop.run_until_complete(client.aclose())
    loop.close()
    os.environ.clear()
    os.environ.update(saved)


def make(call, label, **limits):
    answer = call("post", "/api/access/keys", json={"label": label, "role": "viewer", **limits})
    assert answer.status_code == 201, answer.text
    return answer.json()["key"]


def test_a_key_without_downloads_reads_but_takes_no_file(call):
    screen = make(call, "wall screen", downloads=False)
    assert call("get", "/api/me", screen).json()["downloads"] is False  # the pages leave the download buttons out for it
    assert call("get", "/api/me").json()["downloads"] is True
    refused = call("get", "/api/reports/monthly/2026-03/deck", screen)
    assert refused.status_code == 403 and refused.json()["detail"] == "Downloads are off for this key."
    assert call("get", "/api/inventory/workbook", screen).status_code == 403
    assert call("get", "/api/esign/requests/%s/document" % uuid.uuid4(), screen).status_code == 403
    assert call("get", "/api/esign/requests/%s/certificate" % uuid.uuid4(), screen).status_code == 403  # it names the signer, so it is a file too
    assert call("get", "/api/inventory/workbook", make(call, "with downloads")).status_code != 403


def test_a_key_limited_to_recent_months_is_refused_older_ones(call):
    accountant = make(call, "accountant", reports_from="2026-03")
    refused = call("get", "/api/reports/monthly/2026-02/deck", accountant)
    assert refused.status_code == 403 and "later month" in refused.json()["detail"]
    assert call("get", "/api/reports/monthly/2026-03/deck", accountant).status_code == 404  # allowed through; none built yet


def test_a_key_past_its_last_day_no_longer_signs_in(call):
    contractor = make(call, "contractor", stops_on=datetime.now(timezone.utc).date().isoformat())
    assert call("get", "/api/me", contractor).status_code == 200
    with psycopg.connect(DSN, autocommit=True) as conn:
        conn.execute("update api_key set stops_on = current_date - 2 where label = 'contractor'")
    assert call("get", "/api/me", contractor).status_code == 401
    listed = {k["label"]: k for k in call("get", "/api/access").json()["keys"]}
    assert listed["contractor"]["stops_on"] and listed["wall screen"]["downloads"] is False and listed["accountant"]["reports_from"] == "2026-03"
    assert listed["contractor"]["expired"] is True and listed["accountant"]["expired"] is False


def test_a_last_day_in_the_past_and_a_bad_month_are_refused(call):
    past = call("post", "/api/access/keys", json={"label": "x", "stops_on": "2020-01-01"})
    assert past.status_code == 422 and past.json()["detail"] == "That last day has already passed."
    assert call("post", "/api/access/keys", json={"label": "x", "reports_from": "2026-13"}).status_code == 422


def test_a_key_without_downloads_cannot_have_the_deck_mailed_somewhere(call):
    """It saved any address, and the daily sender mailed the client's deck to it."""
    screen = call("post", "/api/access/keys", json={"label": "lobby screen", "role": "operator", "downloads": False}).json()["key"]
    body = {"email": "screen@example.com", "day_of_month": 3, "enabled": True}
    for path, payload in (("/api/reports/schedule", body), ("/api/reports/schedule/test", None)):
        refused = call("post", path, screen, **({"json": payload} if payload else {}))
        assert refused.status_code == 403 and refused.json()["detail"] == "Downloads are off for this key.", refused.text
    assert call("post", "/api/reports/schedule", json=body).status_code == 200

def _evening_in_los_angeles(monkeypatch):
    """Friday 1 January 2027, 20:07 in Los Angeles, which is already the 2nd in UTC."""
    class Evening(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2027, 1, 2, 4, 7, tzinfo=timezone.utc).astimezone(tz)

    monkeypatch.setattr(access_rules, "datetime", Evening)


@pytest.mark.parametrize("zone,allowed", [("America/Los_Angeles", True), ("Asia/Manila", False), (None, False), ("Not/AZone", False)])
def test_a_keys_last_day_is_the_day_of_the_zone_it_was_chosen_in(zone, allowed, monkeypatch):
    _evening_in_los_angeles(monkeypatch)
    assert access_rules.check(key(stops_on="2027-01-01", stops_zone=zone), access_rules.USE).allowed is allowed


def test_a_key_ending_today_where_it_is_made_can_be_made_and_works_that_evening(call, monkeypatch):
    _evening_in_los_angeles(monkeypatch)
    assert call("post", "/api/access/keys", json={"label": "utc today", "stops_on": "2027-01-01"}).status_code == 422
    made = make(call, "tonight", stops_on="2027-01-01", time_zone="America/Los_Angeles")
    assert call("get", "/api/me", made).status_code == 200
    listed = {k["label"]: k for k in call("get", "/api/access").json()["keys"]}
    assert listed["tonight"]["expired"] is False
