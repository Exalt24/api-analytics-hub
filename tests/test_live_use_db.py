"""What somebody using the product every day ran into, against real Postgres as the request role: taking a signing request back, the dates an answer was given, a calendar
month of figures, working the plan out again after a delivery, the keys, stores and clients screen, and the monthly email.

Every refusal is paired with the same call succeeding for the caller who should have it. Like the other database suites this drops and recreates the `public` schema of
ANALYTICS_TEST_DSN, so aim it at a scratch database.
"""
from __future__ import annotations

import asyncio
import dataclasses
import base64
import json
import os
import smtplib
import sys
import uuid
from contextlib import AsyncExitStack
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

httpx = pytest.importorskip("httpx")
pytest.importorskip("fastapi")
pytest.importorskip("pptx")

from inventory_fixtures import DSN, TODAY, add_tenant, admin_rows, needs_db, run  # noqa: E402

pytestmark = needs_db

import psycopg  # noqa: E402

from app.api.auth import generate_key, hash_key  # noqa: E402
from app.connectors.registry import registry  # noqa: E402
from app.crypto import CredentialCipher  # noqa: E402
from app.db import Database  # noqa: E402
from app.esign import certificate, service  # noqa: E402
from app.esign.errors import AlreadySigned, RequestWithdrawn, WithdrawUnavailable  # noqa: E402
from app.inventory import store  # noqa: E402
from app.report import schedule  # noqa: E402
from report_fixtures import both_months  # noqa: E402
from test_inventory_db import seed  # noqa: E402
from test_report_service_db import _seed  # noqa: E402

MIGRATIONS = ("001_init.sql", "002_control_plane.sql", "003_api_keys.sql", "004_observability.sql", "006_ga4_metrics.sql", "007_meta_metrics.sql", "008_search_metrics.sql",
              "009_report_runs.sql", "016_esign.sql", "020_inventory_planning.sql", "021_purchase_orders.sql", "033_ordered_since_plan.sql", "035_esign_withdraw.sql",
              "036_report_schedule.sql", "039_report_schedule_problem.sql", "053_key_limits.sql", "081_api_key_zone.sql",
              "053_receipt_correction.sql", "060_inventory_from_store.sql", "061_order_line_store.sql", "066_variant_listed_on.sql",
              "068_sync_failure_spacing.sql", "071_send_marks.sql")
CREDENTIAL_KEYS = "1:" + base64.urlsafe_b64encode(b"k" * 32).decode().rstrip("=")
AGENCY = "agency-secret-for-tests-only"
DOCUMENT = b"%PDF-1.4\nService agreement.\n%%EOF\n"


class World:
    pass


def add_key(tenant: str, role: str) -> str:
    raw = generate_key()
    admin_rows("insert into api_key (tenant_id, key_hash, label, role) values (%s, %s, %s, %s)", (tenant, hash_key(raw), "test-" + role, role))
    return raw


@pytest.fixture(scope="module")
def world():
    w = World()
    a, b = uuid.uuid4(), uuid.uuid4()
    with psycopg.connect(DSN, autocommit=True) as conn, conn.cursor() as cur:
        cur.execute("drop schema if exists public cascade; create schema public")
        for name in MIGRATIONS:
            cur.execute((ROOT / "migrations" / name).read_text(encoding="utf-8"))
        cur.execute("grant usage on schema public to sync_worker")
        _seed(cur, a, "live-a", both_months())
        cur.execute("select set_config('app.tenant_id', %s, false)", (str(b),))
        cur.execute("insert into tenant (id, slug, name) values (%s, 'live-b', 'LIVE-B')", (b,))
    w.a, w.b = str(a), str(b)
    w.keys = {name: add_key(tenant, role) for name, tenant, role in (
        ("a_admin", w.a, "admin"), ("a_operator", w.a, "operator"), ("a_viewer", w.a, "viewer"), ("b_admin", w.b, "admin"), ("b_viewer", w.b, "viewer"))}
    return w


@pytest.fixture(scope="module")
def client(world):
    before = {k: os.environ.get(k) for k in ("DATABASE_URL", "CREDENTIAL_KEYS")}
    os.environ["DATABASE_URL"] = DSN
    os.environ.setdefault("DASHBOARD_ORIGIN", "http://localhost:3000")
    from app.api.main import app as fastapi_app

    loop = asyncio.new_event_loop()
    c = httpx.AsyncClient(transport=httpx.ASGITransport(app=fastapi_app), base_url="http://test", timeout=60)
    stack = AsyncExitStack()
    loop.run_until_complete(stack.enter_async_context(fastapi_app.router.lifespan_context(fastapi_app)))
    yield loop, c
    loop.run_until_complete(stack.aclose())
    loop.run_until_complete(c.aclose())
    loop.close()
    for key, value in before.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value


def call(client, method, url, key=None, **kw):
    loop, c = client
    headers = {"Authorization": "Bearer %s" % key} if key else {}
    return loop.run_until_complete(getattr(c, method)(url, headers=headers, **kw))


def with_db(fn):
    async def go():
        db = Database(DSN, max_size=4)
        await db.connect()
        try:
            return await fn(db)
        finally:
            await db.close()
    return run(go())


def make_request(client, world) -> dict:
    r = call(client, "post", "/api/esign/requests", world.keys["a_operator"], json={
        "document_b64": base64.b64encode(DOCUMENT).decode(), "document_name": "Service agreement.pdf", "signer_name": "Ana Reyes", "signer_email": "ana@example.com",
        "expires_in_hours": 72})
    assert r.status_code in (200, 201), r.text
    return r.json()


# ------------------------------------------------------------------------------------------------ signing

def test_a_waiting_request_can_be_withdrawn_once_and_then_neither_signed_nor_declined(client, world):
    made = make_request(client, world)
    url = "/api/esign/requests/%s/withdraw" % made["id"]
    assert call(client, "post", url, world.keys["a_viewer"]).status_code == 403
    assert call(client, "post", url, world.keys["b_admin"]).status_code == 404
    first = call(client, "post", url, world.keys["a_operator"])
    assert (first.status_code, first.json()) == (200, {"status": "withdrawn"})
    assert call(client, "post", url, world.keys["a_operator"]).status_code == 200
    events = [r[0] for r in admin_rows("select kind from esign_event where request_id = %s order by seq", (made["id"],))]
    assert events == ["created", "withdrawn"]

    async def answer(db):
        with pytest.raises(RequestWithdrawn):
            await service.decline(db, world.a, made["id"], actor="client")
        return await service.view_request(db, world.a, made["id"], actor="client", role="viewer")

    assert with_db(answer)["withdrawn_at"]
    assert call(client, "post", "/api/esign/requests/%s/decline" % made["id"], world.keys["a_viewer"]).status_code == 409
    row = next(r for r in call(client, "get", "/api/esign/requests", world.keys["a_admin"]).json()["requests"] if r["id"] == made["id"])
    assert (row["status"], bool(row["withdrawn_at"]), row["declined_at"]) == ("withdrawn", True, None)


