"""Any platform in the registry, from the connect request to the figures the clock writes."""
from __future__ import annotations

import asyncio
import dataclasses
import json
import os
import sys
import uuid
from contextlib import AsyncExitStack
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

psycopg = pytest.importorskip("psycopg", reason="psycopg not installed")
httpx = pytest.importorskip("httpx")
pytest.importorskip("fastapi")
pytest.importorskip("asyncpg")

DSN = os.environ.get("ANALYTICS_TEST_DSN", "postgresql://analytics:analytics@127.0.0.1:5433/analytics")


def _reachable() -> bool:
    try:
        with psycopg.connect(DSN, connect_timeout=3):
            return True
    except Exception:
        return False


pytestmark = pytest.mark.skipif(not _reachable(), reason="Postgres not reachable, run docker compose up -d")

from app.api.auth import generate_key, hash_key  # noqa: E402
from app.connectors import stored  # noqa: E402
from app.connectors.base import AuthRevoked, CanonicalPoint, FetchResult, RateLimited  # noqa: E402
from app.connectors.registry import registry  # noqa: E402
from app.crypto import CredentialCipher, generate_key as generate_crypto_key  # noqa: E402
from app.sync import clock  # noqa: E402

CREDENTIAL_KEYS = "1:%s" % generate_crypto_key()
GUID = "3fa85f64-5717-4562-b3fc-2c963f66afa6"

#: What a person could type for each platform: the right shape, and not a real secret.
TYPED = {
    "amazon_sp_api": {"marketplace_ids": "ATVPDKIKX0DER", "client_id": "amzn1.client", "client_secret": "s", "refresh_token": "Atzr|r"},
    "autotask": {"username": "api@example.com", "secret": "s", "integration_code": "A" * 27},
    "connectwise": {"api_url": "https://na.myconnectwise.net/v4_6_release/apis/3.0", "company_id": "acme", "public_key": "p", "private_key": "s", "client_id": GUID},
    "ga4": {"property_id": "123456789", "access_token": "t"},
    "gbp": {"location_id": "123456789", "access_token": "t"},
    "google_ads": {"customer_id": "1234567890", "access_token": "t"},
    "gsc": {"site_url": "sc-domain:example.com", "access_token": "t"},
    "harvest": {"account_id": "12345", "currency": "USD", "contact": "ops@example.com", "access_token": "t"},
    "lazada": {"app_key": "100", "app_secret": "s", "country": "ph", "access_token": "t", "refresh_token": "r"},
    "meta": {"ad_account_id": "1234567890", "access_token": "t"},
    "msgraph": {"tenant_id": GUID, "client_id": GUID, "client_secret": "s", "site_id": "example.sharepoint.com,%s,%s" % (GUID, GUID), "list_id": GUID},
    "ninjaone": {"client_id": "c", "client_secret": "s", "epoch_unit": "seconds", "base_url": "https://app.ninjarmm.com"},
    "odoo": {"base_url": "https://example.odoo.com", "database": "", "api_key": "k"},
    "quickbooks": {"realm_id": "1234567890", "access_token": "t"},
    "salesforce": {"instance_url": "https://acme.my.salesforce.com", "currency": "USD", "client_id": "c", "client_secret": "s", "refresh_token": "r"},
    "shopee": {"partner_id": "1000", "partner_key": "k", "shop_id": "2000", "access_token": "t", "refresh_token": "r"},
    "servicem8": {"api_key": "k"},
    "servicetitan": {"tenant_id": "1234567", "client_id": "c", "client_secret": "s", "app_key": "a"},
    "shopmonkey": {"currency": "USD", "access_token": "t"},
    "square": {"location_id": "LOC123", "access_token": "t"},
    "tiktok": {"advertiser_id": "1234567890", "access_token": "t"},
    "tiktok_shop": {"app_key": "appkey1", "app_secret": "s", "shop_cipher": "GCP_abc", "access_token": "t", "refresh_token": "r"},
    "xero": {"tenant_id": GUID, "access_token": "t"},
}


