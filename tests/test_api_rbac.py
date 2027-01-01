"""The API layer, proven against real Postgres with real RLS.

WHAT THIS FILE IS FOR. Two questions the listing asks directly:

  "Twenty clients use the same application. How would you make sure Client A can
   never access Client B's data, even if someone MANUALLY MODIFIES an API request?"

  "Role-based access control."

Both are answered here by attacking the running application rather than by
asserting a policy exists. A viewer token tries to POST a sync. Tenant A's token
asks for tenant B's connection by id, which is the manual-modification case exactly.
A revoked key tries to keep working.

THE CONTROL CASES ARE THE LOAD-BEARING HALF. An API that returned 403 to everything
would pass every negative test in here, so each denial is paired with the same
request succeeding for the role that should have it.
"""
from __future__ import annotations

import asyncio
import dataclasses
import json
import os
import sys
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

psycopg = pytest.importorskip("psycopg", reason="psycopg not installed")
httpx = pytest.importorskip("httpx")
pytest.importorskip("fastapi")
pytest.importorskip("asyncpg")

DSN = os.environ.get(
    "ANALYTICS_TEST_DSN", "postgresql://analytics:analytics@127.0.0.1:5433/analytics"
)


def _reachable() -> bool:
    try:
        with psycopg.connect(DSN, connect_timeout=3):
            return True
    except Exception:
        return False


pytestmark = pytest.mark.skipif(
    not _reachable(), reason="Postgres not reachable, run docker compose up -d"
)

from app.api.auth import Role, generate_key, hash_key  # noqa: E402
from app.connectors.base import CanonicalPoint, FetchResult  # noqa: E402
from app.connectors.registry import registry  # noqa: E402
from app.crypto import CredentialCipher, generate_key as generate_crypto_key  # noqa: E402

CREDENTIAL_KEYS = "1:" + generate_crypto_key()


class FakeShop:
    """Stands where ShopifyConnector does, so no request leaves the machine. Records what it was built with and asked for."""

    made: list["FakeShop"] = []

    def __init__(self, *, shop_domain, access_token):
        self.shop_domain, self.access_token = shop_domain, access_token
        self.window = None
        self.closed = False
        FakeShop.made.append(self)

    async def fetch(self, *, window_start, window_end, cursor=None):
        self.window = (window_start, window_end)
        yield FetchResult(points=[CanonicalPoint("orders", datetime.now(timezone.utc).date(), 41)], api_calls=1)

    async def aclose(self):
        self.closed = True


@pytest.fixture(autouse=True)
def fake_shop(monkeypatch):
    import app.api.main as main

    FakeShop.made = []
    monkeypatch.setitem(registry._specs, "shopify", dataclasses.replace(registry.get("shopify"), factory=FakeShop))
    monkeypatch.setenv("CREDENTIAL_KEYS", CREDENTIAL_KEYS)
    return FakeShop