def test_a_declined_request_carries_the_day_and_cannot_be_withdrawn(client, world):
    made = make_request(client, world)
    assert call(client, "post", "/api/esign/requests/%s/decline" % made["id"], world.keys["a_viewer"]).status_code == 200
    assert call(client, "post", "/api/esign/requests/%s/withdraw" % made["id"], world.keys["a_operator"]).status_code == 409
    row = next(r for r in call(client, "get", "/api/esign/requests", world.keys["a_admin"]).json()["requests"] if r["id"] == made["id"])
    assert row["declined_at"].startswith(datetime.now(timezone.utc).strftime("%Y-%m-%d"))


def test_a_signed_certificate_tells_a_person_what_to_do_and_names_no_command(client, world):
    made = make_request(client, world)

    async def go(db):
        view = await service.view_request(db, world.a, made["id"], actor="client", role="viewer")
        await service.sign(db, world.a, made["id"], actor="client", typed_name="Ana Reyes", consent=True, consent_version=view["consent_version"],
                           document_sha256=view["document_sha256"], user_agent="test", client_addr="203.0.113.5", pii_key=b"test-key-not-a-secret")
        with pytest.raises(AlreadySigned):
            await service.withdraw(db, world.a, made["id"], actor="key")
        return certificate.render_text(await service.issue_certificate(db, world.a, made["id"], actor="client"))

    text = with_db(go)
    assert "python" not in text and "app.esign" not in text
    assert "send both to the sender" in text


def test_a_database_without_the_migration_says_so_and_changes_nothing(client, world):
    made = make_request(client, world)
    admin_rows("alter table esign_request drop constraint esign_request_status_check")
    admin_rows("alter table esign_event drop constraint esign_event_kind_check")
    admin_rows("alter table esign_event add constraint esign_event_kind_check check (kind in ('created','viewed','consented','signed','expired','declined','verified')) not valid")
    admin_rows("alter table esign_request add constraint esign_request_status_check check (status in ('pending','signed','declined','expired')) not valid")
    try:
        r = call(client, "post", "/api/esign/requests/%s/withdraw" % made["id"], world.keys["a_operator"])
        assert r.status_code == 409 and "035" in r.json()["detail"]

        async def go(db):
            with pytest.raises(WithdrawUnavailable):
                await service.withdraw(db, world.a, made["id"], actor="key")

        with_db(go)
        assert admin_rows("select status from esign_request where id = %s", (made["id"],))[0][0] == "pending"
    finally:
        admin_rows((ROOT / "migrations" / "035_esign_withdraw.sql").read_text(encoding="utf-8").replace("%", "%%"))


# ------------------------------------------------------------------------------------------------ a calendar month

def test_the_figures_of_a_calendar_month_come_with_the_month_before(client, world):
    r = call(client, "get", "/api/kpis?month=2026-10", world.keys["a_viewer"])
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["window_days"] == 31
    assert {p["observed_on"][:7] for p in body["points"]} == {"2026-10"}
    assert {p["observed_on"][:7] for p in body["earlier_points"]} == {"2026-09"}
    for bad in ("2026-13", "October", "1999-01", "2999-01"):
        assert call(client, "get", "/api/kpis?month=" + bad, world.keys["a_viewer"]).status_code == 400, bad


# ------------------------------------------------------------------------------------------------ the plan

def test_a_recalculated_plan_counts_what_was_received_since_the_stock_was_read(client, world):
    tenant = str(add_tenant("plan-" + uuid.uuid4().hex[:6]))

    async def go(db):
        ids = await seed(db, tenant)
        async with db.tenant(tenant) as conn:
            await store.make_plan(conn, tenant, TODAY)
            first = await conn.fetchrow("select suggested_qty, available from inventory_plan_line where variant_id = $1::uuid", ids["tee"])
            order = await conn.fetchval("select (inventory_po_create_from_plan('Acme Goods', 'test')).id")
            await conn.execute("select (inventory_po_move($1::uuid, 'ordered', 'test', null, null, null)).id", order)
            line = await conn.fetchval("select id from inventory_purchase_order_line where order_id = $1", order)
            await conn.execute("select (inventory_po_receive($1::uuid, $2, $3, false, 'test', null)).id", order, line, first["suggested_qty"])
        async with db.tenant(tenant) as conn:
            as_of, variants = await store.recalculate(conn, tenant, TODAY)
            after = await conn.fetchrow("""select l.suggested_qty, l.available from inventory_plan_line l join inventory_plan_run r on r.id = l.run_id
                                            where l.variant_id = $1::uuid order by r.as_of desc limit 1""", ids["tee"])
        return first, after, as_of, variants

    first, after, as_of, variants = with_db(go)
    assert first["suggested_qty"] > 0
    assert (after["available"], after["suggested_qty"]) == (first["available"] + first["suggested_qty"], 0)
    assert (as_of, variants) == (TODAY, 4)


def test_recalculating_needs_a_key_that_writes_and_a_plan_to_start_from(client, world):
    assert call(client, "post", "/api/inventory/plan", world.keys["a_viewer"]).status_code == 403
    assert call(client, "post", "/api/inventory/plan", world.keys["b_admin"]).status_code == 404


# ------------------------------------------------------------------------------------------------ keys, stores and clients

def test_an_admin_makes_a_key_and_revokes_it_and_no_other_account_can_touch_it(client, world):
    assert call(client, "get", "/api/access", world.keys["a_operator"]).status_code == 403
    made = call(client, "post", "/api/access/keys", world.keys["a_admin"], json={"label": "Ana", "role": "viewer"})
    assert made.status_code == 201, made.text
    raw, key_id = made.json()["key"], made.json()["id"]
    assert call(client, "get", "/api/me", raw).json()["role"] == "viewer"
    listed = {k["id"]: k for k in call(client, "get", "/api/access", world.keys["a_admin"]).json()["keys"]}
    assert listed[key_id]["revoked_at"] is None and sum(k["current"] for k in listed.values()) == 1
    assert raw not in json.dumps(list(listed.values()))
    # another account's admin neither sees it nor can revoke it: api_key has no row level security, so this is the door's own check
    assert key_id not in [k["id"] for k in call(client, "get", "/api/access", world.keys["b_admin"]).json()["keys"]]
    assert call(client, "post", "/api/access/keys/%s/revoke" % key_id, world.keys["b_admin"]).status_code == 404
    assert call(client, "get", "/api/me", raw).status_code == 200
    mine = next(k["id"] for k in listed.values() if k["current"])
    assert call(client, "post", "/api/access/keys/%s/revoke" % mine, world.keys["a_admin"]).status_code == 409
    assert call(client, "post", "/api/access/keys/nonsense/revoke", world.keys["a_admin"]).status_code == 404
    assert call(client, "post", "/api/access/keys/%s/revoke" % key_id, world.keys["a_admin"]).status_code == 200
    assert call(client, "get", "/api/me", raw).status_code == 401


