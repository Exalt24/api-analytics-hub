"""The Shopify webhook from the socket to the schedule, the clock behind it, and the sale reported to Meta."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import os
import sys
import uuid
from datetime import datetime, timezone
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

from app.connectors.base import ConnectorError  # noqa: E402
from app.conversions import meta, sale  # noqa: E402
from app.db import Database  # noqa: E402
from app.events import analysis  # noqa: E402
from app.conversions import resend  # noqa: E402
from app.sync.clock import PAUSE_AFTER, run_due  # noqa: E402

SECRET = "shpss_test_secret"
SHOP = "hooked.myshopify.com"
ORDER = {"id": 5551234, "email": " Buyer@Example.com ", "total_price": "540.00", "currency": "PHP", "processed_at": "2026-12-30T21:00:00+08:00",
         "client_details": {"user_agent": "Mozilla/5.0", "browser_ip": "203.0.113.9"}, "order_status_url": "https://hooked.myshopify.com/orders/abc?key=secretkey"}


@pytest.fixture(scope="module")
def world():
    tenant, connection = str(uuid.uuid4()), None
    with psycopg.connect(DSN, autocommit=True) as conn, conn.cursor() as cur:
        cur.execute("drop schema if exists public cascade; create schema public")
        for name in ("001_init.sql", "002_control_plane.sql", "003_api_keys.sql", "004_observability.sql", "032_tracked_events.sql", "038_shopify_deliveries.sql", "068_sync_failure_spacing.sql", "070_conversion_retry.sql", "071_send_marks.sql"):
            cur.execute((ROOT / "migrations" / name).read_text(encoding="utf-8"))
        cur.execute("select set_config('app.tenant_id', %s, false)", (tenant,))
        cur.execute("insert into tenant (id, slug, name) values (%s, 'hooked', 'hooked')", (tenant,))
        cur.execute("insert into platform_connection (tenant_id, platform, external_account, display_name, credentials_enc) values (%s, 'shopify', %s, 'Hooked', %s) returning id",
                    (tenant, SHOP, b"ciphertext"))
        connection = str(cur.fetchone()[0])
    return {"tenant": tenant, "connection": connection}


@pytest.fixture(scope="module")
def client(world):
    os.environ["DATABASE_URL"] = DSN
    os.environ.setdefault("DASHBOARD_ORIGIN", "http://localhost:3000")
    from contextlib import AsyncExitStack

    from app.api.main import app as fastapi_app

    loop = asyncio.new_event_loop()
    c = httpx.AsyncClient(transport=httpx.ASGITransport(app=fastapi_app), base_url="http://test")
    stack = AsyncExitStack()
    loop.run_until_complete(stack.enter_async_context(fastapi_app.router.lifespan_context(fastapi_app)))
    yield loop, c, fastapi_app
    loop.run_until_complete(stack.aclose())
    loop.run_until_complete(c.aclose())
    loop.close()


@pytest.fixture
def woken(client, monkeypatch):
    calls = []

    async def record():
        calls.append(1)

    monkeypatch.setitem(client[2].state._state, "run_due", record)     # State keeps its attributes here; undoing a setattr would delete it
    monkeypatch.setenv("SHOPIFY_WEBHOOK_SECRET", SECRET)
    for name in ("META_CAPI_TOKEN", "META_DATASET_ID", "META_TEST_EVENT_CODE", "META_CAPI_LIVE"):
        monkeypatch.delenv(name, raising=False)
    return calls


def deliver(client, body, *, topic="orders/create", delivery=None, shop=SHOP, secret=SECRET, triggered=None):
    loop, c, _app = client
    raw = json.dumps(body).encode()
    headers = {"X-Shopify-Hmac-Sha256": base64.b64encode(hmac.new(secret.encode(), raw, hashlib.sha256).digest()).decode(),
               "X-Shopify-Topic": topic, "X-Shopify-Shop-Domain": shop, "X-Shopify-Webhook-Id": delivery or str(uuid.uuid4())}
    if triggered:
        headers["X-Shopify-Triggered-At"] = triggered
    return loop.run_until_complete(c.post("/api/webhooks/shopify", content=raw, headers=headers))


def rows(sql, *args):
    with psycopg.connect(DSN, autocommit=True) as conn, conn.cursor() as cur:
        cur.execute(sql, args)
        return cur.fetchall()


def test_a_wrong_seal_is_refused_and_leaves_nothing(client, woken):
    before = rows("select count(*) from shopify_delivery")
    assert deliver(client, ORDER, secret="not the secret").status_code == 401
    assert rows("select count(*) from shopify_delivery") == before and woken == []


def test_without_a_secret_the_route_says_it_is_not_set_up(client, woken, monkeypatch):
    monkeypatch.delenv("SHOPIFY_WEBHOOK_SECRET")
    assert deliver(client, ORDER).status_code == 503


def test_an_order_is_recorded_once_marks_the_connection_due_and_wakes_the_clock(client, world, woken):
    first = deliver(client, ORDER, delivery="d-1")
    assert first.status_code == 200 and first.json() == {"result": "received"}
    assert rows("select topic, order_id from shopify_delivery where webhook_id = 'd-1'") == [("orders/create", "5551234")]
    assert rows("select next_run_at <= now() from sync_schedule where connection_id = %s", world["connection"]) == [(True,)]
    assert woken == [1]
    assert deliver(client, ORDER, delivery="d-1").json() == {"result": "already received"}
    assert rows("select count(*) from shopify_delivery where webhook_id = 'd-1'") == [(1,)] and woken == [1]


def test_a_shop_nobody_connected_is_answered_and_stored_nowhere(client, woken):
    r = deliver(client, ORDER, shop="stranger.myshopify.com", delivery="d-stranger")
    assert r.status_code == 200 and rows("select count(*) from shopify_delivery where webhook_id = 'd-stranger'") == [(0,)] and woken == []


def test_a_paid_order_says_what_happened_to_the_sale(client, woken, monkeypatch):
    deliver(client, ORDER, topic="orders/paid", delivery="d-paid-off")
    assert rows("select conversion, conversion_note from shopify_delivery where webhook_id = 'd-paid-off'") == [("skipped", "no Meta dataset is set up here")]

    async def accepted(order, client=None, fbc=None):
        assert order["id"] == ORDER["id"]
        return "Meta accepted it in test mode"

    monkeypatch.setattr(meta, "send_purchase", accepted)
    deliver(client, ORDER, topic="orders/paid", delivery="d-paid-on")
    assert rows("select conversion, conversion_note from shopify_delivery where webhook_id = 'd-paid-on'") == [("sent", "Meta accepted it in test mode")]


def test_a_sale_report_meta_did_not_take_is_sent_again_by_the_clock_until_it_is_taken(client, world, woken, monkeypatch):
    for name, value in (("META_CAPI_TOKEN", "token"), ("META_DATASET_ID", "123"), ("META_TEST_EVENT_CODE", "TEST1")):
        monkeypatch.setenv(name, value)
    sent, down = [], [True]

    async def post(event, client=None):
        sent.append(event["event_id"])
        if down[0]:
            raise meta.ConversionFailed("Meta answered 500, code 2")
        return "Meta accepted it in test mode"

    monkeypatch.setattr(meta, "send_event", post)
    again = lambda: client[0].run_until_complete(resend.run(client[2].state.worker_db))
    deliver(client, {**ORDER, "id": 7100001}, topic="orders/paid", delivery="d-retry")
    held = "select conversion, conversion_event is not null from shopify_delivery where webhook_id = 'd-retry'"
    assert rows(held) == [("failed", True)]
    assert again() == 0, "not again within the hour"
    rows("update shopify_delivery set conversion_tried_at = now() - interval '2 hours' where webhook_id = 'd-retry' returning 1")
    assert again() == 1 and rows(held) == [("failed", True)]
    down[0] = False
    rows("update shopify_delivery set conversion_tried_at = now() - interval '2 hours' where webhook_id = 'd-retry' returning 1")
    assert again() == 1 and rows(held) == [("sent", False)]
    assert again() == 0 and sent == ["purchase.7100001"] * 3, "the same event id each time, so Meta counts it once"


def _click(world, visitor, fbclid, at="2026-12-30T20:00:00+08:00"):
    rows("insert into tracked_event (tenant_id, event_id, name, anonymous_id, occurred_at, channel, click_id_kind, click_id) "
         "values (%s, %s, 'page_view', %s, %s, 'paid_social', 'fbclid', %s) returning 1", world["tenant"], uuid.uuid4().hex, visitor, at, fbclid)


def _paid_order(order_id, visitor, consent="granted"):
    return {**ORDER, "id": order_id, "note_attributes": [{"name": "_hub_id", "value": visitor}, {"name": "_hub_consent", "value": consent}]}


def test_a_paid_order_is_credited_to_the_ad_click_its_visitor_arrived_through(client, world, woken, monkeypatch):
    seen = []

    async def accepted(order, client=None, fbc=None):
        seen.append(fbc)
        return "Meta accepted it in test mode"

    monkeypatch.setattr(meta, "send_purchase", accepted)
    _click(world, "abuyer0001", "click-early", at="2026-12-29T09:00:00+08:00")
    _click(world, "abuyer0001", "click-last")
    _click(world, "abuyer0001", "click-after-the-sale", at="2026-12-30T23:00:00+08:00")
    for delivery in ("d-attr-1", "d-attr-2"):                       # Shopify can send the same order twice under two ids
        assert deliver(client, _paid_order(7000001, "abuyer0001"), topic="orders/paid", delivery=delivery).status_code == 200
    assert rows("select anonymous_id, value_minor, currency from tracked_event where name = 'purchase' and event_id = 'purchase-00007000001'") == [("abuyer0001", 54000, "PHP")]
    last = int(datetime.fromisoformat("2026-12-30T20:00:00+08:00").timestamp() * 1000)
    assert seen == [f"fb.1.{last}.click-last"] * 2
    found = analysis.rows_from_records([dict(zip(("event_id", "name", "anonymous_id", "user_id", "occurred_at", "channel", "source", "medium", "campaign", "click_id", "value_minor", "currency"), r))
                                        for r in rows("select event_id, name, anonymous_id, user_id, occurred_at, channel, source, medium, campaign, click_id, value_minor, currency "
                                                      "from tracked_event where anonymous_id = 'abuyer0001' order by occurred_at")])
    assert analysis.attribute(found, "last_touch") == [{"channel": "paid_social", "currency": "PHP", "credit_minor": 54000, "conversions": 1}]


def test_a_visitor_who_said_no_is_not_reported_and_a_bad_id_is_not_trusted(client, world, woken, monkeypatch):
    async def must_not_send(order, client=None, fbc=None):
        raise AssertionError("sent for a visitor who said no")

    monkeypatch.setattr(meta, "send_purchase", must_not_send)
    deliver(client, _paid_order(7000002, "", consent="denied"), topic="orders/paid", delivery="d-said-no")
    assert rows("select conversion, conversion_note from shopify_delivery where webhook_id = 'd-said-no'") == [("skipped", "the visitor said no to tracking")]
    assert rows("select anonymous_id from tracked_event where event_id = 'purchase-00007000002'") == [("order-00007000002",)]
    deliver(client, _paid_order(7000003, "x' or 1=1 --", consent="denied"), topic="orders/paid", delivery="d-bad-id")
    assert rows("select anonymous_id from tracked_event where event_id = 'purchase-00007000003'") == [("order-00007000003",)]


def test_a_buy_it_now_order_is_read_from_its_line_properties_and_the_cart_wins():
    lines = [{"properties": [{"name": "_hub_id", "value": "abuynow0001"}, {"name": "_hub_consent", "value": "granted"}]}]
    assert sale.visitor_of({"line_items": lines}) == "abuynow0001" and not sale.said_no({"line_items": lines})
    later_no = {"line_items": lines, "note_attributes": [{"name": "_hub_consent", "value": "denied"}]}
    assert sale.said_no(later_no)


class _Connector:
    def __init__(self, fail=False, during=None):
        self.fail, self.during, self.windows = fail, during, []

    async def fetch(self, *, window_start, window_end):
        self.windows.append((window_start, window_end))
        if self.during:
            await self.during()
        if self.fail:
            raise ConnectorError("the token was refused")
        return
        yield

    async def aclose(self):
        pass


def clock(client, connector):
    async def go():
        db = Database(dsn=DSN, max_size=3, role="sync_worker")
        await db.connect()
        try:
            async def make(_tenant, _connection):
                return connector
            return await run_due(db, make)
        finally:
            await db.close()

    return client[0].run_until_complete(go())


def due(world):
    rows_ = "update sync_schedule set next_run_at = now(), enabled = true, paused_reason = null, consecutive_failures = 0, last_failed_at = null where connection_id = %s"
    with psycopg.connect(DSN, autocommit=True) as conn, conn.cursor() as cur:
        cur.execute(rows_, (world["connection"],))


def test_the_clock_syncs_what_is_due_once_and_waits_its_turn_after(client, world, woken):
    deliver(client, ORDER, delivery="d-clock")
    due(world)
    connector = _Connector()
    assert [o.status for o in clock(client, connector)] == ["succeeded"]
    assert connector.windows[0][1] > datetime.now(timezone.utc).date()          # today is inside the window
    assert clock(client, connector) == [] and len(connector.windows) == 1
    assert rows("select last_succeeded_at is not null, consecutive_failures from sync_schedule where connection_id = %s", world["connection"]) == [(True, 0)]


def test_an_order_that_arrives_during_a_run_is_read_on_the_next_turn(client, world, woken):
    deliver(client, ORDER, delivery="d-mid-seed")
    due(world)

    async def another_order():
        with psycopg.connect(DSN, autocommit=True) as conn, conn.cursor() as cur:
            cur.execute("update sync_schedule set next_run_at = now() where connection_id = %s", (world["connection"],))

    clock(client, _Connector(during=another_order))
    assert [o.status for o in clock(client, _Connector())] == ["succeeded"]


def test_an_order_brings_a_connection_that_was_waiting_forward_to_now(client, world, woken):
    deliver(client, ORDER, delivery="d-waiting-seed")
    rows("update sync_schedule set next_run_at = now() + interval '1 hour' where connection_id = %s returning 1", world["connection"])
    deliver(client, ORDER, delivery="d-waiting")
    assert rows("select next_run_at <= now() from sync_schedule where connection_id = %s", world["connection"]) == [(True,)]


def test_a_turn_another_clock_took_meanwhile_is_not_run_again(client, world, woken):
    deliver(client, ORDER, delivery="d-two-seed")
    with psycopg.connect(DSN, autocommit=True) as conn, conn.cursor() as cur:
        cur.execute("select set_config('app.tenant_id', %s, false)", (world["tenant"],))
        cur.execute("insert into platform_connection (tenant_id, platform, external_account, display_name, credentials_enc) values (%s, 'shopify', 'second.myshopify.com', 'Second', %s) "
                    "on conflict (tenant_id, platform, external_account) do update set status = 'active' returning id", (world["tenant"], b"ciphertext"))
        second = str(cur.fetchone()[0])
        cur.execute("insert into sync_schedule (connection_id, tenant_id, cadence_seconds, next_run_at) values (%s, %s, 3600, now()) "
                    "on conflict (connection_id) do update set next_run_at = now(), enabled = true, paused_reason = null", (second, world["tenant"]))
    due(world)
    rows("update sync_schedule set next_run_at = now() - interval '1 minute' where connection_id = %s returning 1", world["connection"])   # it is read first

    async def the_other_clock_takes_the_second():
        with psycopg.connect(DSN, autocommit=True) as conn, conn.cursor() as cur:
            cur.execute("update sync_schedule set next_run_at = now() + interval '1 hour' where connection_id = %s", (second,))

    assert len(clock(client, _Connector(during=the_other_clock_takes_the_second))) == 1
    rows("update platform_connection set status = 'paused' where id = %s returning 1", second)


def test_a_connection_that_keeps_failing_stops_and_says_why(client, world, woken):
    deliver(client, ORDER, delivery="d-fail-seed")
    due(world)
    for _turn in range(PAUSE_AFTER):
        # half a cadence has passed since the failure before it
        rows("update sync_schedule set next_run_at = now(), last_failed_at = last_failed_at - interval '31 minutes' where connection_id = %s returning 1", world["connection"])
        clock(client, _Connector(fail=True))
    assert rows("select enabled, paused_reason from sync_schedule where connection_id = %s", world["connection"]) == [(False, "it failed %d times in a row" % PAUSE_AFTER)]
    due(world)


def test_a_burst_of_failing_reads_in_a_short_outage_counts_once_and_the_next_order_is_still_read(client, world, woken):
    deliver(client, ORDER, delivery="d-burst-seed")
    due(world)
    for _webhook in range(PAUSE_AFTER + 2):
        rows("update sync_schedule set next_run_at = now() where connection_id = %s returning 1", world["connection"])
        clock(client, _Connector(fail=True))
    assert rows("select enabled, consecutive_failures, paused_reason from sync_schedule where connection_id = %s", world["connection"]) == [(True, 1, None)]
    deliver(client, ORDER, delivery="d-burst-after")
    assert [o.status for o in clock(client, _Connector())] == ["succeeded"]
    assert rows("select consecutive_failures, last_failed_at from sync_schedule where connection_id = %s", world["connection"]) == [(0, None)]
    due(world)


def test_an_uninstalled_app_revokes_the_connection(client, world, woken):
    deliver(client, {"id": 1}, topic="app/uninstalled", delivery="d-gone")
    assert rows("select status from platform_connection where id = %s", world["connection"]) == [("revoked",)]
    rows("update platform_connection set status = 'active' where id = %s returning 1", world["connection"])


def test_the_timer_route_runs_the_clock_only_for_its_own_secret(client, woken, monkeypatch):
    loop, c, _app = client

    def tick(token=None):
        return loop.run_until_complete(c.post("/api/webhooks/tick", headers={"Authorization": "Bearer %s" % token} if token else {}))

    monkeypatch.delenv("TICK_SECRET", raising=False)
    assert tick("x").status_code == 503
    monkeypatch.setenv("TICK_SECRET", "timer-secret")
    assert tick().status_code == 401 and tick("wrong").status_code == 401 and woken == []
    assert tick("timer-secret").status_code == 202 and woken == [1]


def test_the_sale_sent_to_meta_holds_no_raw_personal_data_and_shares_its_id_with_the_pixel(monkeypatch):
    sent = []

    def graph(request):
        sent.append(json.loads(request.content))
        assert request.headers["authorization"] == "Bearer tok" and "tok" not in str(request.url)
        return httpx.Response(200, json={"events_received": 1})

    monkeypatch.setenv("META_CAPI_TOKEN", "tok")
    monkeypatch.setenv("META_DATASET_ID", "123")
    monkeypatch.delenv("META_TEST_EVENT_CODE", raising=False)
    monkeypatch.delenv("META_CAPI_LIVE", raising=False)
    with pytest.raises(meta.ConversionSkipped):
        asyncio.run(meta.send_purchase(ORDER))                                   # neither test code nor live switch
    monkeypatch.setenv("META_TEST_EVENT_CODE", "TESTHUB")

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(graph)) as c:
            return await meta.send_purchase(ORDER, client=c)

    assert asyncio.run(go()) == "Meta accepted it in test mode"
    event = sent[0]["data"][0]
    assert sent[0]["test_event_code"] == "TESTHUB" and event["event_id"] == "purchase.5551234"
    assert event["user_data"]["em"] == [hashlib.sha256(b"buyer@example.com").hexdigest()]
    assert "example.com" not in json.dumps(sent).lower() and "secretkey" not in json.dumps(sent)


def test_meta_saying_no_is_a_failure_that_never_quotes_the_token(monkeypatch):
    monkeypatch.setenv("META_CAPI_TOKEN", "tok-very-secret")
    monkeypatch.setenv("META_DATASET_ID", "123")
    monkeypatch.setenv("META_TEST_EVENT_CODE", "TESTHUB")

    async def go():
        transport = httpx.MockTransport(lambda _r: httpx.Response(400, json={"error": {"code": 190, "message": "bad token tok-very-secret"}}))
        async with httpx.AsyncClient(transport=transport) as c:
            await meta.send_purchase(ORDER, client=c)

    with pytest.raises(meta.ConversionFailed) as raised:
        asyncio.run(go())
    assert "190" in str(raised.value) and "very-secret" not in str(raised.value)


def test_the_clock_loop_keeps_going_after_a_failure_and_stops_when_cancelled(monkeypatch):
    from app.api import main

    seen = []

    async def run():
        seen.append(1)
        if len(seen) == 1:
            raise OSError("the database blinked")

    async def drive():
        task = asyncio.create_task(main._clock_loop(run, 0))
        for _ in range(50):
            await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(drive())
    assert len(seen) > 2


def test_the_tracking_script_is_served_to_a_listed_site(client, monkeypatch):
    loop, c, _app = client
    monkeypatch.setenv("EVENTS_ALLOWED_ORIGINS", "https://shop.example")
    got = loop.run_until_complete(c.get("/api/events/sdk.js", headers={"Origin": "https://shop.example"}))
    assert got.status_code == 200 and got.headers["content-type"].startswith("text/javascript")
    assert got.headers["access-control-allow-origin"] == "https://shop.example" and "export" in got.text
    other = loop.run_until_complete(c.get("/api/events/sdk.js", headers={"Origin": "https://elsewhere.example"}))
    assert "access-control-allow-origin" not in other.headers


def test_what_the_store_sent_is_listed_for_its_own_account_only(client, world, woken):
    from app.api.auth import generate_key, hash_key

    loop, c, _app = client
    deliver(client, ORDER, topic="orders/paid", delivery="d-listed")
    keys = {}
    with psycopg.connect(DSN, autocommit=True) as conn, conn.cursor() as cur:
        for name, tenant in (("own", world["tenant"]), ("other", str(uuid.uuid4()))):
            cur.execute("select set_config('app.tenant_id', %s, false)", (tenant,))
            cur.execute("insert into tenant (id, slug, name) values (%s, %s, %s) on conflict (id) do nothing", (tenant, "listed-" + name, name))
            keys[name] = generate_key()
            cur.execute("insert into api_key (tenant_id, key_hash, label, role) values (%s, %s, %s, 'viewer')", (tenant, hash_key(keys[name]), name))

    def listed(key):
        got = loop.run_until_complete(c.get("/api/webhooks/deliveries", headers={"Authorization": "Bearer " + key} if key else {}))
        return got.status_code, got.json().get("deliveries", [])

    status, mine = listed(keys["own"])
    assert status == 200 and any(d["topic"] == "orders/paid" and d["order_id"] == "5551234" and d["store"] == SHOP and d["conversion"] for d in mine)
    assert listed(keys["other"]) == (200, []) and listed(None)[0] == 401


def test_an_uninstall_sent_again_after_the_store_was_connected_again_leaves_it_connected(client, world, woken):
    deliver(client, ORDER, delivery="d-stale-seed")
    due(world)
    assert [o.status for o in clock(client, _Connector())] == ["succeeded"]
    deliver(client, {"id": 1}, topic="app/uninstalled", delivery="d-stale", triggered="2026-01-01T00:00:00Z")
    assert rows("select status from platform_connection where id = %s", world["connection"]) == [("active",)]
    deliver(client, {"id": 1}, topic="app/uninstalled", delivery="d-now", triggered="2099-01-01T00:00:00Z")
    assert rows("select status from platform_connection where id = %s", world["connection"]) == [("revoked",)]
    rows("update platform_connection set status = 'active' where id = %s returning 1", world["connection"])
    due(world)


def test_a_store_message_is_listed_under_the_name_the_shop_gives_the_order(client, world, woken):
    assert deliver(client, {**ORDER, "id": 6123456789012, "name": "#1088"}, topic="orders/paid", delivery="d-named").status_code == 200
    deliver(client, {"id": 700, "order_id": 6123456789012, "name": "#1088.1", "status": "success"}, topic="fulfillments/create", delivery="d-named-ship")
    assert rows("select topic, order_id from shopify_delivery where webhook_id like 'd-named%%' order by webhook_id") == [
        ("orders/paid", "#1088"), ("fulfillments/create", "#1088")]


def test_a_refund_is_kept_under_the_name_of_its_order(client, world, woken):
    assert deliver(client, {"id": 6123456789012, "name": "#1088"}, topic="orders/updated", delivery="d-name").status_code == 200
    assert deliver(client, {"id": 900, "order_id": 6123456789012}, topic="refunds/create", delivery="d-refund").status_code == 200
    assert rows("select order_id from shopify_delivery where webhook_id = 'd-refund'") == [("#1088",)]
    # an order never heard of before keeps Shopify's number
    assert deliver(client, {"id": 901, "order_id": 7000000000001}, topic="refunds/create", delivery="d-other").status_code == 200
    assert rows("select order_id from shopify_delivery where webhook_id = 'd-other'") == [("7000000000001",)]


def test_a_paid_order_is_kept_before_the_long_sync_it_wakes(client, woken, monkeypatch):
    done: list[str] = []
    kept = sale.record

    async def record(*args):
        done.append("sale")
        return await kept(*args)

    async def sync():
        done.append("sync")

    monkeypatch.setattr(sale, "record", record)
    monkeypatch.setitem(client[2].state._state, "run_due", sync)
    assert deliver(client, {**ORDER, "id": 77700}, topic="orders/paid").status_code == 200
    assert done == ["sale", "sync"]


def test_a_report_meta_did_not_take_says_how_long_it_is_sent_again_and_then_that_it_is_not(client, world, woken, monkeypatch):
    for name, value in (("META_CAPI_TOKEN", "token"), ("META_DATASET_ID", "123"), ("META_TEST_EVENT_CODE", "TEST1")):
        monkeypatch.setenv(name, value)

    async def down(event, client=None):
        raise meta.ConversionFailed("Meta answered 500, code 2")

    monkeypatch.setattr(meta, "send_event", down)
    deliver(client, {**ORDER, "id": 7100030}, topic="orders/paid", delivery="d-said")
    note = "select conversion_note from shopify_delivery where webhook_id = 'd-said'"
    assert rows(note) == [("Meta answered 500, code 2. It is sent again each hour for seven days.",)]
    rows("update shopify_delivery set received_at = now() - interval '8 days' where webhook_id = 'd-said' returning 1")
    client[0].run_until_complete(resend.run(client[2].state.worker_db))
    assert rows(note) == [("Meta answered 500, code 2. It was tried for seven days and is not sent again.",)]


def test_meta_not_being_reached_is_said_without_the_name_of_an_error(client, world, monkeypatch):
    monkeypatch.setenv("META_CAPI_TOKEN", "token")
    monkeypatch.setenv("META_DATASET_ID", "123")
    monkeypatch.setenv("META_TEST_EVENT_CODE", "TEST1")
    monkeypatch.setenv("META_GRAPH_URL", "http://127.0.0.1:9")
    with pytest.raises(meta.ConversionFailed) as raised:
        client[0].run_until_complete(meta.send_event({"event_id": "purchase.1"}))
    assert str(raised.value) == "Meta could not be reached"


def test_a_sale_is_stored_before_the_delivery_is_answered(client, world, monkeypatch):
    from app.api import shopify_webhook

    async def stopped(*args):
        return None  # the server stops once it has answered: nothing after the answer runs

    monkeypatch.setattr(shopify_webhook, "_paid", stopped)
    monkeypatch.setenv("SHOPIFY_WEBHOOK_SECRET", SECRET)
    assert deliver(client, _paid_order(900000880002, "a1b2c3d4-0000-4000-8000-000000000880"), topic="orders/paid").json() == {"result": "received"}
    assert rows("select value_minor from tracked_event where event_id = 'purchase-900000880002'") == [(54000,)]