@pytest.fixture(scope="module")
def seeded():
    """Two tenants, one connection and one snapshot each, and four API keys.

    Applies the four migrations the API needs to a scratch public schema, so this suite never
    depends on the order pytest happens to run files in.
    """
    keys = {
        "a_viewer": generate_key(),
        "a_operator": generate_key(),
        "a_admin": generate_key(),
        "b_admin": generate_key(),
        "revoked": generate_key(),
    }
    a, b = uuid.uuid4(), uuid.uuid4()
    conn_ids: dict[str, str] = {}

    with psycopg.connect(DSN, autocommit=True) as conn, conn.cursor() as cur:
        cur.execute("drop schema if exists public cascade")
        cur.execute("create schema public")
        # 004 gives sync_worker the schema, which Sync Now needs to read the credential and record the run
        for name in ("001_init.sql", "002_control_plane.sql", "003_api_keys.sql", "004_observability.sql"):
            cur.execute((ROOT / "migrations" / name).read_text(encoding="utf-8"))

        for tid, slug in ((a, "tenant-a"), (b, "tenant-b")):
            cur.execute("select set_config('app.tenant_id', %s, false)", (str(tid),))
            cur.execute("insert into tenant (id, slug, name) values (%s,%s,%s)",
                        (tid, slug, slug.upper()))
            cur.execute(
                """insert into platform_connection
                       (tenant_id, platform, external_account, credentials_enc)
                   values (%s,'shopify',%s,%s) returning id""",
                (tid, "%s.myshopify.com" % slug, b"ciphertext"),
            )
            cid = cur.fetchone()[0]
            conn_ids[slug] = str(cid)
            cipher = CredentialCipher({1: __import__("base64").urlsafe_b64decode(CREDENTIAL_KEYS[2:] + "=")})
            blob = cipher.encrypt(json.dumps({"access_token": "token-of-" + slug}), CredentialCipher.aad(str(tid), str(cid), "shopify"))
            cur.execute("update platform_connection set credentials_enc = %s where id = %s", (blob, cid))
            cur.execute(
                """insert into metric_snapshot
                       (tenant_id, connection_id, metric_key, observed_on,
                        value_numeric, currency)
                   values (%s,%s,'gross_sales', current_date - 1, %s,'USD')""",
                (tid, cid, 111 if slug == "tenant-a" else 222),
            )

        cur.execute("select set_config('app.tenant_id', '', false)")
        for label, raw, tid, role, revoked in (
            ("a_viewer", keys["a_viewer"], a, "viewer", None),
            ("a_operator", keys["a_operator"], a, "operator", None),
            ("a_admin", keys["a_admin"], a, "admin", None),
            ("b_admin", keys["b_admin"], b, "admin", None),
            ("revoked", keys["revoked"], a, "admin", "now()"),
        ):
            cur.execute(
                "insert into api_key (tenant_id, key_hash, label, role, revoked_at) "
                "values (%s,%s,%s,%s,%s)",
                (tid, hash_key(raw), label, role,
                 None if revoked is None else __import__("datetime").datetime.now()),
            )

    return {"keys": keys, "tenants": {"a": str(a), "b": str(b)},
            "connections": conn_ids}


@pytest.fixture(scope="module")
def client(seeded):
    """The real app, over ASGI, with a real pool against the real database."""
    os.environ["DATABASE_URL"] = DSN.replace("postgresql://", "postgresql://")
    os.environ.setdefault("DASHBOARD_ORIGIN", "http://localhost:3000")

    from app.api.main import app as fastapi_app

    async def _make():
        transport = httpx.ASGITransport(app=fastapi_app)
        return httpx.AsyncClient(transport=transport, base_url="http://test")

    loop = asyncio.new_event_loop()
    c = loop.run_until_complete(_make())

    # LifespanManager equivalent, kept manual so the suite has no extra dependency.
    from contextlib import AsyncExitStack
    stack = AsyncExitStack()

    async def _start():
        await stack.enter_async_context(fastapi_app.router.lifespan_context(fastapi_app))

    loop.run_until_complete(_start())
    yield loop, c
    loop.run_until_complete(stack.aclose())
    loop.run_until_complete(c.aclose())
    loop.close()


def call(client, method, url, key=None, **kw):
    loop, c = client
    headers = kw.pop("headers", {})
    if key:
        headers["Authorization"] = "Bearer %s" % key
    return loop.run_until_complete(getattr(c, method)(url, headers=headers, **kw))


# ------------------------------------------------------------------ auth basics

def test_health_needs_no_credentials(client):
    assert call(client, "get", "/health").status_code == 200


def test_kpis_without_a_token_is_401(client):
    assert call(client, "get", "/api/kpis?days=7").status_code == 401


def test_kpis_with_a_bogus_token_is_401(client, seeded):
    r = call(client, "get", "/api/kpis?days=7", key="aah_not_a_real_key")
    assert r.status_code == 401