@pytest.mark.parametrize("platform", sorted(set(registry.platforms()) - {"shopify"}))
def test_every_registered_platform_builds_from_exactly_the_fields_its_form_asks_for(platform, monkeypatch):
    monkeypatch.setenv("ALLOW_PRIVATE_CONNECTOR_HOSTS", "1")
    values = stored.clean_fields(platform, TYPED[platform])
    connector = stored.build(platform, "", values)
    try:
        assert connector.platform == platform and connector.external_account
        assert set(connector.rotated_credentials()) <= {f.key for f in registry.get(platform).credential_fields}, "only the form's own fields are stored back"
    finally:
        asyncio.run(connector.aclose())


@pytest.mark.parametrize("address", ["http://example.com", "https://127.0.0.1", "https://10.0.0.8:8069", "https://169.254.169.254", "https://[::1]", "https://localhost"])
def test_a_server_address_inside_the_host_network_is_refused(address, monkeypatch):
    monkeypatch.delenv("ALLOW_PRIVATE_CONNECTOR_HOSTS", raising=False)
    with pytest.raises(stored.BadCredentials):
        stored.check_address(address)


class FakePlatform:
    """Stands in for the Odoo connector: a credential it can refuse, a day of figures, and a token it renews."""

    platform = "odoo"
    seen: list = []
    mid_run: list = []
    stored_now = None

    def __init__(self, **values):
        self.values = values
        self.closed = False
        self.external_account = values["base_url"] + "/" + values.get("database", "")
        FakePlatform.seen.append(self)

    async def verify(self):
        if self.values["api_key"].startswith("busy"):
            if self.values["api_key"] == "busy-after-renewing":
                self.window = None  # the token was renewed before the platform said it was busy
            raise RateLimited(detail="try later")
        if self.values["api_key"] == "wrong":
            raise AuthRevoked("the key was refused")
        return "an Odoo server"

    async def fetch(self, *, window_start, window_end, cursor=None):
        if self.values["api_key"] == "stops-working":
            raise AuthRevoked("the key was withdrawn")
        if self.values["api_key"] == "vendor-down":
            raise RateLimited(detail="transport failure")
        if self.values["api_key"] == "renews-mid-run":
            self.window = (window_start, window_end)
            await self.keeper()
            FakePlatform.mid_run.append(FakePlatform.stored_now())
            raise AuthRevoked("cut off after the renewal")
        self.window = (window_start, window_end)
        yield FetchResult(points=[CanonicalPoint("orders", datetime.now(timezone.utc).date(), 7)], api_calls=1)

    def rotated_credentials(self):
        return {"api_key": "renewed-key"} if hasattr(self, "window") else {}

    async def aclose(self):
        self.closed = True


@pytest.fixture(scope="module")
def world():
    tenant, keys = str(uuid.uuid4()), {"admin": generate_key(), "operator": generate_key(), "viewer": generate_key()}
    with psycopg.connect(DSN, autocommit=True) as conn, conn.cursor() as cur:
        cur.execute("drop schema if exists public cascade; create schema public")
        for name in ("001_init.sql", "002_control_plane.sql", "003_api_keys.sql", "004_observability.sql", "053_key_limits.sql", "081_api_key_zone.sql", "068_sync_failure_spacing.sql"):
            cur.execute((ROOT / "migrations" / name).read_text(encoding="utf-8"))
        cur.execute("select set_config('app.tenant_id', %s, false)", (tenant,))
        cur.execute("insert into tenant (id, slug, name) values (%s, 'many', 'many')", (tenant,))
        cur.execute("select set_config('app.tenant_id', '', false)")
        for role, raw in keys.items():
            cur.execute("insert into api_key (tenant_id, key_hash, label, role) values (%s, %s, %s, %s)", (tenant, hash_key(raw), role, role))
    return {"tenant": tenant, "keys": keys}


