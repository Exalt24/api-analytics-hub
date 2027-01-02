"""What the thirty-second review round found: a hold that outlives the process that took it, a one-use code offered again, a character that cannot be stored
answering 500, and figures that are not worked out again or are shown past a key's first day.

Same world as test_automations_db.py (tests/automations_world.py): real Postgres, the app as a process, every vendor a stand-in on loopback.
"""
from __future__ import annotations

import asyncio
import base64
import os
import sys
import threading
import time
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

psycopg = pytest.importorskip("psycopg", reason="psycopg not installed")
httpx = pytest.importorskip("httpx")
pytest.importorskip("fastapi")
pytest.importorskip("asyncpg")
pytest.importorskip("uvicorn")

DSN = os.environ.get("ANALYTICS_TEST_DSN", "postgresql://analytics:analytics@127.0.0.1:5433/analytics")


def _reachable() -> bool:
    try:
        with psycopg.connect(DSN, connect_timeout=3):
            return True
    except Exception:
        return False


pytestmark = pytest.mark.skipif(not _reachable(), reason="Postgres not reachable, run docker compose up -d")

from app.api.auth import generate_key, hash_key  # noqa: E402
from app.connectors import dropbox_fake  # noqa: E402
from app.connectors.shopify_admin_fake import SHOP, TOKEN as SHOPIFY_TOKEN  # noqa: E402
from app.db import Database  # noqa: E402
from automations_world import World, free_port  # noqa: E402
from test_automations_db import TOOL_FIELDS  # noqa: E402


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    made = World(DSN, int(os.environ.get("AUTOMATIONS_PORT") or free_port()))
    made.clickup.add_list("901")
    made.start(tmp_path_factory.mktemp("gap32") / "app.log")
    yield made
    made.stop()


def connect(world, tool: str) -> None:
    answer = world.call("POST", "/api/tools/%s" % tool, json={"fields": TOOL_FIELDS[tool]})
    assert answer.status_code == 201, (tool, answer.text)


@pytest.fixture(scope="module")
def connected(world):
    for tool in TOOL_FIELDS:
        connect(world, tool)


def put(world, sql: str, *args):
    with psycopg.connect(world.dsn, autocommit=True) as conn:
        conn.execute("select set_config('app.tenant_id', %s, false)", (world.tenant,))
        cur = conn.execute(sql, args)
        return cur.fetchall() if cur.description else []


def held(monkeypatch, fake, wanted):
    """The first request `wanted(seen)` picks out is not answered until `release` is set. Returns (arrived, release)."""
    real, taken = fake._handle, []
    arrived, release = threading.Event(), threading.Event()

    def handle(seen):
        if not taken and wanted(seen):
            taken.append(seen)
            arrived.set()
            release.wait(90)
        return real(seen)

    monkeypatch.setattr(fake, "_handle", handle)
    return arrived, release


def behind(request):
    """`request()` in a thread of its own. Returns the thread and the list its answer, or what it raised, is put in."""
    out: list = []

    def go():
        try:
            out.append(request())
        except Exception as exc:  # noqa: BLE001  a process stopped under it is what some tests do
            out.append(exc)

    thread = threading.Thread(target=go, daemon=True)
    thread.start()
    return thread, out


def upload(world, name: str, data: bytes):
    return world.call("POST", "/api/receipts", key="operator", json={"name": name, "content_base64": base64.b64encode(data).decode()})


# ---------------------------------------------------------------------------------------------- a hold lasts no longer than the process that took it
def watched(world, arrived, column: str, table: str) -> None:
    """While the work goes on, its hold ends within half a minute and is pushed on, so a process that stops leaves it to lapse by itself."""
    assert arrived.wait(30), "the slow request never came"
    read = lambda: put(world, "select %s, extract(epoch from %s - now())::float from %s where %s is not null" % (column, column, table, column))  # noqa: E731
    (first, left), = read()
    assert 0 < left <= 31, "held for %.0f seconds" % left
    time.sleep(7)
    (second, left), = read()
    assert second > first and left > 20, "the hold was not renewed"