def test_a_revoked_key_stops_working(client, seeded):
    r = call(client, "get", "/api/kpis?days=7", key=seeded["keys"]["revoked"])
    assert r.status_code == 401


def test_a_valid_viewer_can_read(client, seeded):
    """The control for all three tests above. Without it, an API that rejected
    everything would look perfectly secure."""
    r = call(client, "get", "/api/kpis?days=7", key=seeded["keys"]["a_viewer"])
    assert r.status_code == 200, r.text
    assert r.json()["window_days"] == 7


# ------------------------------------------------------------------------ RBAC

@pytest.mark.parametrize("key, role", [("a_viewer", "viewer"), ("a_operator", "operator"), ("a_admin", "admin")])
def test_me_names_the_role_of_the_key(client, seeded, key, role):
    r = call(client, "get", "/api/me", key=seeded["keys"][key])
    slug = "tenant-b" if key.startswith("b_") else "tenant-a"
    assert r.status_code == 200 and r.json() == {"role": role, "account": slug.upper(), "slug": slug, "downloads": True, "reports_from": None}


def test_me_refuses_a_key_that_is_not_accepted(client, seeded):
    assert call(client, "get", "/api/me", key=seeded["keys"]["revoked"]).status_code == 401

def test_viewer_may_not_trigger_a_sync(client, seeded):
    r = call(client, "post", "/api/sync",
             key=seeded["keys"]["a_viewer"],
             json={"connection_id": seeded["connections"]["tenant-a"], "days": 7})
    assert r.status_code == 403
    assert "viewer" in r.json()["detail"]


def test_operator_may_trigger_a_sync(client, seeded):
    """The paired control. A 403 for everyone is not access control."""
    r = call(client, "post", "/api/sync",
             key=seeded["keys"]["a_operator"],
             json={"connection_id": seeded["connections"]["tenant-a"], "days": 7})
    assert r.status_code == 202, r.text
    assert r.json()["accepted"] is True


# -------------------------------------------- Sync Now really starts the job

def _rows(sql, *args, tenant):
    with psycopg.connect(DSN, autocommit=True) as conn, conn.cursor() as cur:
        cur.execute("select set_config('app.tenant_id', %s, false)", (tenant,))
        cur.execute(sql, args)
        return cur.fetchall() if cur.description else []


def _sync(client, seeded, days=7, slug="tenant-a", key="a_operator"):
    return call(client, "post", "/api/sync", key=seeded["keys"][key], json={"connection_id": seeded["connections"][slug], "days": days})


def test_sync_now_runs_the_job_with_the_stored_credential(client, seeded, fake_shop):
    tenant, cid = seeded["tenants"]["a"], seeded["connections"]["tenant-a"]
    _rows("delete from sync_run where connection_id = %s", cid, tenant=tenant)
    r = _sync(client, seeded)
    assert r.status_code == 202, r.text
    shop = fake_shop.made[-1]
    assert (shop.shop_domain, shop.access_token) == ("tenant-a.myshopify.com", "token-of-tenant-a")
    # the end date is the first day not pulled, so today is inside the window
    assert shop.window == (datetime.now(timezone.utc).date() - timedelta(days=6), datetime.now(timezone.utc).date() + timedelta(days=1))
    assert shop.closed
    assert _rows("select trigger, status, rows_written from sync_run where connection_id = %s", cid, tenant=tenant) == [("manual", "succeeded", 1)]
    assert _rows("select value_numeric from metric_snapshot where connection_id = %s and metric_key = 'orders'", cid, tenant=tenant) == [(41,)]


def _refused(r, fake_shop, words):
    assert r.status_code == 409, r.text
    assert words in r.json()["detail"]
    assert fake_shop.made == [], "a refused sync must not start anything"