@pytest.fixture(scope="module")
def client(world):
    os.environ["DATABASE_URL"] = DSN
    os.environ.setdefault("DASHBOARD_ORIGIN", "http://localhost:3000")
    from app.api.main import app as fastapi_app

    loop = asyncio.new_event_loop()
    c = httpx.AsyncClient(transport=httpx.ASGITransport(app=fastapi_app), base_url="http://test")
    stack = AsyncExitStack()
    loop.run_until_complete(stack.enter_async_context(fastapi_app.router.lifespan_context(fastapi_app)))
    yield loop, c, fastapi_app
    loop.run_until_complete(stack.aclose())
    loop.run_until_complete(c.aclose())
    loop.close()


@pytest.fixture(autouse=True)
def fake_platform(monkeypatch):
    FakePlatform.seen = []
    monkeypatch.setitem(registry._specs, "odoo", dataclasses.replace(registry.get("odoo"), factory=FakePlatform))
    monkeypatch.setenv("CREDENTIAL_KEYS", CREDENTIAL_KEYS)
    monkeypatch.setenv("ALLOW_PRIVATE_CONNECTOR_HOSTS", "1")


def call(client, world, method, url, role="admin", **kw):
    loop, c, _ = client
    return loop.run_until_complete(getattr(c, method)(url, headers={"Authorization": "Bearer %s" % world["keys"][role]}, **kw))


def rows(world, sql, *args):
    with psycopg.connect(DSN, autocommit=True) as conn, conn.cursor() as cur:
        cur.execute("select set_config('app.tenant_id', %s, false)", (world["tenant"],))
        cur.execute(sql, args)
        return cur.fetchall() if cur.description else []


def test_the_form_is_listed_from_the_registry(client, world):
    listed = {p["platform"]: p for p in call(client, world, "get", "/api/platforms").json()["platforms"]}
    assert set(listed) == set(registry.platforms()) and {"xero", "amazon_sp_api", "lazada", "shopee", "tiktok_shop"} <= set(listed)
    assert [f["key"] for f in listed["xero"]["fields"]] == ["tenant_id", "client_id", "client_secret", "code", "refresh_token", "access_token"]
    assert call(client, world, "get", "/api/platforms", role="operator").status_code == 403


@pytest.mark.parametrize("platform, credentials, code", [
    ("faxmachine", {}, 404),
    ("shopify", {}, 409),
    ("odoo", {"base_url": "https://example.odoo.com"}, 422),
    ("odoo", {"base_url": "https://example.odoo.com", "api_key": "k", "shell": "rm"}, 422),
    ("odoo", {"base_url": "https://example.odoo.com", "api_key": "wrong"}, 422),
])
def test_what_cannot_be_connected_is_refused_and_nothing_is_kept(client, world, platform, credentials, code):
    before = rows(world, "select count(*) from platform_connection")
    r = call(client, world, "post", "/api/platforms/%s/connections" % platform, json={"credentials": credentials})
    assert r.status_code == code, r.text
    assert rows(world, "select count(*) from platform_connection") == before
    assert all(made.closed for made in FakePlatform.seen)


