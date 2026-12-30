"""What somebody using the product every day ran into, against real Postgres as the request role: taking a signing request back, the dates an answer was given, a calendar
month of figures, working the plan out again after a delivery, the keys, stores and clients screen, and the monthly email.

Every refusal is paired with the same call succeeding for the caller who should have it. Like the other database suites this drops and recreates the `public` schema of
ANALYTICS_TEST_DSN, so aim it at a scratch database.
"""
from __future__ import annotations

import asyncio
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
              "036_report_schedule.sql")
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