def test_a_receipt_being_read_is_held_for_seconds_and_renewed(world, connected, monkeypatch):
    arrived, release = held(monkeypatch, world.textract, lambda seen: True)
    thread, out = behind(lambda: upload(world, "slow.png", b"\x89PNG-slow-receipt"))
    try:
        watched(world, arrived, "reading_until", "receipt")
    finally:
        release.set()
    thread.join(60)
    assert out[0].status_code == 200, out[0].text
    assert put(world, "select count(*) from receipt where reading_until is not null")[0][0] == 0


def test_a_shipment_being_run_is_held_for_seconds_and_renewed(world, connected, monkeypatch):
    arrived, release = held(monkeypatch, world.track17, lambda seen: b"1Z999AA15032000001" in seen.body)
    thread, out = behind(lambda: world.call("POST", "/api/shipments", key="operator", json={"order_id": "7001", "tracking_number": "1Z999AA15032000001"}))
    try:
        watched(world, arrived, "lease_until", "shipment")
    finally:
        release.set()
    thread.join(60)
    assert out[0].status_code in (200, 201), out[0].text
    assert put(world, "select count(*) from shipment where lease_until is not null")[0][0] == 0


def test_an_ad_plan_being_applied_is_held_for_seconds_and_renewed(world, connected, monkeypatch):
    created = {"name": "Winter", "objective": "OUTCOME_SALES", "spend_cap": 500000, "confirm": True}
    campaign = world.call("POST", "/api/ads/campaigns", json=created).json()["campaign_id"]
    adset = world.ads.add_adset(campaign, daily_budget=1000)
    winner, loser = world.ads.add_ad(adset), world.ads.add_ad(adset)
    for back in range(1, 15):
        day = (datetime.now(timezone.utc).date() - timedelta(days=back)).isoformat()
        world.ads.add_insight(winner, day, "10.00", purchases="2", value="60.00")
        world.ads.add_insight(loser, day, "10.00", purchases="0", value="0")
    plan = world.call("POST", "/api/ads/plans", key="operator", json={"policy": {"min_spend": 5000, "dead_spend": 3000, "budget_ceiling": 20000}, "daily": True}).json()
    arrived, release = held(monkeypatch, world.ads, lambda seen: seen.method == "POST")
    thread, out = behind(lambda: world.call("POST", "/api/ads/plans/%s/apply" % plan["id"], json={"confirm": True}))
    try:
        watched(world, arrived, "lease_until", "ad_plan")
    finally:
        release.set()
    thread.join(60)
    assert out[0].status_code == 200, out[0].text
    assert put(world, "select count(*) from ad_plan where lease_until is not null")[0][0] == 0


def test_a_sync_left_by_a_stopped_process_is_not_called_running_for_minutes(world, monkeypatch):
    arrived, release = held(monkeypatch, world.shopify, lambda seen: True)
    thread, out = behind(lambda: world.call("POST", "/api/sync", key="operator", json={"connection_id": world.store, "days": 7}))
    try:
        assert arrived.wait(30)
        left = put(world, "select extract(epoch from lease_expires_at - now())::float from sync_run where status = 'running'")[0][0]
        assert 0 < left <= 91, "held for %.0f seconds" % left
    finally:
        release.set()
    thread.join(60)


def test_an_upload_after_a_restart_mid_read_is_read_and_not_told_it_still_is(world, connected, monkeypatch):
    data = b"\x89PNG-read-when-the-server-stopped"
    arrived, release = held(monkeypatch, world.textract, lambda seen: True)
    thread, _ = behind(lambda: upload(world, "stopped.png", data))
    assert arrived.wait(30)
    world.restart()
    release.set()
    thread.join(30)
    again = upload(world, "stopped.png", data)  # a hold that still stood would be answered 409 after a minute and a half
    assert again.status_code == 200, again.text
    assert "stopped.png" in [r["name"] for r in world.call("GET", "/api/receipts").json()["receipts"]]