@pytest.mark.parametrize("change, undo, words", [
    ("platform = 'faxmachine'", "platform = 'shopify'", "no connector for faxmachine"),
    ("status = 'paused'", "status = 'active'", "not active"),
    ("credentials_enc = 'junk'::bytea", "credentials_enc = credentials_enc", "could not be read"),
])
def test_a_connection_this_server_cannot_sync_is_409(client, seeded, fake_shop, change, undo, words):
    tenant, cid = seeded["tenants"]["a"], seeded["connections"]["tenant-a"]
    before = _rows("select platform, status, credentials_enc from platform_connection where id = %s", cid, tenant=tenant)[0]
    _rows("update platform_connection set " + change + " where id = %s", cid, tenant=tenant)
    try:
        _refused(_sync(client, seeded), fake_shop, words)
    finally:
        _rows("update platform_connection set platform = %s, status = %s, credentials_enc = %s where id = %s", *before, cid, tenant=tenant)


def test_the_real_connector_can_be_closed():
    from app.connectors.shopify import ShopifyConnector

    shop = ShopifyConnector(shop_domain="tenant-a.myshopify.com", access_token="t")
    asyncio.run(shop.aclose())
    assert shop._client.is_closed


def test_without_a_credential_key_sync_is_409(client, seeded, fake_shop, monkeypatch):
    monkeypatch.delenv("CREDENTIAL_KEYS")
    _refused(_sync(client, seeded), fake_shop, "no usable credential key")


def test_a_second_sync_while_one_is_running_is_409(client, seeded, fake_shop):
    tenant, cid = seeded["tenants"]["a"], seeded["connections"]["tenant-a"]
    _rows("delete from sync_run where connection_id = %s", cid, tenant=tenant)
    _rows("""insert into sync_run (tenant_id, connection_id, trigger, window_start, window_end, status, lease_expires_at)
             values (%s, %s, 'schedule', current_date - 7, current_date, 'running', now() + interval '1 minute')""", tenant, cid, tenant=tenant)
    try:
        _refused(_sync(client, seeded), fake_shop, "already running")
    finally:
        _rows("delete from sync_run where connection_id = %s", cid, tenant=tenant)


# -------------------------------------------------- the manual-modification case

def test_tenant_a_cannot_read_tenant_b_rows(client, seeded):
    """A sees only its own snapshot, 111, never B's 222."""
    r = call(client, "get", "/api/kpis?days=30", key=seeded["keys"]["a_admin"])
    assert r.status_code == 200
    values = {p["value_numeric"] for p in r.json()["points"]}
    assert 111 in values
    assert 222 not in values, "tenant B's row leaked into tenant A's response"


def test_tenant_b_sees_its_own_row(client, seeded):
    """Control: proves the query works at all, so the assertion above is not
    passing because the endpoint returns nothing to everyone."""
    r = call(client, "get", "/api/kpis?days=30", key=seeded["keys"]["b_admin"])
    values = {p["value_numeric"] for p in r.json()["points"]}
    assert 222 in values and 111 not in values


def test_asking_for_another_tenants_connection_by_id_returns_nothing(client, seeded):
    """The literal question in the listing: someone edits the request by hand and
    substitutes another tenant's connection id."""
    r = call(client, "get",
             "/api/kpis?days=30&connection_id=%s" % seeded["connections"]["tenant-b"],
             key=seeded["keys"]["a_admin"])
    assert r.status_code == 200
    assert r.json()["points"] == [], "filtering by another tenant's id returned rows"


def test_syncing_another_tenants_connection_is_404(client, seeded):
    """A WRITE reaching across the boundary, which returns no data and is still a
    breach. 404 rather than 403, because confirming the row exists elsewhere is a
    tenant-enumeration oracle."""
    r = call(client, "post", "/api/sync",
             key=seeded["keys"]["a_operator"],
             json={"connection_id": seeded["connections"]["tenant-b"], "days": 7})
    assert r.status_code == 404


# --------------------------------------------------------------- input handling