def test_a_connected_platform_is_scheduled_read_by_the_clock_and_keeps_its_renewed_token(client, world):
    body = {"credentials": {"base_url": "https://example.odoo.com", "database": "proof", "api_key": "first-key"}, "name": "Books"}
    r = call(client, world, "post", "/api/platforms/odoo/connections", json=body)
    assert r.status_code == 201, r.text
    cid = r.json()["id"]
    assert rows(world, "select platform, external_account, display_name from platform_connection where id = %s", cid) == [("odoo", "https://example.odoo.com/proof", "Books")]
    assert rows(world, "select count(*) from sync_schedule where connection_id = %s", cid) == [(1,)]
    stored_blob = bytes(rows(world, "select credentials_enc from platform_connection where id = %s", cid)[0][0])
    assert b"first-key" not in stored_blob
    assert call(client, world, "post", "/api/platforms/odoo/connections", json=body).status_code == 409

    loop, _, app = client
    outcomes = loop.run_until_complete(app.state.run_due())
    assert [o.status for o in outcomes] == ["succeeded"]
    assert rows(world, "select value_numeric from metric_snapshot where connection_id = %s and metric_key = 'orders'", cid) == [(7,)]
    start, end = FakePlatform.seen[-1].window
    assert (end - start).days == 62, "the first read takes all of last month on any day"
    blob = bytes(rows(world, "select credentials_enc from platform_connection where id = %s", cid)[0][0])
    kept = json.loads(CredentialCipher().decrypt(blob, CredentialCipher.aad(world["tenant"], cid, "odoo")).reveal())
    assert kept == {"base_url": "https://example.odoo.com", "database": "proof", "api_key": "renewed-key"}

    rows(world, "update sync_schedule set next_run_at = now() where connection_id = %s", cid)
    loop.run_until_complete(app.state.run_due())
    start, end = FakePlatform.seen[-1].window
    assert (end - start).days == 3 and FakePlatform.seen[-1].values["api_key"] == "renewed-key"

    # the first read of a new day takes the long window again, so a late refund or edit lands
    rows(world, "update sync_schedule set next_run_at = now(), last_succeeded_at = now() - interval '1 day' where connection_id = %s", cid)
    loop.run_until_complete(app.state.run_due())
    start, end = FakePlatform.seen[-1].window
    assert (end - start).days == 62

    # a long stretch with no read, as after a pause or a disconnection: the next one reaches back over all of it
    rows(world, "update sync_schedule set next_run_at = now(), last_succeeded_at = now() - interval '100 days' where connection_id = %s", cid)
    loop.run_until_complete(app.state.run_due())
    start, end = FakePlatform.seen[-1].window
    assert (end - start).days == 103

    assert call(client, world, "post", "/api/sync", json={"connection_id": cid, "days": 7}).status_code == 202


def test_a_paused_connection_is_disconnected_reconnected_and_given_a_new_token(client, world):
    body = {"credentials": {"base_url": "https://second.odoo.com", "api_key": "one"}}
    cid = call(client, world, "post", "/api/platforms/odoo/connections", json=body).json()["id"]
    listed = call(client, world, "get", "/api/access").json()["connections"]
    assert {"id": cid, "platform": "odoo", "account": "https://second.odoo.com/", "name": None, "notice": None} in listed

    pause = "update sync_schedule set enabled = false, consecutive_failures = 8, paused_reason = 'it failed 8 times in a row' where connection_id = %s"
    state = "select enabled, consecutive_failures, paused_reason from sync_schedule where connection_id = %s"
    rows(world, pause, cid)
    replace = "/api/platforms/connections/%s/credentials" % cid
    other = call(client, world, "post", replace, json={"credentials": {"base_url": "https://third.odoo.com", "api_key": "two"}})
    assert other.status_code == 422 and "second.odoo.com" in other.json()["detail"]
    assert rows(world, state, cid) == [(False, 8, "it failed 8 times in a row")]
    assert call(client, world, "post", replace, role="operator", json=body).status_code == 403
    assert call(client, world, "post", replace, json={"credentials": {"base_url": "https://second.odoo.com", "api_key": "two"}}).status_code == 200
    assert rows(world, state, cid) == [(True, 0, None)]

    gone = call(client, world, "post", "/api/access/connections/%s/disconnect" % cid)
    assert gone.status_code == 200 and gone.json()["figures_kept"] is False
    assert rows(world, "select count(*) from platform_connection where id = %s", cid) == [(0,)]
    for bad in ("not-an-id", str(uuid.uuid4())):
        assert call(client, world, "post", "/api/platforms/connections/%s/credentials" % bad, json=body).status_code == 404


def test_a_new_token_typed_alone_keeps_the_setting_its_box_was_left_empty_for(client, world):
    body = {"credentials": {"base_url": "https://kept.odoo.com", "database": "books", "api_key": "first-key"}}
    r = call(client, world, "post", "/api/platforms/odoo/connections", json=body)
    assert r.status_code == 201, r.text
    cid = r.json()["id"]
    r = call(client, world, "post", "/api/platforms/connections/%s/credentials" % cid, json={"credentials": {"base_url": "https://kept.odoo.com", "api_key": "second-key", "database": ""}})
    assert r.status_code == 200, r.text
    blob = bytes(rows(world, "select credentials_enc from platform_connection where id = %s", cid)[0][0])
    kept = json.loads(CredentialCipher().decrypt(blob, CredentialCipher.aad(world["tenant"], cid, "odoo")).reveal())
    assert kept == {"base_url": "https://kept.odoo.com", "database": "books", "api_key": "second-key"}


