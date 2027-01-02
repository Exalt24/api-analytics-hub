"""Review round 61: a pasted key with marks nobody can see, an error that held the key it was sending, a signer name with a direction mark, a product
title a spreadsheet cannot hold, a delivery receipt in message_payload, and application runs whose caller never heard how they ended."""
from __future__ import annotations

import asyncio
import dataclasses
import io
import json
import os
import sys
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
psycopg = pytest.importorskip("psycopg")
pytest.importorskip("asyncpg")

from app.connectors import shopify_access  # noqa: E402
from app.connectors.renewal import BadCredentials  # noqa: E402
from app.db import Database  # noqa: E402
from app.esign import consent  # noqa: E402
from app.jobs import hitl  # noqa: E402
from app.pasted import pasted  # noqa: E402
from app.smsgate import smpp  # noqa: E402
from app.sync.runner import SyncRunner  # noqa: E402

DSN = os.environ.get("ANALYTICS_TEST_DSN", "postgresql://analytics:analytics@127.0.0.1:5433/analytics")


def test_a_key_is_kept_without_the_marks_that_cannot_be_seen_and_a_curly_quote_is_refused():
    assert shopify_access.typed({"access_token": "shpat_0123\u200b"}) == {"access_token": "shpat_0123"}
    assert pasted("\u200e  Maria Santos\u2060 ") == "Maria Santos"
    with pytest.raises(BadCredentials, match="curly quote"):
        shopify_access.typed({"access_token": "\u201cshpat_0123\u201d"})


def test_a_platform_key_that_cannot_be_sent_is_refused_with_words_that_say_why(monkeypatch):
    from app.api import platforms
    from app.connectors.registry import registry

    class Sent:
        external_account = "shop"

        def __init__(self, **kwargs):
            pass

        async def verify(self):
            "\u201ckey\u201d".encode("ascii")

        async def aclose(self):
            pass

    monkeypatch.setitem(registry._specs, "odoo", dataclasses.replace(registry.get("odoo"), factory=Sent))
    monkeypatch.setattr(platforms.stored, "build", lambda platform, account, values: Sent())
    with pytest.raises(Exception) as refused:
        asyncio.run(platforms.try_out("odoo", "", {"api_key": "\u201ckey\u201d", "database": "plain"}))
    assert type(refused.value).__name__ == "Refused" and "curly quote" in str(getattr(refused.value, "detail", refused.value))
    assert "api_key" in str(vars(refused.value)) and "database" not in str(vars(refused.value))


def test_a_tool_key_that_cannot_be_sent_is_refused_with_words_that_say_why(monkeypatch):
    from types import SimpleNamespace

    from app.api import automations

    async def sent(*args):
        "\u201ckey\u201d".encode("ascii")

    monkeypatch.setattr(automations.tools, "connect", sent)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(db=None, worker_db=None)))
    body = SimpleNamespace(fields={"api_key": "\u201ckey\u201d", "workspace": "plain"})
    with pytest.raises(Exception) as refused:
        asyncio.run(automations.connect_tool("klaviyo", body, request, SimpleNamespace(tenant_id="t")))
    assert type(refused.value).__name__ == "Refused" and "curly quote" in str(getattr(refused.value, "detail", refused.value))
    assert "api_key" in str(vars(refused.value)) and "workspace" not in str(vars(refused.value))


def test_a_signer_name_with_a_mark_nobody_can_see_can_still_be_signed():
    for name in ("Maria Santos\u200e", "Maria\u200b Santos", "\u202aMaria Santos\u202c"):
        assert consent.names_match("Maria Santos", name), repr(name)
    assert not consent.names_match("Maria Santo", "Maria Santos\u200e")


def test_a_title_a_spreadsheet_cannot_hold_does_not_stop_the_workbook():
    openpyxl = pytest.importorskip("openpyxl")
    from test_inventory_workbook import build

    from app.inventory import workbook

    _items, _params, _promos, data = build(1)
    rows = list(data.variants)
    rows[0] = dataclasses.replace(rows[0], name="Blue Mug\x0b350 ml")
    rows[1] = dataclasses.replace(rows[1], name="=1+1")
    made = openpyxl.load_workbook(io.BytesIO(workbook.build_workbook(dataclasses.replace(data, variants=rows))))
    plan, column = made["Plan"], workbook.COL["name"]
    assert plan["%s%d" % (column, workbook.PLAN_FIRST_ROW)].value == "Blue Mug350 ml"
    second = plan["%s%d" % (column, workbook.PLAN_FIRST_ROW + 1)]
    assert (second.value, second.data_type) == ("=1+1", "s")


def test_a_delivery_receipt_in_message_payload_is_read():
    text = b"id:abc sub:001 dlvrd:000 submit date:2701020000 done date:2701020001 stat:UNDELIV err:001 text:x"
    tlv = smpp.TLV_MESSAGE_PAYLOAD.to_bytes(2, "big") + len(text).to_bytes(2, "big") + text
    body = smpp.submit_body("+15550001111", "+15550002222", b"", data_coding=0, esm_class=smpp.ESM_CLASS_DELIVERY_RECEIPT, tlvs=tlv)
    client = smpp.SmppClient("127.0.0.1", 1, "s", "p")
    client.ack_on_receive = False
    client._handle_unsolicited(smpp.Pdu(smpp.DELIVER_SM, 0, 7, body))
    assert [(type(e).__name__, e.stat) for e in client.events] == [("Receipt", "UNDELIV")]


def sql(query, *args):
    with psycopg.connect(DSN, autocommit=True) as conn:
        cur = conn.execute(query, args)
        return cur.fetchall() if cur.description else []