def test_a_store_is_connected_with_its_token_encrypted_and_only_with_a_credential_key(client, world, monkeypatch):
    body = {"shop": "https://Ana-Store.myshopify.com/admin", "access_token": "shpat_secret_token_value"}
    monkeypatch.delenv("CREDENTIAL_KEYS", raising=False)
    assert call(client, "get", "/api/access", world.keys["b_admin"]).json()["can_connect_store"] is False
    assert call(client, "post", "/api/access/connections", world.keys["b_admin"], json=body).status_code == 409
    monkeypatch.setenv("CREDENTIAL_KEYS", CREDENTIAL_KEYS)
    assert call(client, "post", "/api/access/connections", world.keys["a_operator"], json=body).status_code == 403
    assert call(client, "post", "/api/access/connections", world.keys["b_admin"], json={**body, "shop": "example.com"}).status_code == 422
    made = call(client, "post", "/api/access/connections", world.keys["b_admin"], json=body)
    assert made.status_code == 201, made.text
    assert call(client, "post", "/api/access/connections", world.keys["b_admin"], json=body).status_code == 409
    tenant, shop, blob = admin_rows("select tenant_id::text, external_account, credentials_enc from platform_connection where id = %s", (made.json()["id"],))[0]
    assert (tenant, shop) == (world.b, "ana-store.myshopify.com")
    assert b"shpat_secret_token_value" not in bytes(blob)
    plain = CredentialCipher().decrypt(bytes(blob), CredentialCipher.aad(tenant, made.json()["id"], "shopify"))
    assert json.loads(plain.reveal()) == {"access_token": "shpat_secret_token_value"}


def test_a_client_is_added_only_with_the_agency_key(client, world, monkeypatch):
    body = {"name": "Cedar Goods", "slug": "cedar", "agency_key": AGENCY}
    monkeypatch.delenv("AGENCY_KEY", raising=False)
    assert call(client, "post", "/api/access/clients", world.keys["a_admin"], json=body).status_code == 403
    monkeypatch.setenv("AGENCY_KEY", "short")
    assert call(client, "post", "/api/access/clients", world.keys["a_admin"], json={**body, "agency_key": "short"}).status_code == 403
    monkeypatch.setenv("AGENCY_KEY", AGENCY)
    assert call(client, "post", "/api/access/clients", world.keys["a_operator"], json=body).status_code == 403
    assert call(client, "post", "/api/access/clients", world.keys["a_admin"], json={**body, "agency_key": AGENCY + "x"}).status_code == 403
    assert call(client, "post", "/api/access/clients", world.keys["a_admin"], json={**body, "slug": "admin"}).status_code == 422
    made = call(client, "post", "/api/access/clients", world.keys["a_admin"], json=body)
    assert made.status_code == 201, made.text
    me = call(client, "get", "/api/me", made.json()["key"]).json()
    assert (me["account"], me["slug"], me["role"]) == ("Cedar Goods", "cedar", "admin")
    assert call(client, "post", "/api/access/clients", world.keys["a_admin"], json=body).status_code == 409


# ------------------------------------------------------------------------------------------------ the monthly email

def test_the_schedule_is_saved_by_a_key_that_may_send_reports_and_read_only_by_its_account(client, world):
    body = {"email": "owner@example.com", "day_of_month": 5, "enabled": True}
    assert call(client, "post", "/api/reports/schedule", world.keys["a_viewer"], json=body).status_code == 403
    assert call(client, "post", "/api/reports/schedule", world.keys["a_admin"], json={**body, "email": "two@example.com,other@example.com"}).status_code == 422
    assert call(client, "post", "/api/reports/schedule", world.keys["a_admin"], json={**body, "day_of_month": 31}).status_code == 422
    assert call(client, "post", "/api/reports/schedule", world.keys["a_admin"], json=body).status_code == 200
    assert call(client, "get", "/api/reports/schedule", world.keys["a_viewer"]).json()["schedule"] == body
    assert call(client, "get", "/api/reports/schedule", world.keys["b_viewer"]).json()["schedule"] is None
    # a page that showed an older setting, or none, saves nothing over the one stored
    newer = {**body, "day_of_month": 9}
    for seen in (None, {**body, "email": "older@example.com"}):
        refused = call(client, "post", "/api/reports/schedule", world.keys["a_admin"], json={**newer, "seen": seen})
        assert refused.status_code == 409 and "changed since this page was read" in refused.json()["detail"]
    assert call(client, "get", "/api/reports/schedule", world.keys["a_viewer"]).json()["schedule"] == body
    saved = call(client, "post", "/api/reports/schedule", world.keys["a_admin"], json={**newer, "seen": body})
    assert saved.status_code == 200 and saved.json() == newer
    assert call(client, "post", "/api/reports/schedule", world.keys["a_admin"], json={**body, "seen": newer}).status_code == 200


def test_last_months_report_is_mailed_once_on_its_day_and_a_failure_is_tried_again(client, world):
    admin_rows("delete from report_schedule")
    for tenant, email in ((world.a, "owner@example.com"), (world.b, "nostore@example.com")):
        admin_rows("insert into report_schedule (tenant_id, email, day_of_month) values (%s, %s, 5)", (tenant, email))
    sent: list = []
    broken = [True]

    def send(message):
        if broken.pop() if broken else False:
            raise smtplib.SMTPServerDisconnected("gone")
        sent.append(message)

    def due(today):
        async def go(db):
            worker = Database(DSN, role="sync_worker", min_size=1, max_size=1)
            await worker.connect()
            try:
                return {o.tenant_id: o.state for o in await schedule.send_due(db, worker, send, today=today)}
            finally:
                await worker.close()
        return with_db(go)

    assert due(date(2026, 11, 4)) == {}
    first = due(date(2026, 11, 5))
    assert first == {world.a: "failed", world.b: "failed"}, "the mail server dropped one, and the other has no store"
    assert due(date(2026, 11, 6))[world.a] == "sent"
    assert due(date(2026, 11, 7))[world.a] == "already_sent"
    assert [(m["To"], m["Subject"]) for m in sent] == [("owner@example.com", "live-a: report for October 2026")]
    deck = list(sent[0].iter_attachments())[0]
    assert deck.get_filename() == "monthly_report_2026-10.pptx" and deck.get_content()[:2] == b"PK"