def test_an_arbitrary_window_is_rejected(client, seeded):
    """An open integer here is an invitation to scan the whole table."""
    r = call(client, "get", "/api/kpis?days=99999", key=seeded["keys"]["a_viewer"])
    assert r.status_code == 400


@pytest.mark.parametrize("days", [7, 30, 90])
def test_the_offered_windows_all_work(client, seeded, days):
    r = call(client, "get", "/api/kpis?days=%d" % days, key=seeded["keys"]["a_viewer"])
    assert r.status_code == 200


def test_connections_never_expose_the_credential_column(client, seeded):
    r = call(client, "get", "/api/connections", key=seeded["keys"]["a_admin"])
    assert r.status_code == 200
    body = r.text
    assert "credentials_enc" not in body
    assert "ciphertext" not in body


# ------------------------------------------------------------------ how old the figures are, and what they are compared with

def test_last_sync_is_the_chosen_connections_and_with_all_of_them_the_oldest(client, seeded):
    tenant, fresh = seeded["tenants"]["a"], seeded["connections"]["tenant-a"]
    stale = _rows("insert into platform_connection (tenant_id, platform, external_account, credentials_enc) values (%s,'shopify','stale.myshopify.com',%s) returning id",
                  tenant, b"ciphertext", tenant=tenant)[0][0]
    try:
        _rows("insert into metric_snapshot (tenant_id, connection_id, metric_key, observed_on, value_numeric, currency, synced_at) "
              "values (%s,%s,'orders', current_date - 1, 1, null, now() - interval '9 days') returning id", tenant, stale, tenant=tenant)

        def age_days(query):
            last = call(client, "get", "/api/kpis?days=7" + query, key=seeded["keys"]["a_viewer"]).json()["last_synced_at"]
            return (datetime.now(timezone.utc) - datetime.fromisoformat(last)).days

        assert age_days("") == 9                                      # the store that stopped is not hidden behind the fresh one
        assert age_days("&connection_id=%s" % fresh) == 0
        assert age_days("&connection_id=%s" % stale) == 9
    finally:
        _rows("delete from metric_snapshot where connection_id = %s returning id", stale, tenant=tenant)
        _rows("delete from platform_connection where id = %s returning id", stale, tenant=tenant)


def test_with_every_store_disconnected_the_saved_figures_still_say_when_they_were_read(client, seeded):
    tenant = seeded["tenants"]["a"]
    before = _rows("select id, status from platform_connection where tenant_id = %s", tenant, tenant=tenant)
    _rows("update platform_connection set status = 'revoked' where tenant_id = %s returning id", tenant, tenant=tenant)
    try:
        last = call(client, "get", "/api/kpis?days=7", key=seeded["keys"]["a_viewer"]).json()["last_synced_at"]
        assert last is not None and (datetime.now(timezone.utc) - datetime.fromisoformat(last)).days == 0
    finally:
        for cid, status in before:
            _rows("update platform_connection set status = %s where id = %s returning id", status, cid, tenant=tenant)


def test_the_stores_first_day_is_said_apart_from_ads_that_reach_further_back(client, seeded):
    tenant, cid = seeded["tenants"]["a"], seeded["connections"]["tenant-a"]
    ads = _rows("insert into platform_connection (tenant_id, platform, external_account, credentials_enc) values (%s,'meta','act_1234567',%s) returning id",
                tenant, b"ciphertext", tenant=tenant)[0][0]
    get = lambda query: call(client, "get", "/api/kpis?days=7" + query, key=seeded["keys"]["a_viewer"]).json()
    store_first = get("&connection_id=%s" % cid)["store_from"]
    try:
        _rows("insert into metric_snapshot (tenant_id, connection_id, metric_key, observed_on, value_numeric, currency) values (%s,%s,'orders', date '2001-02-03', 1, null) returning id", tenant, ads, tenant=tenant)
        both = get("")
        assert both["history_from"] == "2001-02-03" and both["store_from"] == store_first != "2001-02-03"
        assert get("&connection_id=%s" % ads)["store_from"] is None
    finally:
        _rows("delete from metric_snapshot where connection_id = %s returning id", ads, tenant=tenant)
        _rows("delete from platform_connection where id = %s returning id", ads, tenant=tenant)