def test_a_new_key_alone_keeps_the_server_address_the_hub_holds(client, world):
    body = {"credentials": {"base_url": "https://held.odoo.com", "api_key": "first-key"}}
    cid = call(client, world, "post", "/api/platforms/odoo/connections", json=body).json()["id"]
    r = call(client, world, "post", "/api/platforms/connections/%s/credentials" % cid, json={"credentials": {"base_url": "", "api_key": "second-key"}})
    assert r.status_code == 200, r.text
    blob = bytes(rows(world, "select credentials_enc from platform_connection where id = %s", cid)[0][0])
    kept = json.loads(CredentialCipher().decrypt(blob, CredentialCipher.aad(world["tenant"], cid, "odoo")).reveal())
    assert kept == {"base_url": "https://held.odoo.com", "api_key": "second-key"}
    # a secret is never taken from what is held
    r = call(client, world, "post", "/api/platforms/connections/%s/credentials" % cid, json={"credentials": {"base_url": "", "api_key": ""}})
    assert r.status_code == 422, r.text


def test_an_account_with_saved_figures_comes_back_on_its_own_row(client, world):
    body = {"credentials": {"base_url": "https://kept.odoo.com", "api_key": "one"}}
    cid = call(client, world, "post", "/api/platforms/odoo/connections", json=body).json()["id"]
    loop, _, app = client
    loop.run_until_complete(app.state.run_due())
    assert call(client, world, "post", "/api/access/connections/%s/disconnect" % cid).json()["figures_kept"] is True
    again = call(client, world, "post", "/api/platforms/odoo/connections", json=body)
    assert again.status_code == 201 and again.json()["id"] == cid
    assert rows(world, "select status from platform_connection where id = %s", cid) == [("active",)]
    assert rows(world, "select enabled from sync_schedule where connection_id = %s", cid) == [(True,)]


def hourly_turns(client, world, cid, turns):
    """The clock reading one connection this many times, each an hour after the last."""
    loop, _, app = client
    for _ in range(turns):
        rows(world, "update sync_schedule set next_run_at = now(), last_failed_at = now() - interval '1 hour' where connection_id = %s", cid)
        loop.run_until_complete(app.state.run_due())


def test_a_platform_that_is_down_for_a_working_day_is_still_read_when_it_is_back(client, world):
    down, revoked = connect(client, world, "https://down.odoo.com", "vendor-down"), connect(client, world, "https://revoked.odoo.com", "stops-working")
    hourly_turns(client, world, down, 12)
    assert rows(world, STATE, down) == [(True, 12, None)]
    hourly_turns(client, world, revoked, 8)
    assert rows(world, STATE, revoked) == [(False, 8, "it failed 8 times in a row")], "a key that is refused still stops after eight"
    # three days of it and the schedule stops, saying how many
    rows(world, "update sync_schedule set consecutive_failures = 71 where connection_id = %s", down)
    hourly_turns(client, world, down, 1)
    assert rows(world, STATE, down) == [(False, 72, "it failed 72 times in a row")]
    rows(world, "delete from platform_connection where id in (%s, %s)", down, revoked)


PAUSE = "update sync_schedule set enabled = false, consecutive_failures = 8, paused_reason = 'it failed 8 times in a row' where connection_id = %s"
STATE = "select enabled, consecutive_failures, paused_reason from sync_schedule where connection_id = %s"
RUNNING = (True, 0, None)


def connect(client, world, address, api_key="one"):
    body = {"credentials": {"base_url": address, "api_key": api_key}}
    made = call(client, world, "post", "/api/platforms/odoo/connections", json=body)
    assert made.status_code == 201, made.text
    return made.json()["id"]


def paused_reason(client, world, cid):
    listed = call(client, world, "get", "/api/connections", role="viewer").json()["connections"]
    return next(c["paused_reason"] for c in listed if c["id"] == cid)