def test_mail_settings_are_checked_before_anything_is_sent():
    for env in ({}, {"SMTP_HOST": "mail.example.com"}, {"SMTP_HOST": "mail.example.com", "SMTP_FROM": "a@example.com", "SMTP_SECURITY": "none"},
                {"SMTP_HOST": "mail.example.com", "SMTP_FROM": "a@example.com", "SMTP_SECURITY": "plain"}):
        with pytest.raises(schedule.MailNotSet):
            schedule.smtp_sender(env)
    assert callable(schedule.smtp_sender({"SMTP_HOST": "127.0.0.1", "SMTP_FROM": "a@example.com", "SMTP_SECURITY": "none"}))


# ------------------------------------------------------------------------------------------------ a store that needs putting right

def account(name: str) -> tuple[str, str]:
    tenant = str(uuid.uuid4())
    admin_rows("insert into tenant (id, slug, name) values (%s, %s, %s)", (tenant, "%s-%s" % (name, tenant[:6]), name))
    return tenant, add_key(tenant, "admin")


def connect(client, key, shop, token="shpat_first_token_value", name=None) -> str:
    made = call(client, "post", "/api/access/connections", key, json={"shop": shop, "access_token": token, **({"name": name} if name else {})})
    assert made.status_code == 201, made.text
    return made.json()["id"]


def token_of(tenant, connection) -> str:
    blob = admin_rows("select credentials_enc from platform_connection where id = %s", (connection,))[0][0]
    return json.loads(CredentialCipher().decrypt(bytes(blob), CredentialCipher.aad(tenant, connection, "shopify")).reveal())["access_token"]


def stores(client, key):
    return [(s["shop"], s["id"]) for s in call(client, "get", "/api/access", key).json()["stores"]]


def test_a_mistyped_token_is_replaced_and_a_store_with_no_figures_is_removed_altogether(client, world, monkeypatch):
    monkeypatch.setenv("CREDENTIAL_KEYS", CREDENTIAL_KEYS)
    tenant, key = account("fix")
    cid = connect(client, key, "fix-one.myshopify.com")
    assert stores(client, key) == [("fix-one.myshopify.com", cid)]
    again = call(client, "post", "/api/access/connections", key, json={"shop": "fix-one.myshopify.com", "access_token": "shpat_other_value"})
    assert again.status_code == 409 and "Replace token" in again.json()["detail"]
    url = "/api/access/connections/%s/" % cid
    for who, status in ((add_key(tenant, "operator"), 403), (world.keys["b_admin"], 404)):
        assert call(client, "post", url + "token", who, json={"access_token": "shpat_new_token_value"}).status_code == status
        assert call(client, "post", url + "disconnect", who).status_code == status
    assert token_of(tenant, cid) == "shpat_first_token_value"
    assert call(client, "post", url + "token", key, json={"access_token": " shpat_new_token_value "}).status_code == 200
    assert token_of(tenant, cid) == "shpat_new_token_value"
    assert call(client, "post", url + "disconnect", key).json() == {"id": cid, "figures_kept": False}
    assert stores(client, key) == [] and admin_rows("select count(*) from platform_connection where id = %s", (cid,))[0][0] == 0
    assert call(client, "post", url + "disconnect", key).status_code == 404
    assert call(client, "post", "/api/access/connections/nonsense/disconnect", key).status_code == 404


def test_disconnecting_a_store_with_figures_keeps_them_forgets_the_token_and_it_can_come_back(client, world, monkeypatch):
    monkeypatch.setenv("CREDENTIAL_KEYS", CREDENTIAL_KEYS)
    tenant, key = account("keep")
    old, live = connect(client, key, "keep-old.myshopify.com"), connect(client, key, "keep-live.myshopify.com")
    for cid, age in ((old, 30), (live, 1)):
        admin_rows("insert into metric_snapshot (tenant_id, connection_id, metric_key, observed_on, value_numeric, synced_at) "
                   "values (%s, %s, 'orders', current_date, 3, now() - make_interval(days => %s))", (tenant, cid, age))
    assert call(client, "post", "/api/access/connections/%s/disconnect" % old, key).json() == {"id": old, "figures_kept": True}
    status, blob = admin_rows("select status, credentials_enc from platform_connection where id = %s", (old,))[0]
    assert (status, bytes(blob)) == ("revoked", b"")
    assert stores(client, key) == [("keep-live.myshopify.com", live)]
    body = call(client, "get", "/api/kpis?days=7", key).json()
    assert sum(p["value_numeric"] for p in body["points"]) == 6, "the saved figures still show"
    age = datetime.now(timezone.utc) - datetime.fromisoformat(body["last_synced_at"])
    assert age < timedelta(days=2), "a disconnected store does not make the page read as stale"
    assert call(client, "post", "/api/sync", key, json={"connection_id": old, "days": 7}).status_code == 409
    assert connect(client, key, "keep-old.myshopify.com", "shpat_back_again_value") == old
    assert (token_of(tenant, old), admin_rows("select status from platform_connection where id = %s", (old,))[0][0]) == ("shpat_back_again_value", "active")


# ------------------------------------------------------------------------------------------------ the sync log and a second sync

def shop_answering(orders):
    from app.connectors.shopify import ShopifyConnector

    def handler(request):
        return httpx.Response(200, json={"data": {"shop": {"currencyCode": "USD"}, "orders": {"pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": orders}}})

    return ShopifyConnector(shop_domain="quiet.myshopify.com", access_token="t", client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))


def test_a_day_whose_orders_are_gone_at_the_next_sync_reads_zero(client, world, monkeypatch):
    monkeypatch.setenv("CREDENTIAL_KEYS", CREDENTIAL_KEYS)
    tenant, key = account("quiet")
    cid = connect(client, key, "quiet.myshopify.com")
    today = datetime.now(timezone.utc).date()
    day = today - timedelta(days=2)
    order = {"processedAt": "%sT12:00:00Z" % day, "currentTotalPriceSet": {"shopMoney": {"amount": "100.00", "currencyCode": "USD"}}, "totalRefundedSet": {}, "customer": {"id": "c1"}}

    def sync(orders):
        from app.sync.runner import SyncRunner

        async def go(db):
            worker = Database(DSN, role="sync_worker", min_size=1, max_size=2)
            await worker.connect()
            connector = shop_answering(orders)
            try:
                return await SyncRunner(worker).run_once(tenant_id=tenant, connection_id=cid, connector=connector, window_start=today - timedelta(days=6), window_end=today + timedelta(days=1))
            finally:
                await connector.aclose()
                await worker.close()

        assert with_db(go).status == "succeeded"
        points = call(client, "get", "/api/kpis?days=7", key).json()["points"]
        return {(p["observed_on"], p["metric_key"]): p["value_numeric"] for p in points}

    first = sync([order])
    assert (first[(day.isoformat(), "orders")], first[(day.isoformat(), "gross_sales")]) == (1, 10000)
    assert len({d for d, _ in first}) == 7, "every synced day is there"
    second = sync([])
    assert (second[(day.isoformat(), "orders")], second[(day.isoformat(), "gross_sales")], second[(day.isoformat(), "customers")]) == (0, 0, 0)