def test_a_report_build_left_by_a_stopped_process_is_taken_over_within_a_minute_and_a_live_one_is_not(world, monkeypatch):
    from app import holds
    from app.report import runs

    monkeypatch.setattr(holds, "EVERY", 0.05)
    seen: list[bool] = []

    async def go():
        db = Database(world.dsn, max_size=3)
        await db.connect()
        try:
            put(world, "insert into report_run (tenant_id, idempotency_key, month, status, started_at) values (%s, 'left-by-a-dead-one', '2026-12', 'running', now() - interval '70 seconds')",
                world.tenant)
            assert await runs.claim(db, world.tenant, "left-by-a-dead-one", "2026-12") == ("owner", None)
            assert await runs.claim(db, world.tenant, "being-built-0001", "2026-12") == ("owner", None)
            read = lambda: put(world, "select started_at from report_run where idempotency_key = 'being-built-0001'")[0][0]  # noqa: E731

            async def slow(*args, **kwargs):
                before = read()
                await asyncio.sleep(0.5)
                seen.append(read() > before)
                raise runs.ReportError("stopped here")

            monkeypatch.setattr(runs, "generate", slow)
            with pytest.raises(runs.ReportError):
                await runs.build(db, world.tenant, "being-built-0001", "2026-12", as_of=None)
        finally:
            await db.close()

    asyncio.run(go())
    assert seen == [True], "a build that goes on is not shown as going on"


# ---------------------------------------------------------------------------------------------- a Dropbox code works once
def code_fields(world) -> dict[str, str]:
    return {"app_key": dropbox_fake.APP_KEY, "app_secret": dropbox_fake.APP_SECRET, "code": world.dropbox.approve(), "inbox_folder": "/receipts/inbox",
            "filed_folder": "/receipts/filed"}


def dropbox_row(world):
    return next(t["connected"] for t in world.call("GET", "/api/tools").json()["tools"] if t["tool"] == "dropbox")


def unplug(world) -> None:
    world.call("POST", "/api/tools/dropbox/disconnect")


def test_a_folder_check_that_fails_after_the_code_was_taken_keeps_the_connection(world, connected):
    unplug(world)
    world.dropbox.broken.add("list_folder")
    try:
        answer = world.call("POST", "/api/tools/dropbox", json={"fields": code_fields(world)})
    finally:
        world.dropbox.broken.clear()
    assert answer.status_code == 201, answer.text
    problem = answer.json()["problem"]
    assert "no need to connect it again" in problem and dropbox_row(world)["problem"] == problem
    # the folder is read at the next turn, and what is then said is how the folder really stands
    put(world, "update tool_connection set next_run_at = now() where tool = 'dropbox'")
    world.tick()
    world.until(lambda: dropbox_row(world)["problem"] != problem, 30)


def test_a_refusal_after_the_code_was_taken_says_a_new_code_is_needed(world, monkeypatch):
    unplug(world)
    real = world.dropbox._handle
    monkeypatch.setattr(world.dropbox, "_handle", lambda seen: (400, {}, {"error_summary": "no"}, False) if "list_folder" in seen.path else real(seen))
    answer = world.call("POST", "/api/tools/dropbox", json={"fields": code_fields(world)})
    assert answer.status_code == 422, answer.text
    said = answer.json()["detail"]
    assert "paste the new code" in said and "Try again in a moment" not in said
    assert dropbox_row(world) is None


def test_a_code_trade_that_gets_no_answer_says_a_new_code_is_needed(world):
    unplug(world)
    world.dropbox.broken.add("oauth2/token")
    try:
        answer = world.call("POST", "/api/tools/dropbox", json={"fields": code_fields(world)})
    finally:
        world.dropbox.broken.clear()
    assert answer.status_code == 424, answer.text
    said = answer.json()["detail"]
    assert "paste the new code" in said and "Try again in a moment" not in said


def test_a_second_write_of_the_same_connect_does_not_trade_the_code_again(world, monkeypatch):
    from app.automations import tools

    unplug(world)
    monkeypatch.setenv("DROPBOX_API_URL", world.dropbox.url + "/2")
    monkeypatch.setenv("DROPBOX_CONTENT_URL", world.dropbox.url + "/2")
    monkeypatch.setenv("CREDENTIAL_KEYS", world.credential_keys)
    real, done = tools.seal, []

    def seal(cipher, tenant_id, row_id, name, values):
        if not done:  # another server process connects it in between, once
            done.append(1)
            put(world, "insert into tool_connection (id, tenant_id, tool, account, credentials_enc, hook_token) values (%s, %s, 'dropbox', '/other', 'x', %s)",
                str(uuid.uuid4()), world.tenant, "other-" + uuid.uuid4().hex)
        return real(cipher, tenant_id, row_id, name, values)

    monkeypatch.setattr(tools, "seal", seal)
    before = sum(b"authorization_code" in s.body for s in world.dropbox.requests)

    async def go():
        db, worker = Database(world.dsn, max_size=3), Database(world.dsn, role="sync_worker", max_size=2)
        await db.connect()
        await worker.connect()
        try:
            return await tools.connect(db, worker, world.tenant, "dropbox", code_fields(world))
        finally:
            await db.close()
            await worker.close()

    assert asyncio.run(go())["problem"] is None
    assert sum(b"authorization_code" in s.body for s in world.dropbox.requests) == before + 1
    unplug(world)


