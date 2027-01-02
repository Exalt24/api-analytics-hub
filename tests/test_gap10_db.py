"""The last findings of the tenth gap round: when each key was used, a client's lost admin key, what happened to a signing request, and a test of the monthly email."""
from __future__ import annotations

import asyncio
import os
import pathlib
import uuid
from contextlib import AsyncExitStack

import httpx
import psycopg
import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
DSN = os.environ.get("ANALYTICS_TEST_DSN", "postgresql://analytics:analytics@127.0.0.1:5433/analytics")
AGENCY = "agency-key-of-this-test-server"


def _reachable() -> bool:
    try:
        with psycopg.connect(DSN, connect_timeout=3):
            return True
    except Exception:
        return False


pytestmark = pytest.mark.skipif(not _reachable(), reason="Postgres not reachable, run docker compose up -d")

from app.api import reports  # noqa: E402
from app.api.auth import generate_key, hash_key  # noqa: E402


@pytest.fixture(scope="module")
def world():
    tenant = str(uuid.uuid4())
    admin = generate_key()
    with psycopg.connect(DSN, autocommit=True) as conn, conn.cursor() as cur:
        cur.execute("drop schema if exists public cascade; create schema public")
        for script in sorted((ROOT / "migrations").glob("*.sql")):
            cur.execute(script.read_text(encoding="utf-8"))
        cur.execute("select set_config('app.tenant_id', %s, false)", (tenant,))
        cur.execute("insert into tenant (id, slug, name) values (%s, 'gapten', 'Gap Ten Co')", (tenant,))
        cur.execute("insert into api_key (tenant_id, key_hash, label, role) values (%s, %s, 'owner', 'admin')", (tenant, hash_key(admin)))
    return {"admin": admin}


@pytest.fixture(scope="module")
def call(world):
    saved = dict(os.environ)
    os.environ["DATABASE_URL"] = DSN
    os.environ["AGENCY_KEY"] = AGENCY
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


def keys(call):
    return {k["label"]: k for k in call("get", "/api/access").json()["keys"]}


def requests_of(call):
    body = call("get", "/api/esign/requests").json()
    return body["requests"] if isinstance(body, dict) else body


def test_a_key_says_when_it_was_last_used(call):
    made = call("post", "/api/access/keys", json={"label": "wall screen", "role": "viewer"})
    assert keys(call)["wall screen"]["last_used_at"] is None
    assert call("get", "/api/me", made.json()["key"]).status_code == 200
    assert keys(call)["wall screen"]["last_used_at"] is not None


def test_a_client_whose_admin_key_was_lost_gets_a_new_one_with_the_agency_key_only(call):
    first = call("post", "/api/access/clients", json={"name": "Stranded Ltd", "slug": "stranded", "agency_key": AGENCY})
    assert first.status_code == 201, first.text
    wrong = call("post", "/api/access/clients/key", json={"slug": "stranded", "agency_key": "not-the-agency-key"})
    assert wrong.status_code == 403
    assert call("post", "/api/access/clients/key", json={"slug": "nobody", "agency_key": AGENCY}).status_code == 404
    # an account that was not added here is not one the agency key opens
    assert call("post", "/api/access/clients/key", json={"slug": "gapten", "agency_key": AGENCY}).status_code == 404
    again = call("post", "/api/access/clients/key", json={"slug": " Stranded ", "agency_key": AGENCY})
    assert again.status_code == 201, again.text
    me = call("get", "/api/me", again.json()["key"])
    assert me.status_code == 200 and again.json()["name"] == "Stranded Ltd"
    listed = call("get", "/api/access", again.json()["key"]).json()["keys"]
    assert sorted(k["label"] for k in listed) == ["admin, made again", "first admin"]


def test_the_signing_list_says_whether_it_was_opened(call):
    made = call("post", "/api/esign/requests", json={"document_name": "terms.txt", "document_b64": "aGVsbG8=", "signer_name": "Ana Cruz",
                                                     "signer_email": "ana@example.com", "expires_in_days": 7})
    assert made.status_code in (200, 201), made.text
    row = requests_of(call)[0]
    assert row["opened_at"] is None and row["signed_with"] is None
    client = call("post", "/api/access/keys", json={"label": "client Ana", "role": "viewer"}).json()["key"]
    assert call("get", "/api/esign/requests/%s" % row["id"], client).status_code == 200
    assert requests_of(call)[0]["opened_at"] is not None


def test_a_test_email_goes_to_the_saved_address_and_not_twice_in_a_minute(call, monkeypatch):
    reports._TESTED.clear()
    assert call("post", "/api/reports/schedule/test").status_code == 409  # no address yet
    saved = call("post", "/api/reports/schedule", json={"email": "owner@example.com", "day_of_month": 3, "enabled": True})
    # the answer to a save is lost and it is pressed again: what is stored is what was sent, so nothing is refused
    assert call("post", "/api/reports/schedule", json={"email": "owner@example.com", "day_of_month": 3, "enabled": True, "seen": None}).status_code == 200
    assert call("post", "/api/reports/schedule", json={"email": "other@example.com", "day_of_month": 3, "enabled": True, "seen": None}).status_code == 409
    assert saved.status_code == 200, saved.text
    monkeypatch.delenv("SMTP_HOST", raising=False)
    unset = call("post", "/api/reports/schedule/test")
    assert unset.status_code == 409 and unset.json()["detail"] == "This server cannot send mail yet."
    sent = []
    monkeypatch.setattr(reports, "smtp_sender", lambda: sent.append)
    answer = call("post", "/api/reports/schedule/test")
    assert answer.status_code == 200 and answer.json() == {"sent_to": "owner@example.com"}
    assert [m["To"] for m in sent] == ["owner@example.com"]
    assert call("post", "/api/reports/schedule/test").status_code == 429
    assert len(sent) == 1


def test_a_test_email_promises_a_report_only_to_an_account_with_a_selling_platform(call, monkeypatch):
    sent = []
    monkeypatch.setattr(reports, "smtp_sender", lambda: sent.append)
    assert call("post", "/api/reports/schedule", json={"email": "owner@example.com", "day_of_month": 3, "enabled": True}).status_code == 200
    for stores, said in (([{"connection_id": "c", "name": "Shop"}], "is sent once a month"), ([], "none is connected to this account")):
        async def held(_conn, _month, stores=stores):
            return stores

        monkeypatch.setattr(reports, "_stores", held)
        reports._TESTED.clear()
        assert call("post", "/api/reports/schedule/test").status_code == 200
        assert said in sent[-1].get_content()


def test_a_test_that_did_not_leave_is_not_called_sent_on_the_next_press(call, monkeypatch):
    reports._TESTED.clear()

    def down(_message):
        raise OSError("connection refused")

    monkeypatch.setattr(reports, "smtp_sender", lambda: down)
    assert call("post", "/api/reports/schedule/test").status_code == 424
    assert call("post", "/api/reports/schedule/test").status_code == 424