def test_the_sync_log_is_narrowed_to_one_connection_and_says_what_kind_of_failure(client, world, monkeypatch):
    monkeypatch.setenv("CREDENTIAL_KEYS", CREDENTIAL_KEYS)
    tenant, key = account("log")
    one, two = connect(client, key, "log-one.myshopify.com"), connect(client, key, "log-two.myshopify.com")
    for cid, status, code, detail in ((one, "failed", "auth_expired", "access token rejected"), (two, "succeeded", None, None)):
        admin_rows("insert into sync_run (tenant_id, connection_id, trigger, window_start, window_end, status, error_code, error_detail) "
                   "values (%s, %s, 'manual', current_date - 7, current_date, %s, %s, %s)", (tenant, cid, status, code, detail))
    every = call(client, "get", "/api/runs", key).json()["runs"]
    assert sorted(r["connection_id"] for r in every) == sorted([one, two])
    only = call(client, "get", "/api/runs?connection_id=%s" % one, key).json()["runs"]
    assert [(r["connection_id"], r["status"], r["error_code"]) for r in only] == [(one, "failed", "auth_expired")]
    assert call(client, "get", "/api/runs?connection_id=nonsense", key).status_code == 422
    assert call(client, "get", "/api/runs?connection_id=%s" % one, world.keys["b_admin"]).json()["runs"] == []


def test_a_press_of_sync_now_says_when_it_was_asked_so_its_run_can_be_told_apart(client, world, monkeypatch):
    import app.api.main as main

    monkeypatch.setenv("CREDENTIAL_KEYS", CREDENTIAL_KEYS)
    tenant, key = account("press")
    cid = connect(client, key, "press.myshopify.com")
    monkeypatch.setitem(registry._specs, "shopify", dataclasses.replace(registry.get("shopify"), factory=lambda **named: shop_answering([])))
    asked = call(client, "post", "/api/sync", key, json={"connection_id": cid, "days": 2})
    assert asked.status_code == 202, asked.text
    queued = datetime.fromisoformat(asked.json()["queued_at"])
    runs = call(client, "get", "/api/runs?connection_id=%s" % cid, key).json()["runs"]
    assert [r["status"] for r in runs] == ["succeeded"] and datetime.fromisoformat(runs[0]["started_at"]) >= queued


def test_a_press_of_sync_now_stops_as_far_back_as_the_store_serves(client, world, monkeypatch):
    monkeypatch.setenv("CREDENTIAL_KEYS", CREDENTIAL_KEYS)
    tenant, key = account("reach")
    cid = connect(client, key, "reach.myshopify.com")
    monkeypatch.setitem(registry._specs, "shopify", dataclasses.replace(registry.get("shopify"), factory=lambda **named: shop_answering([])))
    admin_rows("insert into metric_snapshot (tenant_id, connection_id, metric_key, observed_on, value_numeric, currency) values (%s, %s, 'orders', current_date - 75, 29, null)", (tenant, cid))
    asked = call(client, "post", "/api/sync", key, json={"connection_id": cid, "days": 90})
    assert asked.status_code == 202, asked.text
    said = asked.json()
    assert (date.fromisoformat(said["window_end"]) - date.fromisoformat(said["window_start"])).days == 60 and said["limited_to_days"] == 60
    kept = admin_rows("select value_numeric from metric_snapshot where connection_id = %s and metric_key = 'orders' and observed_on = current_date - 75", (cid,))
    assert kept[0][0] == 29, "a day the store no longer serves keeps what was stored"
    assert call(client, "post", "/api/sync", key, json={"connection_id": cid, "days": 7}).json()["limited_to_days"] is None


# ------------------------------------------------------------------------------------------------ the monthly email with more than one store

def add_store(tenant, shop, name, month_rows=True):
    with psycopg.connect(DSN, autocommit=True) as conn, conn.cursor() as cur:
        cur.execute("insert into platform_connection (tenant_id, platform, external_account, display_name, credentials_enc) values (%s, 'shopify', %s, %s, %s) returning id",
                    (tenant, shop, name, b"ciphertext"))
        cid = cur.fetchone()[0]
        if month_rows:
            cur.execute("insert into metric_snapshot (tenant_id, connection_id, metric_key, observed_on, value_numeric, currency) "
                        "values (%s, %s, 'orders', '2026-10-05', 2, null), (%s, %s, 'gross_sales', '2026-10-05', 500, 'EUR'), "
                        "(%s, %s, 'refunds', '2026-10-05', 0, 'EUR'), (%s, %s, 'net_sales', '2026-10-05', 500, 'EUR')", (tenant, cid) * 4)
    return str(cid)


def mail_job(send, today):
    async def go(db):
        worker = Database(DSN, role="sync_worker", min_size=1, max_size=1)
        await worker.connect()
        try:
            return {o.tenant_id: o for o in await schedule.send_due(db, worker, send, today=today)}
        finally:
            await worker.close()
    return with_db(go)


def test_two_stores_get_a_deck_each_and_one_with_nothing_is_named(client, world):
    admin_rows("delete from report_schedule")
    tenant, key = account("pair")
    add_store(tenant, "pair-dollars.myshopify.com", "Dollar shop")
    add_store(tenant, "pair-euros.myshopify.com", "Euro shop")
    add_store(tenant, "pair-new.myshopify.com", "New shop", month_rows=False)
    admin_rows("insert into report_schedule (tenant_id, email, day_of_month) values (%s, 'pair@example.com', 1)", (tenant,))
    sent: list = []
    outcome = mail_job(sent.append, date(2026, 11, 2))[tenant]
    assert outcome.state == "sent", outcome.detail
    assert [a.get_filename() for a in sent[0].iter_attachments()] == ["monthly_report_2026-10_Dollar_shop.pptx", "monthly_report_2026-10_Euro_shop.pptx"]
    words = sent[0].get_body().get_content()
    assert "one slide deck for each store (Dollar shop, Euro shop)" in words and "No report for New shop: nothing was synced for October 2026." in words
    read = call(client, "get", "/api/reports/schedule", key).json()
    assert read["stores"] == 3 and read["last_sent"] == "2026-10"
    assert read["problem"] == "The October 2026 report went out. No report for New shop: nothing was synced for October 2026."
    assert mail_job(sent.append, date(2026, 11, 3))[tenant].state == "already_sent" and len(sent) == 1
    assert admin_rows("select count(*) from report_run where tenant_id = %s and delivered_at is null and status = 'done'", (tenant,))[0][0] == 0