# ---------------------------------------------------------------------------------------------- a character that cannot be stored
NUL = "a\u0000b"


def test_a_nul_in_any_body_is_refused_in_words_and_never_answers_500(world):
    """Every route that takes a body, so one added later is covered too."""
    from app.api.main import app

    tried = []
    for path, methods in app.openapi()["paths"].items():
        for method, spec in methods.items():
            if method not in ("post", "put", "patch"):
                continue
            url = path
            while "{" in url:
                url = url[:url.index("{")] + str(uuid.uuid4()) + url[url.index("}") + 1:]
            answer = world.call(method.upper(), url, json={"label": NUL, "anything": [{"deep": NUL}]})
            tried.append(path)
            if path == "/api/events":    # the collector checks its own body, event by event, so a shop page can read the answer (test_events_api_db.py)
                assert answer.status_code == 400 and "write_key" in answer.text, (path, answer.status_code, answer.text)
                continue
            assert answer.status_code == 422 and "cannot be saved" in answer.text, (path, answer.status_code, answer.text)
    assert len(tried) > 30, tried


@pytest.mark.parametrize("path,body", [
    ("/api/access/keys", {"label": NUL, "role": "viewer"}),
    ("/api/inventory/suppliers", {"name": NUL, "lead_time_days": 5}),
    ("/api/shipments", {"order_id": "9001", "tracking_number": "RR123456785CN", "email": NUL + "@example.test"}),
    ("/api/esign/requests", {"document_b64": "JVBERi0=", "document_name": NUL, "signer_name": "Ana", "signer_email": "a@example.com", "expires_in_hours": 72}),
    ("/api/receipts", {"name": NUL + ".png", "content_base64": "iVBORw0KGgo="}),
    ("/api/tools/dropbox", {"fields": {"app_key": "k", "app_secret": "s", "code": "c", "inbox_folder": "/" + NUL, "filed_folder": "/filed"}}),
])
def test_the_reported_boxes_keep_nothing(world, path, body):
    before = len(world.dropbox.requests)
    answer = world.call("POST", path, json=body)
    assert answer.status_code == 422 and "cannot be saved" in answer.text, (answer.status_code, answer.text)
    assert len(world.dropbox.requests) == before, "nothing is sent anywhere first"


@pytest.mark.parametrize("url", ["/api/shipments?find=a%00b", "/api/receipts?find=%00", "/api/search?like=a%00", "/api/kpis?connection_id=%00",
                                 "/api/jobs/runs/a%00b"])
def test_a_nul_in_an_address_is_refused_too(world, url):
    answer = world.call("GET", url)
    assert answer.status_code == 422 and "cannot be saved" in answer.text, (answer.status_code, answer.text)


def test_text_that_only_looks_like_one_is_kept(world):
    label = "a\\u0000b %00"
    answer = world.call("POST", "/api/access/keys", json={"label": label, "role": "viewer"})
    assert answer.status_code == 201 and answer.json()["label"] == label, answer.text


def test_a_refused_body_still_carries_the_allow_origin_header(world):
    answer = world.call("POST", "/api/access/keys", json={"label": NUL, "role": "viewer"}, headers={"Origin": "http://localhost:3000"})
    assert answer.headers.get("access-control-allow-origin") == "http://localhost:3000"