def test_a_sample_store_is_never_queued_for_the_clock_and_says_nothing_of_a_pause(client, world):
    """Its address is under .invalid, which never resolves, so a clock that took it would fail until it paused and then tell every visitor."""
    cid = str(uuid.uuid4())
    rows(world, "insert into platform_connection (id, tenant_id, platform, external_account, display_name, credentials_enc, scopes) "
                "values (%s, %s, 'shopify', 'demo-store.INVALID', 'Sample store', %s, %s)", cid, world["tenant"], b"sample", ["read_orders"])
    loop, _, app = client
    loop.run_until_complete(app.state.run_due())
    assert rows(world, "select count(*) from sync_schedule where connection_id = %s", cid) == [(0,)]

    # a row an earlier version made: it is not announced while paused, and not taken while on
    rows(world, "insert into sync_schedule (connection_id, tenant_id, cadence_seconds) values (%s, %s, 3600)", cid, world["tenant"])
    rows(world, PAUSE, cid)
    assert paused_reason(client, world, cid) is None
    rows(world, "update sync_schedule set enabled = true, consecutive_failures = 0, paused_reason = null, next_run_at = now() where connection_id = %s", cid)
    loop.run_until_complete(app.state.run_due())
    assert rows(world, "select consecutive_failures, next_run_at <= now() from sync_schedule where connection_id = %s", cid) == [(0, True)]
    rows(world, "delete from platform_connection where id = %s", cid)


def test_a_paused_schedule_is_said_on_the_connection_and_resumed_by_a_key_that_may_sync(client, world):
    cid = connect(client, world, "https://paused.odoo.com")
    assert paused_reason(client, world, cid) is None
    rows(world, PAUSE, cid)
    assert paused_reason(client, world, cid) == "it failed 8 times in a row"

    resume = "/api/connections/%s/resume" % cid
    assert call(client, world, "post", resume, role="viewer").status_code == 403
    assert rows(world, STATE, cid)[0][0] is False
    assert call(client, world, "post", resume, role="operator").status_code == 200
    assert rows(world, STATE, cid) == [RUNNING]
    assert rows(world, "select next_run_at <= now() from sync_schedule where connection_id = %s", cid) == [(True,)]
    assert paused_reason(client, world, cid) is None

    for unknown in ("not-an-id", str(uuid.uuid4())):
        assert call(client, world, "post", "/api/connections/%s/resume" % unknown).status_code == 404
    rows(world, "update platform_connection set status = 'revoked' where id = %s", cid)
    rows(world, PAUSE, cid)
    refused = call(client, world, "post", resume)
    assert refused.status_code == 409 and rows(world, STATE, cid)[0][0] is False
    assert paused_reason(client, world, cid) is None  # nothing to resume on a disconnected one


def test_a_sync_by_hand_that_works_switches_the_schedule_back_on(client, world):
    good, bad = connect(client, world, "https://back.odoo.com"), connect(client, world, "https://still.odoo.com", "stops-working")
    for cid in (good, bad):
        rows(world, PAUSE, cid)
        assert call(client, world, "post", "/api/sync", role="operator", json={"connection_id": cid, "days": 7}).status_code == 202
    assert rows(world, STATE, good) == [RUNNING]
    assert rows(world, STATE, bad) == [(False, 8, "it failed 8 times in a row")]
    assert rows(world, "select last_succeeded_at from sync_schedule where connection_id = %s", good) == [(None,)], "the clock's first read still takes the month"


def test_a_turn_after_a_gap_reads_no_further_back_than_the_platform_serves():
    today = date(2026, 12, 31)
    reach = registry.max_backfill_days("shopify")
    assert reach and clock.window_days("shopify", date(2026, 1, 1), today) == reach
    assert clock.window_days("shopify", today, today) == 3
    assert clock.window_days("odoo", date(2024, 1, 1), today) == (registry.max_backfill_days("odoo") or clock.LONGEST_WINDOW_DAYS)


def kept_of(world, cid):
    blob = bytes(rows(world, "select credentials_enc from platform_connection where id = %s", cid)[0][0])
    return json.loads(CredentialCipher().decrypt(blob, CredentialCipher.aad(world["tenant"], cid, "odoo")).reveal())