def test_a_store_that_began_after_the_month_shown_does_not_hide_one_that_began_inside_it(client, seeded):
    tenant = seeded["tenants"]["a"]
    today = _rows("select current_date", tenant=tenant)[0][0]
    this_month = today.replace(day=1)
    inside = (this_month - timedelta(days=1)).replace(day=4)  # part way through last month, the month shown
    made = []
    try:
        for account, first in (("second.myshopify.com", inside), ("third.myshopify.com", this_month)):
            made.append(_rows("insert into platform_connection (tenant_id, platform, external_account, credentials_enc) values (%s,'shopify',%s,%s) returning id",
                              tenant, account, b"ciphertext", tenant=tenant)[0][0])
            _rows("insert into metric_snapshot (tenant_id, connection_id, metric_key, observed_on, value_numeric, currency) values (%s,%s,'orders',%s, 1, null) returning id",
                  tenant, made[-1], first, tenant=tenant)
        get = lambda query: call(client, "get", "/api/kpis?days=7" + query, key=seeded["keys"]["a_viewer"]).json()
        # the seeded store's one day is yesterday, which on the 1st of a month lies in the month shown too
        seeded_first = get("&connection_id=%s" % seeded["connections"]["tenant-a"])["store_from"]
        # in the month shown the second store has figures and the third has none yet
        latest_shown = max(inside.isoformat(), seeded_first) if seeded_first < this_month.isoformat() else inside.isoformat()
        assert get("&month=%s" % inside.strftime("%Y-%m"))["store_from"] == latest_shown
        # up to today every store counts, the seeded one too
        assert get("")["store_from"] == max(this_month.isoformat(), seeded_first)
    finally:
        for cid in made:
            _rows("delete from metric_snapshot where connection_id = %s returning id", cid, tenant=tenant)
            _rows("delete from platform_connection where id = %s returning id", cid, tenant=tenant)