# ---------------------------------------------------------------------------------------------- a store connected again
def test_connecting_a_store_again_works_the_plan_out_again(world):
    from app.inventory import store
    from test_inventory_db import seed

    async def build():
        db = Database(world.dsn, max_size=3)
        await db.connect()
        try:
            await seed(db, world.tenant)
            async with db.tenant(world.tenant) as conn:
                await store.make_plan(conn, world.tenant, date.today())
        finally:
            await db.close()

    asyncio.run(build())
    lines = lambda: sorted(r[0] for r in put(  # noqa: E731
        world, "select variant_id::text from inventory_plan_line where run_id = (select id from inventory_plan_run order by as_of desc limit 1)"))
    planned = lines()
    assert planned
    assert world.call("POST", "/api/access/connections/%s/disconnect" % world.store).json()["figures_kept"] is True
    assert lines() == []
    back = world.call("POST", "/api/access/connections", json={"shop": SHOP, "access_token": SHOPIFY_TOKEN})
    assert back.status_code == 201 and back.json()["id"] == world.store, back.text
    assert lines() == planned


# ---------------------------------------------------------------------------------------------- a key that starts at a later month
def test_a_store_that_stopped_before_a_keys_first_month_is_not_named_to_it(world):
    today = datetime.now(timezone.utc).date()
    floor = today.replace(day=1)
    stopped = floor - timedelta(days=10)
    tenant = str(uuid.uuid4())
    limited, every = generate_key(), generate_key()
    with psycopg.connect(world.dsn, autocommit=True) as conn:
        conn.execute("select set_config('app.tenant_id', %s, false)", (tenant,))
        conn.execute("insert into tenant (id, slug, name) values (%s, 'floored', 'floored')", (tenant,))
        for raw, since in ((limited, floor.strftime("%Y-%m")), (every, None)):
            conn.execute("insert into api_key (tenant_id, key_hash, label, role, reports_from) values (%s, %s, 'k', 'viewer', %s)", (tenant, hash_key(raw), since))
        for shop, status, last in (("old", "revoked", stopped), ("new", "active", today)):
            cid = str(uuid.uuid4())
            conn.execute("insert into platform_connection (id, tenant_id, platform, external_account, credentials_enc, status) values (%s, %s, 'shopify', %s, '', %s)",
                         (cid, tenant, shop + ".myshopify.com", status))
            conn.execute("insert into metric_snapshot (tenant_id, connection_id, metric_key, observed_on, value_numeric, synced_at) values (%s, %s, 'orders', %s, 3, now())",
                         (tenant, cid, last))
            conn.execute("insert into sync_run (tenant_id, connection_id, trigger, window_start, window_end, status, finished_at) values (%s, %s, 'manual', %s, %s, 'succeeded', %s)",
                         (tenant, cid, last - timedelta(days=30), last + timedelta(days=1), datetime(last.year, last.month, last.day, 23, tzinfo=timezone.utc) + timedelta(days=1)))

    def gone(raw):
        answer = httpx.get(world.base + "/api/kpis?days=90", headers={"Authorization": "Bearer " + raw}, timeout=30)
        assert answer.status_code == 200, answer.text
        return [d["label"] for d in answer.json()["disconnected"]]

    assert gone(every) == ["old.myshopify.com"]
    assert gone(limited) == []


# ---------------------------------------------------------------------------------------------- a refusal names its boxes
#: one field each platform turns down before it asks anyone anything
TURNED_DOWN = [
    ("harvest", "account_id", "12345x"), ("meta", "ad_account_id", "abc"), ("amazon_sp_api", "marketplace_ids", "!!!"), ("shopmonkey", "currency", "US"),
    ("autotask", "username", "not-an-address"), ("shopee", "partner_id", "abc"), ("tiktok", "advertiser_id", "abc"), ("square", "location_id", "!!"),
    ("lazada", "country", "zz"), ("servicetitan", "tenant_id", "abc"), ("msgraph", "tenant_id", "!!"), ("salesforce", "currency", "US"),
    ("ninjaone", "epoch_unit", "hours"), ("connectwise", "api_url", "abc123456"),
]


def platform_fields(platform: str, over: dict) -> dict:
    from app.connectors.registry import registry

    return {**{f.key: "abc123456" for f in registry.get(platform).credential_fields if not f.optional}, **over}