@pytest.fixture(scope="module")
def tenant():
    made = str(uuid.uuid4())
    try:
        conn = psycopg.connect(DSN, autocommit=True, connect_timeout=3)
    except psycopg.OperationalError:
        pytest.skip("no PostgreSQL")
    with conn:
        conn.execute("drop schema if exists public cascade; create schema public")
        for path in sorted((ROOT / "migrations").glob("*.sql")):
            conn.execute(path.read_text(encoding="utf-8"))
        conn.execute("select set_config('app.tenant_id', %s, false)", (made,))
        conn.execute("insert into tenant (id, slug, name) values (%s, 'r61', 'r61')", (made,))
    return made


def test_an_unexpected_sync_error_is_logged_without_the_words_that_held_the_key(tenant):
    connection = str(sql("insert into platform_connection (tenant_id, platform, external_account, credentials_enc, scopes) "
                         "values (%s, 'shopify', 'r61.myshopify.com', 'x', '{}') returning id", tenant)[0][0])

    class Broken:
        async def fetch(self, **window):
            "shpat_secret\u200b".encode("ascii")
            yield

    async def go():
        db = Database(DSN, role="sync_worker", max_size=2)
        await db.connect()
        try:
            await SyncRunner(db).run_once(tenant_id=tenant, connection_id=connection, connector=Broken())
        finally:
            await db.close()

    with pytest.raises(UnicodeEncodeError):
        asyncio.run(go())
    code, detail = sql("select error_code, error_detail from sync_run where connection_id = %s", connection)[0]
    assert code == "unexpected" and "UnicodeEncodeError" in detail and "shpat_secret" not in detail


class Listener:
    def __init__(self, port: int = 0) -> None:
        self.posts: list[dict] = []
        me = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                me.posts.append(json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}"))
                self.send_response(200)
                self.send_header("Content-Length", "0")
                self.end_headers()

        self.server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.url = "http://127.0.0.1:%d/resume" % self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def with_dbs(work):
    async def go():
        db, worker = Database(DSN, max_size=2), Database(DSN, role="sync_worker", max_size=1)
        await db.connect()
        await worker.connect()
        try:
            await work(db, worker)
        finally:
            await worker.close()
            await db.close()

    asyncio.run(go())


def run_row(run_id):
    return sql("select state, callback_owed from application_run where id = %s", run_id)[0]


def test_a_caller_that_was_restarting_is_told_again_until_it_answers(tenant):
    gone = Listener()
    url, port = gone.url, gone.server.server_address[1]
    gone.close()
    run_id = str(sql("insert into application_run (tenant_id, apply_url, state, resume_url) values (%s, 'http://127.0.0.1:1/a', 'filling', %s) returning id", tenant, url)[0][0])
    # the run ends while nothing listens: the address stays owed
    sql("update application_run set state = 'submitted', updated_at = now() - interval '1 minute' where id = %s", run_id)
    assert run_row(run_id) == ("submitted", url)
    with_dbs(lambda db, worker: hitl.sweep(worker, db))
    assert run_row(run_id) == ("submitted", url)
    back = Listener(port)
    try:
        with_dbs(lambda db, worker: hitl.sweep(worker, db))
        assert back.posts == [{"run_id": run_id, "state": "submitted"}] and run_row(run_id) == ("submitted", None)
        with_dbs(lambda db, worker: hitl.sweep(worker, db))
        assert len(back.posts) == 1
    finally:
        back.close()


def test_a_run_a_killed_server_left_filling_is_ended_by_the_sweep_and_its_caller_woken(tenant):
    waiting = Listener()
    try:
        old, fresh = [str(sql("insert into application_run (tenant_id, apply_url, state, resume_url, updated_at) "
                              "values (%s, 'http://127.0.0.1:1/b', 'filling', %s, now() - %s::interval) returning id", tenant, waiting.url, age)[0][0])
                      for age in ("2 hours", "1 minute")]
        with_dbs(lambda db, worker: hitl.sweep(worker, db))
        assert run_row(old) == ("failed", None) and run_row(fresh) == ("filling", None)
        assert waiting.posts == [{"run_id": old, "state": "failed"}]
    finally:
        waiting.close()


def stale_run(tenant) -> str:
    return str(sql("insert into application_run (tenant_id, apply_url, state, updated_at) values (%s, 'http://127.0.0.1:1/c', 'filling', now() - interval '2 hours') returning id",
                   tenant)[0][0])


def test_the_resume_worker_looks_for_stale_runs(tenant, monkeypatch):
    pytest.importorskip("aio_pika")
    from types import SimpleNamespace

    from app.jobs import worker

    class Quiet:
        async def consume_one(self, *a, **kw):
            return False

        async def close(self):
            pass

    async def built(db):
        return SimpleNamespace(broker=Quiet(), submit=True)

    monkeypatch.setenv("DATABASE_URL", DSN)
    monkeypatch.setattr(worker, "build_jobs_runtime", built)
    run_id = stale_run(tenant)
    assert asyncio.run(worker.main(True)) == 0
    assert run_row(run_id)[0] == "failed"


def test_the_clock_of_the_api_looks_for_stale_runs(tenant, monkeypatch):
    from types import SimpleNamespace

    from app.api import main

    async def nothing(*a, **kw):
        return []

    async def built(db):
        return SimpleNamespace(submit=True)

    async def closed(rt):
        return None

    monkeypatch.setenv("DATABASE_URL", DSN)
    monkeypatch.delenv("SYNC_CLOCK", raising=False)
    monkeypatch.setattr(main, "build_jobs_runtime", built)
    monkeypatch.setattr(main, "close_jobs_runtime", closed)
    monkeypatch.setattr(main, "run_all", nothing)
    run_id = stale_run(tenant)

    async def go():
        async with main.app.router.lifespan_context(main.app):
            await main.app.state.run_due()

    asyncio.run(go())
    assert run_row(run_id)[0] == "failed"