def test_a_store_that_stopped_being_read_is_said_in_the_mail_and_on_the_reports_page(client, world):
    admin_rows("delete from report_schedule")
    tenant, key = account("lapsed")
    stopped = add_store(tenant, "lapsed.myshopify.com", "Kape shop")
    current = add_store(tenant, "current.myshopify.com", "Fresh shop")
    for cid, finished, window_end in ((stopped, "2026-10-20 09:00+00", "2026-10-20"), (current, "2026-11-01 09:00+00", "2026-10-31")):
        admin_rows("insert into sync_run (tenant_id, connection_id, trigger, window_start, window_end, status, finished_at) "
                   "values (%s, %s, 'manual', '2026-10-01', %s, 'succeeded', %s)", (tenant, cid, window_end, finished))
    admin_rows("insert into report_schedule (tenant_id, email, day_of_month) values (%s, 'lapsed@example.com', 1)", (tenant,))
    sent: list = []
    assert mail_job(sent.append, date(2026, 11, 2))[tenant].state == "sent"
    line = "Kape shop was last read in full for 19 October, so the October figures are missing days. Reconnect it and run a sync."
    words = " ".join(sent[0].get_body().get_content().split())
    assert line in words and "Fresh shop was last read" not in words
    assert call(client, "get", "/api/reports/schedule", key).json()["problem"] == "The October 2026 report went out. " + line


def test_a_day_the_mailed_deck_left_out_is_said_in_the_mail_though_it_was_only_yesterday(client, world):
    admin_rows("delete from report_schedule")
    tenant, key = account("halfday")
    cid = add_store(tenant, "halfday.myshopify.com", "Half shop")
    admin_rows("insert into metric_snapshot (tenant_id, connection_id, metric_key, observed_on, value_numeric, currency) values (%s, %s, 'orders', '2026-10-31', 1, null)", (tenant, cid))
    admin_rows("insert into sync_run (tenant_id, connection_id, trigger, window_start, window_end, status, finished_at) "
               "values (%s, %s, 'manual', '2026-10-01', '2026-11-01', 'succeeded', '2026-10-31 09:00+00')", (tenant, cid))
    admin_rows("insert into report_schedule (tenant_id, email, day_of_month) values (%s, 'halfday@example.com', 1)", (tenant,))
    sent: list = []
    assert mail_job(sent.append, date(2026, 11, 1))[tenant].state == "sent"
    words = " ".join(sent[0].get_body().get_content().split())
    assert "Half shop: 31 October was not read in full when this report was made, so it is left out." in words, words


def test_a_send_that_fails_is_said_on_the_page_in_plain_words_until_one_succeeds(client, world):
    admin_rows("delete from report_schedule")
    tenant, key = account("broken")
    add_store(tenant, "broken.myshopify.com", None)
    admin_rows("insert into report_schedule (tenant_id, email, day_of_month) values (%s, 'broken@example.com', 1)", (tenant,))

    def refuse(message):
        raise smtplib.SMTPServerDisconnected("gone")

    assert mail_job(refuse, date(2026, 11, 2))[tenant].state == "failed"
    assert call(client, "get", "/api/reports/schedule", key).json()["problem"] == (
        "The October 2026 report did not go out on 2026-11-02: the mail server could not be reached or did not accept the message. The server tries again every day, for three months.")
    assert mail_job(lambda message: None, date(2026, 11, 3))[tenant].state == "sent"
    assert call(client, "get", "/api/reports/schedule", key).json()["problem"] is None


@pytest.mark.parametrize("breaks_at, raised", [("data", "MaybeSent"), ("login", "SMTPServerDisconnected"), ("quit", None)])
def test_a_line_lost_after_the_message_was_handed_over_is_not_called_unsent(monkeypatch, breaks_at, raised):
    """Sent again the next day it would land twice; a goodbye that fails after the handover is not a failure at all."""
    class Server:
        def __init__(self, *args, **kwargs):
            pass

        def _drop(self, where):
            if breaks_at == where:
                raise smtplib.SMTPServerDisconnected("gone")

        def login(self, *args):
            self._drop("login")

        def data(self, body):
            self._drop("data")

        def send_message(self, message):
            self.data(b"")

        def quit(self):
            self._drop("quit")

        def close(self):
            pass

    monkeypatch.setattr(schedule.smtplib, "SMTP", Server)
    send = schedule.smtp_sender({"SMTP_HOST": "127.0.0.1", "SMTP_FROM": "a@example.com", "SMTP_SECURITY": "none", "SMTP_USER": "a", "SMTP_PASSWORD": "b"})
    message = schedule.report_mail(to="b@example.com", account="A", month="2026-11", decks=[(None, b"x")])
    if raised is None:
        send(message)
    else:
        with pytest.raises(Exception) as caught:
            send(message)
        assert type(caught.value).__name__ == raised


def test_each_stores_deck_is_downloaded_by_itself_from_the_figures_held_now(client, world):
    tenant, key = account("deck")
    first = add_store(tenant, "deck-one.myshopify.com", "One")
    get = lambda query="": call(client, "get", "/api/reports/monthly/2026-10/download" + query, key)  # noqa: E731
    before = get()
    assert before.status_code == 200, before.text
    admin_rows("update metric_snapshot set value_numeric = 9 where connection_id = %s and metric_key = 'orders'", (first,))
    assert get().content != before.content
    second = add_store(tenant, "deck-two.myshopify.com", "Two", month_rows=False)
    # a second store with nothing for the month leaves one deck to give, so no choice is asked for
    assert get().status_code == 200
    assert get("?connection_id=%s" % first).status_code == 200
    assert get("?connection_id=%s" % second).json()["detail"] == "No deck for October 2026: nothing was synced for October 2026."
    assert get("?connection_id=%s" % uuid.uuid4()).status_code == 404
    assert call(client, "get", "/api/reports/monthly/2026-10/download?connection_id=%s" % first, add_key(tenant, "viewer")).status_code == 404
    assert admin_rows("select count(*) from report_run where tenant_id = %s", (tenant,))[0][0] == 0