def test_a_check_that_renewed_the_token_and_then_met_a_busy_platform_keeps_the_new_one(client, world):
    plain = {"credentials": {"base_url": "https://busy.odoo.com", "api_key": "busy"}}
    assert call(client, world, "post", "/api/platforms/odoo/connections", json=plain).status_code == 424
    renewed = {"credentials": {"base_url": "https://busy.odoo.com", "api_key": "busy-after-renewing"}}
    r = call(client, world, "post", "/api/platforms/odoo/connections", json=renewed)
    assert r.status_code == 201, r.text
    assert kept_of(world, r.json()["id"])["api_key"] == "renewed-key"


def test_a_token_renewed_during_a_scheduled_read_is_stored_before_the_read_ends(client, world, monkeypatch):
    body = {"credentials": {"base_url": "https://midrun.odoo.com", "api_key": "renews-mid-run"}}
    cid = call(client, world, "post", "/api/platforms/odoo/connections", json=body).json()["id"]

    async def nothing(*args, **kwargs):
        return False

    monkeypatch.setattr(clock, "keep_rotated", nothing)  # only the store made at the moment of renewal is left
    monkeypatch.setattr(FakePlatform, "mid_run", [])
    monkeypatch.setattr(FakePlatform, "stored_now", staticmethod(lambda: kept_of(world, cid)["api_key"]))
    rows(world, "update sync_schedule set next_run_at = now() + interval '1 day' where connection_id <> %s", cid)
    client[0].run_until_complete(client[2].state.run_due())
    assert FakePlatform.mid_run == ["renewed-key"]


def test_a_store_that_moved_to_a_new_address_keeps_its_connection_and_its_figures(client, world):
    body = {"credentials": {"base_url": "https://old-place.odoo.com", "database": "books", "api_key": "one"}}
    cid = call(client, world, "post", "/api/platforms/odoo/connections", json=body).json()["id"]
    replace = "/api/platforms/connections/%s/credentials" % cid
    moved = {"credentials": {"base_url": "https://new-place.odoo.com", "database": "books", "api_key": "one"}}
    refused = call(client, world, "post", replace, json=moved)
    assert refused.status_code == 422 and "same store at a new address" in refused.json()["detail"], refused.text
    assert rows(world, "select external_account from platform_connection where id = %s", cid) == [("https://old-place.odoo.com/books",)]
    taken = call(client, world, "post", replace, json={**moved, "same_store": True})
    assert taken.status_code == 200, taken.text
    assert rows(world, "select external_account, status from platform_connection where id = %s", cid) == [("https://new-place.odoo.com/books", "active")]
    other = call(client, world, "post", "/api/platforms/odoo/connections", json=body).json()["id"]
    back = call(client, world, "post", "/api/platforms/connections/%s/credentials" % other, json={**moved, "same_store": True})
    assert back.status_code == 409 and "its own entry" in back.json()["detail"], back.text
    listed = call(client, world, "get", "/api/platforms").json()["platforms"]
    assert [p["platform"] for p in listed if p["movable"]] == ["odoo", "salesforce"]


def test_a_box_that_is_needed_with_others_says_so_and_not_optional(client, world):
    listed = {p["platform"]: {f["key"]: f["note"] for f in p["fields"]} for p in call(client, world, "get", "/api/platforms").json()["platforms"]}
    assert listed["ga4"] == {"property_id": None, "client_id": "needed unless you paste only an access token", "client_secret": "needed unless you paste only an access token",
                             "code": "this or a refresh token", "refresh_token": "this or a code", "access_token": "on its own, for a short trial"}
    assert listed["quickbooks"]["refresh_token"] == "needed unless you paste only an access token" and listed["xero"]["tenant_id"] == "leave empty with a code"
    assert set(listed["odoo"].values()) == {None}, "a box that really can be left empty keeps saying optional"
    renewing = [p for p in registry.platforms() if registry.get(p).renews is not None]
    assert renewing and all(listed[p][f.key] for p in renewing for f in registry.get(p).credential_fields if f.optional)