def test_a_sentence_about_one_store_or_account_names_it(client, seeded):
    tenant, cid = seeded["tenants"]["a"], seeded["connections"]["tenant-a"]
    today = _rows("select current_date", tenant=tenant)[0][0]
    month = (today.replace(day=1) - timedelta(days=1)).replace(day=1)
    made, runs = [], []
    get = lambda query="": call(client, "get", "/api/kpis?days=7" + query, key=seeded["keys"]["a_viewer"]).json()

    def connect(platform, account, name=None):
        made.append(_rows("insert into platform_connection (tenant_id, platform, external_account, display_name, credentials_enc) values (%s,%s,%s,%s,%s) returning id",
                          tenant, platform, account, name, b"ciphertext", tenant=tenant)[0][0])
        return made[-1]

    def figure(connection, metric, day):
        _rows("insert into metric_snapshot (tenant_id, connection_id, metric_key, observed_on, value_numeric, currency) values (%s,%s,%s,%s, 1, %s) returning id",
              tenant, connection, metric, day, None if metric == "orders" else "USD", tenant=tenant)

    try:
        for day in (month - timedelta(days=5), month):
            figure(cid, "orders", day)
        # one store alone is "the store": there is nothing to tell it apart from
        alone = get("&connection_id=%s" % cid)
        assert alone["store_from_names"] == [] and alone["read_to_names"] == []

        second = connect("shopify", "second.myshopify.com", "R35 Shop")
        figure(second, "orders", month.replace(day=2))
        early = connect("meta", "act_1111")
        figure(early, "refunds", month)
        late = connect("meta", "act_2222", "Second ads")
        figure(late, "refunds", month.replace(day=3))

        read = get("&month=%s" % month.strftime("%Y-%m"))
        assert read["store_from"] == month.replace(day=2).isoformat() and read["store_from_names"] == ["R35 Shop"]
        assert {(l["metric_key"], l["first"], tuple(l["accounts"])) for l in read["late"]} == {
            ("orders", month.replace(day=2).isoformat(), ("R35 Shop",)), ("refunds", month.replace(day=3).isoformat(), ("Second ads",))}, read["late"]
        # a sync that asked about the earlier days and found none in them has read them
        runs.append(_rows("insert into sync_run (tenant_id, connection_id, trigger, window_start, window_end, status, finished_at) "
                          "values (%s,%s,'manual',%s,%s,'succeeded',now()) returning id", tenant, late, month, today, tenant=tenant)[0][0])
        assert [l["metric_key"] for l in get("&month=%s" % month.strftime("%Y-%m"))["late"]] == ["orders"]
        # the store that stopped being read is the one named
        for connection, until in ((cid, today), (second, today - timedelta(days=3))):
            runs.append(_rows("insert into sync_run (tenant_id, connection_id, trigger, window_start, window_end, status, finished_at) "
                              "values (%s,%s,'manual',%s,%s,'succeeded',%s) returning id", tenant, connection, month - timedelta(days=5), until - timedelta(days=1), until,
                              tenant=tenant)[0][0])
        stopped = get()
        assert stopped["read_to"] == (today - timedelta(days=3)).isoformat() and stopped["read_to_names"] == ["R35 Shop"]
    finally:
        for run_id in runs:
            _rows("delete from sync_run where id = %s returning id", run_id, tenant=tenant)
        _rows("delete from metric_snapshot where connection_id = %s and observed_on in (%s, %s) returning id", cid, month - timedelta(days=5), month, tenant=tenant)
        for connection in made:
            _rows("delete from metric_snapshot where connection_id = %s returning id", connection, tenant=tenant)
            _rows("delete from platform_connection where id = %s returning id", connection, tenant=tenant)


def test_the_figures_say_the_first_day_anything_is_stored_for(client, seeded):
    tenant, cid = seeded["tenants"]["a"], seeded["connections"]["tenant-a"]
    first = lambda query: call(client, "get", "/api/kpis?days=7" + query, key=seeded["keys"]["a_viewer"]).json()["history_from"]
    before = first("")
    try:
        _rows("insert into metric_snapshot (tenant_id, connection_id, metric_key, observed_on, value_numeric, currency) values (%s,%s,'orders', date '2001-02-03', 1, null) returning id", tenant, cid, tenant=tenant)
        assert first("") == first("&connection_id=%s" % cid) == "2001-02-03"
        # another account's history is not this one's
        assert call(client, "get", "/api/kpis?days=7", key=seeded["keys"]["b_admin"]).json()["history_from"] != "2001-02-03"
    finally:
        _rows("delete from metric_snapshot where observed_on = date '2001-02-03' and connection_id = %s returning id", cid, tenant=tenant)
    assert first("") == before


def test_the_window_comes_with_the_days_before_it_to_compare_with(client, seeded):
    tenant, cid = seeded["tenants"]["a"], seeded["connections"]["tenant-a"]
    try:
        for ago in (7, 14, 15):
            _rows("insert into metric_snapshot (tenant_id, connection_id, metric_key, observed_on, value_numeric, currency) "
                  "values (%s,%s,'orders', current_date - %s::int, %s, null) returning id", tenant, cid, ago, ago, tenant=tenant)
        body = call(client, "get", "/api/kpis?days=7", key=seeded["keys"]["a_viewer"]).json()
        today = date.fromisoformat(body["today"])
        assert [(today - date.fromisoformat(p["observed_on"])).days for p in body["earlier_points"]] == [14, 7]
        assert all((today - date.fromisoformat(p["observed_on"])).days < 7 for p in body["points"])
    finally:
        _rows("delete from metric_snapshot where metric_key = 'orders' and connection_id = %s returning id", cid, tenant=tenant)