def test_a_month_that_never_went_out_is_tried_after_it_ends_and_built_again(client, world):
    admin_rows("delete from report_run where tenant_id = %s returning 1", (world.a,))
    assert call(client, "post", "/api/reports/schedule", world.keys["a_admin"], json={"email": "owner@example.com", "day_of_month": 28}).status_code == 200
    mailed = []

    def down(_message):
        raise smtplib.SMTPServerDisconnected("gone")

    assert mail_job(down, date(2026, 11, 30))[str(world.a)].state == "failed"
    first = admin_rows("select finished_at from report_run where tenant_id = %s and month = '2026-10'", (world.a,))
    # the mail server is back after the month has turned, before the chosen day comes round again
    sent_now = mail_job(mailed.append, date(2026, 12, 1))
    assert (sent_now[str(world.a)].month, sent_now[str(world.a)].state) == ("2026-10", "sent")
    assert "%s: report for October 2026" % admin_rows("select name from tenant where id = %s", (world.a,))[0][0] in [m["Subject"] for m in mailed]
    assert admin_rows("select finished_at from report_run where tenant_id = %s and month = '2026-10'", (world.a,)) > first, "the deck was built again"
    assert call(client, "get", "/api/reports/schedule", world.keys["a_admin"]).json()["problem"] is None
    assert str(world.a) not in mail_job(mailed.append, date(2026, 12, 2))


def test_once_the_store_is_read_again_the_page_says_the_sent_copy_is_short_and_gives_the_whole_one(client, world):
    admin_rows("delete from report_schedule")
    tenant, key = account("reread")
    store = add_store(tenant, "reread-%s.myshopify.com" % tenant[:6], "Kape shop")
    viewer = add_key(tenant, "viewer")
    read = ("insert into sync_run (tenant_id, connection_id, trigger, window_start, window_end, status, finished_at) "
            "values (%s, %s, 'manual', '2026-10-01', %s, 'succeeded', %s) returning 1")
    admin_rows(read, (tenant, store, "2026-10-20", "2026-10-20 09:00+00"))
    admin_rows("insert into report_schedule (tenant_id, email, day_of_month) values (%s, 'reread@example.com', 1)", (tenant,))
    assert mail_job(lambda message: None, date(2026, 11, 2))[tenant].state == "sent"
    before = call(client, "get", "/api/reports/schedule", key).json()
    assert before["stale_month"] is None and "Reconnect it" in before["problem"]
    admin_rows(read, (tenant, store, "2026-10-31", "2026-11-05 09:00+00"))
    after = call(client, "get", "/api/reports/schedule", key).json()
    assert after["stale_month"] == "2026-10" and "Reconnect" not in after["problem"]
    assert after["problem"].startswith("The October 2026 report went out before everything was read, so the copy sent is short.")
    sent = call(client, "get", "/api/reports/monthly/2026-10/download", key).content
    assert call(client, "get", "/api/reports/monthly/2026-10/download?fresh=true", key).content != sent
    # a reader is given what was sent, whatever it asks for
    assert call(client, "get", "/api/reports/monthly/2026-10/download?fresh=true", viewer).content == sent


def test_a_disconnected_store_does_not_end_the_days_read_beside_a_connected_one(client, world):
    tenant, key = account("swapped")
    old = add_store(tenant, "old-%s.myshopify.com" % tenant[:6], "Pop-up", month_rows=False)
    new = add_store(tenant, "new-%s.myshopify.com" % tenant[:6], "Main shop", month_rows=False)
    today = datetime.now(timezone.utc).date()
    start = (today.replace(day=1) - timedelta(days=1)).replace(day=1)
    for cid, window_end, finished in ((old, start + timedelta(days=9), start + timedelta(days=9)), (new, today, today)):
        admin_rows("insert into sync_run (tenant_id, connection_id, trigger, window_start, window_end, status, finished_at) "
                   "values (%s, %s, 'manual', %s, %s, 'succeeded', %s) returning 1", (tenant, cid, start, window_end, "%s 09:00+00" % finished))
    admin_rows("insert into metric_snapshot (tenant_id, connection_id, metric_key, observed_on, value_numeric, currency) "
               "values (%s, %s, 'net_sales', %s, 25, 'EUR') returning 1", (tenant, old, start))
    admin_rows("update platform_connection set status = 'revoked' where id = %s returning 1", (old,))
    got = call(client, "get", "/api/kpis?month=%s" % start.strftime("%Y-%m"), key).json()
    assert got["read_to"] == today.isoformat()
    assert got["disconnected"] == [{"label": "Pop-up", "last": (start + timedelta(days=8)).isoformat()}]
    one = call(client, "get", "/api/kpis?month=%s&connection_id=%s" % (start.strftime("%Y-%m"), old), key).json()
    assert one["read_to"] == (start + timedelta(days=9)).isoformat() and one["disconnected"] == []
    # with no store connected it is all there is to show, and it says where it ends
    admin_rows("update platform_connection set status = 'revoked' where id = %s returning 1", (new,))
    admin_rows("delete from sync_run where connection_id = %s returning 1", (new,))
    alone = call(client, "get", "/api/kpis?month=%s" % start.strftime("%Y-%m"), key).json()
    assert alone["read_to"] == (start + timedelta(days=9)).isoformat() and alone["disconnected"] == []


def test_a_store_connected_and_never_read_is_named_beside_the_totals_that_leave_it_out(client, world):
    tenant, key = account("neverread")
    read = add_store(tenant, "read-%s.myshopify.com" % tenant[:6], "Main shop", month_rows=False)
    today = datetime.now(timezone.utc).date()
    admin_rows("insert into sync_run (tenant_id, connection_id, trigger, window_start, window_end, status, finished_at) "
               "values (%s, %s, 'manual', %s, %s, 'succeeded', %s) returning 1", (tenant, read, today - timedelta(days=9), today, "%s 09:00+00" % today))
    admin_rows("insert into metric_snapshot (tenant_id, connection_id, metric_key, observed_on, value_numeric, currency) "
               "values (%s, %s, 'net_sales', %s, 25, 'EUR') returning 1", (tenant, read, today))
    assert call(client, "get", "/api/kpis", key).json()["unread_stores"] == []
    new = add_store(tenant, "new-%s.myshopify.com" % tenant[:6], "Second shop", month_rows=False)
    assert call(client, "get", "/api/kpis", key).json()["unread_stores"] == ["Second shop"]
    # chosen by itself, the page already says it is not synced
    assert call(client, "get", "/api/kpis?connection_id=%s" % new, key).json()["unread_stores"] == []


def short_report(name: str, shop: str, day: int = 1):
    """An account whose October report went out with its store read only to the 19th."""
    admin_rows("delete from report_schedule")
    tenant, key = account(name)
    store = add_store(tenant, "%s-%s.myshopify.com" % (name, tenant[:6]), shop)
    admin_rows("insert into sync_run (tenant_id, connection_id, trigger, window_start, window_end, status, finished_at) "
               "values (%s, %s, 'manual', '2026-10-01', '2026-10-20', 'succeeded', '2026-10-20 09:00+00') returning 1", (tenant, store))
    admin_rows("insert into report_schedule (tenant_id, email, day_of_month) values (%s, 'x@example.com', %s)", (tenant, day))
    return tenant, key, store