@pytest.mark.parametrize("platform,field,typed", TURNED_DOWN)
def test_a_refused_platform_form_says_which_box(world, platform, field, typed):
    answer = world.call("POST", "/api/platforms/%s/connections" % platform, json={"credentials": platform_fields(platform, {field: typed})})
    assert answer.status_code == 422, answer.text
    assert answer.json()["fields"][:1] == [field], answer.text


def test_a_missing_field_is_named_and_an_unknown_one_marks_nothing(world):
    answer = world.call("POST", "/api/platforms/harvest/connections", json={"credentials": platform_fields("harvest", {"access_token": ""})})
    assert answer.json()["fields"] == ["access_token"], answer.text
    answer = world.call("POST", "/api/platforms/harvest/connections", json={"credentials": {"nothing_like_it": "1"}})
    assert answer.status_code == 422 and answer.json()["fields"] == [], answer.text


def test_an_address_that_cannot_be_used_names_its_box(monkeypatch):
    from app.connectors import stored

    monkeypatch.delenv("ALLOW_PRIVATE_CONNECTOR_HOSTS", raising=False)
    for platform, field in (("odoo", "base_url"), ("connectwise", "api_url"), ("salesforce", "instance_url")):
        with pytest.raises(stored.BadCredentials) as refused:
            stored.clean_fields(platform, platform_fields(platform, {field: "http://example.com"}))
        assert refused.value.fields == [field]


@pytest.mark.parametrize("error,words,expected", [
    ("AuthExpired", "the token was refused (401)", ["access_token"]),
    ("AuthRevoked", "the app was removed", ["access_token"]),
    ("AuthExpired", "that account id is not one this token reads", ["account_id"]),
    ("AuthExpired", "no access to company 555123", ["account_id"]),
    ("AuthExpired", "this token has no permission to read invoices", []),
    ("ConnectorError", "the answer could not be read", []),
])
def test_a_platforms_own_refusal_marks_the_box_it_is_about(monkeypatch, error, words, expected):
    from app.api import platforms, refused
    from app.connectors import base

    class Refusing:
        external_account = "555123"

        async def verify(self):
            raised = getattr(base, error)(words)
            raised.retryable = error == "AuthExpired"
            raise raised

        async def aclose(self):
            return None

    monkeypatch.setattr(platforms.stored, "build", lambda platform, account, values: Refusing())
    with pytest.raises(refused.Refused) as answered:
        asyncio.run(platforms.try_out("harvest", "", {"account_id": "555123", "access_token": "token-123456"}))
    assert answered.value.fields == expected, answered.value.detail


@pytest.mark.parametrize("tool,fields,first", [
    ("dropbox", {"app_secret": "s", "inbox_folder": "receipts", "filed_folder": "/filed", "access_token": "t"}, "inbox_folder"),
    ("dropbox", {"app_secret": "s", "inbox_folder": "/inbox", "filed_folder": "/inbox/done", "access_token": "t"}, "filed_folder"),
    ("dropbox", {"app_secret": "s", "inbox_folder": "/inbox", "filed_folder": "/filed", "code": "c"}, "app_key"),
    ("meta_ads", {"access_token": "t", "ad_account_id": "abc"}, "ad_account_id"),
    ("clickup", {"token": "t"}, "list_id"),
    ("track17", {"key": "wrong-key-000000"}, "key"),
])
def test_a_refused_tool_form_says_which_box(world, tool, fields, first):
    # a first connection: connected again, a plain setting already held is not asked for
    answer = world.call("POST", "/api/tools/%s" % tool, key="other", json={"fields": fields})
    assert answer.status_code == 422, answer.text
    assert answer.json()["fields"][:1] == [first], answer.text


@pytest.mark.parametrize("fields,expected", [
    ({"handle": "ana.bsky.social"}, ["app_password"]),
    ({"handle": "@", "app_password": "abcd-efgh-ijkl-mnop"}, ["handle"]),
    ({"handle": "ana.bsky.social", "app_password": "p" * 1001}, ["app_password"]),
])
def test_a_refused_social_account_says_which_box(world, fields, expected):
    answer = world.call("POST", "/api/social/accounts", json={"network": "bluesky", "fields": fields})
    assert answer.status_code == 422, answer.text
    assert answer.json()["fields"] == expected, answer.text