def test_disconnecting_the_store_a_report_was_short_of_is_not_called_reading_it(client, world):
    tenant, key, store = short_report("gaveup", "Kape shop")
    assert mail_job(lambda message: None, date(2026, 11, 2))[tenant].state == "sent"
    admin_rows("update platform_connection set status = 'revoked' where id = %s returning 1", (store,))
    after = call(client, "get", "/api/reports/schedule", key).json()
    assert after["stale_month"] is None
    assert after["problem"] == ("The October 2026 report went out before everything was read, so the copy sent is short. Kape shop has since been disconnected, "
                                "so the missing days were never read. Connect it again and run a sync to fill them.")


def test_a_key_that_cannot_build_a_deck_is_not_offered_a_corrected_one(client, world):
    tenant, key, store = short_report("readers", "Kape shop")
    assert mail_job(lambda message: None, date(2026, 11, 2))[tenant].state == "sent"
    admin_rows("insert into sync_run (tenant_id, connection_id, trigger, window_start, window_end, status, finished_at) "
               "values (%s, %s, 'manual', '2026-10-01', '2026-10-31', 'succeeded', '2026-11-05 09:00+00') returning 1", (tenant, store))
    seen = call(client, "get", "/api/reports/schedule", add_key(tenant, "viewer")).json()
    assert seen["stale_month"] is None and "someone with an admin or operator key can download the corrected deck" in seen["problem"]
    assert call(client, "get", "/api/reports/schedule", key).json()["stale_month"] == "2026-10"


def test_a_job_stopped_after_the_report_was_handed_over_does_not_send_it_again(client, world):
    admin_rows("delete from report_schedule")
    tenant, key = account("stopped")
    add_store(tenant, "stopped-%s.myshopify.com" % tenant[:6], None)
    admin_rows("insert into report_schedule (tenant_id, email, day_of_month) values (%s, 'x@example.com', 1)", (tenant,))
    marked = []

    def refuse(_message):
        marked.append(admin_rows("select count(*) from report_run where tenant_id = %s and sending_at is not null", (tenant,))[0][0])
        raise smtplib.SMTPServerDisconnected("gone")

    assert mail_job(refuse, date(2026, 11, 2))[tenant].state == "failed"
    assert marked == [1], "marked before the mail server is given it"
    assert admin_rows("select count(*) from report_run where tenant_id = %s and sending_at is not null", (tenant,))[0][0] == 0, "it did not leave"
    # what a job killed in the middle of the send leaves behind
    admin_rows("update report_run set sending_at = now() where tenant_id = %s returning 1", (tenant,))
    sent: list = []
    assert mail_job(sent.append, date(2026, 11, 3))[tenant].state == "unsure" and sent == []
    assert "may have gone out" in call(client, "get", "/api/reports/schedule", key).json()["problem"]


def test_a_month_the_job_never_ran_for_is_sent_late_and_an_older_promise_is_not_made_up(client, world):
    admin_rows("delete from report_schedule")
    tenant, key = account("downtime")
    add_store(tenant, "downtime-%s.myshopify.com" % tenant[:6], None)
    admin_rows("insert into report_schedule (tenant_id, email, day_of_month, updated_at) values (%s, 'x@example.com', 28, '2026-10-15')", (tenant,))
    sent: list = []
    mail_job(sent.append, date(2026, 12, 2))
    assert [m["Subject"].split("report for ")[1] for m in sent] == ["October 2026"], "September fell due before the email was saved"


def test_a_month_that_cannot_go_out_does_not_hide_what_is_said_about_one_that_went(client, world):
    tenant, key, store = short_report("twofaults", "Kape shop")
    admin_rows("update report_schedule set updated_at = '2026-08-15' returning 1")
    mail_job(lambda message: None, date(2026, 11, 2))
    problem = call(client, "get", "/api/reports/schedule", key).json()["problem"]
    assert "report did not go out on 2026-11-02" in problem and "Kape shop was last read in full for 19 October" in problem, problem


def test_a_disconnected_stores_saved_month_has_its_own_deck(client, world):
    admin_rows("delete from report_schedule")
    tenant, key = account("popup")
    add_store(tenant, "main-%s.myshopify.com" % tenant[:6], "Main shop")
    gone = add_store(tenant, "popup-%s.myshopify.com" % tenant[:6], "Pop-up store")
    admin_rows("update platform_connection set status = 'revoked' where id = %s returning 1", (gone,))
    assert call(client, "get", "/api/reports/monthly/2026-10/download", key).json()["detail"] == "Choose which store's deck to download."
    assert call(client, "get", "/api/reports/monthly/2026-10/download?connection_id=%s" % gone, key).status_code == 200
    admin_rows("insert into report_schedule (tenant_id, email, day_of_month) values (%s, 'x@example.com', 1)", (tenant,))
    sent: list = []
    assert mail_job(sent.append, date(2026, 11, 2))[tenant].state == "sent"
    assert len(list(sent[0].iter_attachments())) == 2
    assert "Pop-up store is disconnected. Its deck holds the sales saved for October 2026." in " ".join(sent[0].get_body().get_content().split())


def test_a_store_disconnected_after_its_last_sale_of_the_period_compared_with_is_named(client, world):
    tenant, key = account("across")
    old = add_store(tenant, "old-%s.myshopify.com" % tenant[:6], "Pop-up", month_rows=False)
    new = add_store(tenant, "new-%s.myshopify.com" % tenant[:6], "Main shop", month_rows=False)
    today = datetime.now(timezone.utc).date()
    this = today.replace(day=1)
    before = (this - timedelta(days=1)).replace(day=1)
    for cid, window_end, finished in ((old, before + timedelta(days=19), before + timedelta(days=19)), (new, today, today)):
        admin_rows("insert into sync_run (tenant_id, connection_id, trigger, window_start, window_end, status, finished_at) "
                   "values (%s, %s, 'manual', %s, %s, 'succeeded', %s) returning 1", (tenant, cid, before, window_end, "%s 09:00+00" % finished))
    admin_rows("insert into metric_snapshot (tenant_id, connection_id, metric_key, observed_on, value_numeric, currency) "
               "values (%s, %s, 'net_sales', %s, 25, 'EUR') returning 1", (tenant, old, before))
    admin_rows("update platform_connection set status = 'revoked' where id = %s returning 1", (old,))
    got = call(client, "get", "/api/kpis?month=%s" % this.strftime("%Y-%m"), key).json()
    assert got["disconnected"] == [{"label": "Pop-up", "last": (before + timedelta(days=18)).isoformat()}]
