"""The stored side of a renewing connection: what the connect request keeps, and that a replaced refresh token is never lost."""
from __future__ import annotations

import asyncio
import dataclasses
import json
import os
import sys
import threading
import uuid
from contextlib import AsyncExitStack
from pathlib import Path
from urllib.parse import parse_qs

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
from app.connectors.oauth_fake import FakeTokens  # noqa: E402
from app.connectors.registry import registry  # noqa: E402
from app.connectors.xero_fake import FakeXero  # noqa: E402
from app.crypto import CredentialCipher, generate_key as generate_crypto_key  # noqa: E402

CREDENTIAL_KEYS = "1:%s" % generate_crypto_key()


@pytest.fixture(scope="module")
def world():
    tenant, key = str(uuid.uuid4()), generate_key()
    with psycopg.connect(DSN, autocommit=True) as conn, conn.cursor() as cur:
        cur.execute("drop schema if exists public cascade; create schema public")
        for path in sorted((ROOT / "migrations").glob("*.sql")):
            cur.execute(path.read_text(encoding="utf-8"))
        cur.execute("select set_config('app.tenant_id', %s, false)", (tenant,))
        cur.execute("insert into tenant (id, slug, name) values (%s, 'renew', 'renew')", (tenant,))
        cur.execute("insert into api_key (tenant_id, key_hash, label, role) values (%s, %s, 'admin', 'admin')", (tenant, hash_key(key)))
    return {"tenant": tenant, "key": key}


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


@pytest.fixture()
def vendor(monkeypatch, world):
    """A Xero that replaces the refresh token on every renewal and takes the old one no more."""
    monkeypatch.setenv("CREDENTIAL_KEYS", CREDENTIAL_KEYS)
    with FakeXero(token="not issued yet") as api, FakeTokens("xero") as tokens:
        monkeypatch.setenv("XERO_TOKEN_URL", tokens.token_url)
        monkeypatch.setenv("XERO_CONNECTIONS_URL", tokens.connections_url)
        tokens.issued_to = lambda access: setattr(api, "token", access)
        tokens.organisations = [(api.tenant, "Demo Company (NZ)")]
        spec = registry.get("xero")
        monkeypatch.setitem(registry._specs, "xero", dataclasses.replace(spec, factory=lambda **v: spec.factory(base_url=api.url, **v)))
        yield api, tokens
    with psycopg.connect(DSN, autocommit=True) as conn, conn.cursor() as cur:
        cur.execute("select set_config('app.tenant_id', %s, false)", (world["tenant"],))
        cur.execute("delete from platform_connection")


def call(client, world, method, url, **kw):
    loop, c, _ = client
    return loop.run_until_complete(getattr(c, method)(url, headers={"Authorization": "Bearer %s" % world["key"]}, **kw))


def kept(world, connection_id):
    with psycopg.connect(DSN, autocommit=True) as conn, conn.cursor() as cur:
        cur.execute("select set_config('app.tenant_id', %s, false)", (world["tenant"],))
        cur.execute("select credentials_enc, platform from platform_connection where id = %s", (connection_id,))
        blob, platform = cur.fetchone()
    return json.loads(CredentialCipher().decrypt(bytes(blob), CredentialCipher.aad(world["tenant"], connection_id, platform)).reveal())


def connect(client, world, **credentials):
    return call(client, world, "post", "/api/platforms/xero/connections", json={"credentials": {"client_id": "the-client", "client_secret": "the-secret", **credentials}})


def test_a_code_is_traded_and_the_one_organisation_is_found(client, world, vendor):
    api, tokens = vendor
    code = tokens.approve("http://localhost/callback")
    r = connect(client, world, code="http://localhost/callback?code=%s&scope=x" % code)
    assert r.status_code == 201, r.text
    assert r.json()["account"] == api.tenant and r.json().get("notice") is None
    values = kept(world, r.json()["id"])
    assert set(values) == {"tenant_id", "client_id", "client_secret", "refresh_token"}
    assert values["refresh_token"] == tokens.live_refresh_token


def test_a_code_that_no_longer_works_is_said_and_nothing_is_kept(client, world, vendor):
    r = connect(client, world, code="used-up")
    assert r.status_code == 422 and "code" in r.json()["detail"]
    assert call(client, world, "get", "/api/access").json()["connections"] == []


def test_two_organisations_are_listed_so_one_can_be_chosen(client, world, vendor):
    api, tokens = vendor
    tokens.organisations.append(("11111111-2222-3333-4444-555555555555", "Second Ltd"))
    r = connect(client, world, code=tokens.approve("http://localhost/callback"))
    assert r.status_code == 422
    assert "Second Ltd" in r.json()["detail"] and api.tenant in r.json()["detail"]


def test_a_bare_access_token_is_taken_and_the_answer_says_it_will_run_out(client, world, vendor):
    api, _ = vendor
    api.token = "pasted"
    r = connect(client, world, tenant_id=api.tenant, access_token="pasted")
    assert r.status_code == 201, r.text
    assert "30 minutes" in r.json()["notice"]
    listed = call(client, world, "get", "/api/access").json()["connections"]
    assert "30 minutes" in listed[0]["notice"]


def stored_xero(client, world, tokens, api):
    r = connect(client, world, tenant_id=api.tenant, refresh_token=tokens.live_refresh_token)
    assert r.status_code == 201, r.text
    return r.json()["id"]


def test_the_scheduled_read_keeps_each_new_refresh_token(client, world, vendor):
    api, tokens = vendor
    cid = stored_xero(client, world, tokens, api)
    loop, _, app = client
    first = kept(world, cid)["refresh_token"]
    for _ in range(2):
        with psycopg.connect(DSN, autocommit=True) as conn:
            conn.execute("update sync_schedule set next_run_at = now()")
        outcomes = loop.run_until_complete(app.state.run_due())
        assert [o.status for o in outcomes] == ["succeeded"], outcomes
        assert kept(world, cid)["refresh_token"] == tokens.live_refresh_token
    assert kept(world, cid)["refresh_token"] != first


def test_a_read_that_fails_after_the_renewal_has_already_stored_the_new_token(client, world, vendor):
    api, tokens = vendor
    cid = stored_xero(client, world, tokens, api)
    loop, _, app = client
    tokens.issued_to = lambda access: setattr(api, "token", "the server takes none")
    outcomes = loop.run_until_complete(app.state.run_due())
    assert [o.status for o in outcomes] == ["failed"]
    assert kept(world, cid)["refresh_token"] == tokens.live_refresh_token


def test_two_reads_built_from_the_same_stored_token_never_spend_it_twice(client, world, vendor):
    api, tokens = vendor
    cid = stored_xero(client, world, tokens, api)
    loop, _, app = client

    async def both():
        made = [await stored.stored_connector(app.state.worker_db, world["tenant"], cid) for _ in range(2)]
        try:
            await made[0].verify()
            await made[1].verify()
            more = [await stored.stored_connector(app.state.worker_db, world["tenant"], cid) for _ in range(3)]
            made.extend(more)
            answer = api.answer

            def any_issued(seen):
                given = seen.headers.get("authorization", "").removeprefix("Bearer ")
                if given in tokens.access_issued:
                    api.token = given
                return answer(seen)

            api.answer = any_issued
            await asyncio.gather(*(c.verify() for c in more))
        finally:
            for c in made:
                await stored.keep_rotated(app.state.worker_db, world["tenant"], cid, c)
                await c.aclose()

    loop.run_until_complete(both())
    assert tokens.refused == 0
    assert kept(world, cid)["refresh_token"] == tokens.live_refresh_token


def test_a_credential_saved_while_a_read_is_going_is_the_one_renewed_and_kept(client, world, vendor):
    api, tokens = vendor
    cid = stored_xero(client, world, tokens, api)
    loop, _, app = client

    async def run():
        old = await stored.stored_connector(app.state.worker_db, world["tenant"], cid)
        try:
            newer = tokens.another_refresh_token()
            r = await client[1].post("/api/platforms/connections/%s/credentials" % cid, headers={"Authorization": "Bearer " + world["key"]},
                                     json={"credentials": {"tenant_id": api.tenant, "client_id": "the-client", "client_secret": "the-secret", "refresh_token": newer}})
            assert r.status_code == 200, r.text
            await old.verify()
        finally:
            await stored.keep_rotated(app.state.worker_db, world["tenant"], cid, old)
            await old.aclose()

    loop.run_until_complete(run())
    assert tokens.refused == 0
    assert kept(world, cid)["refresh_token"] == tokens.live_refresh_token

def test_a_bare_access_token_saved_while_a_read_is_going_stays_as_it_was_saved(client, world, vendor):
    api, tokens = vendor
    cid = stored_xero(client, world, tokens, api)
    loop, _, app = client

    async def run():
        old = await stored.stored_connector(app.state.worker_db, world["tenant"], cid)
        try:
            api.token = "pasted"
            r = await client[1].post("/api/platforms/connections/%s/credentials" % cid, headers={"Authorization": "Bearer " + world["key"]},
                                     json={"credentials": {"tenant_id": api.tenant, "access_token": "pasted"}})
            assert r.status_code == 200 and "30 minutes" in r.json()["notice"], r.text
            tokens.issued_to = lambda access: setattr(api, "token", access)
            await old.verify()
        finally:
            await stored.keep_rotated(app.state.worker_db, world["tenant"], cid, old)
            await old.aclose()

    loop.run_until_complete(run())
    assert set(kept(world, cid)) == {"tenant_id", "access_token"}


def another_connection(world, tokens):
    cid = str(uuid.uuid4())
    sealed = stored.seal(CredentialCipher(), world["tenant"], cid, "xero", {"tenant_id": "11111111-2222-3333-4444-555555555555", "client_id": "the-client",
                                                                            "client_secret": "the-secret", "refresh_token": tokens.another_refresh_token()})
    with psycopg.connect(DSN, autocommit=True) as conn, conn.cursor() as cur:
        cur.execute("select set_config('app.tenant_id', %s, false)", (world["tenant"],))
        cur.execute("insert into platform_connection (id, tenant_id, platform, external_account, credentials_enc) values (%s, %s, 'xero', 'second organisation', %s)",
                    (cid, world["tenant"], sealed))
    return cid


def hang(monkeypatch, tokens, spent):
    """The token address takes a request that spends one of `spent` and does not answer it until the returned event is set."""
    release, waiting = threading.Event(), []
    real = tokens._handle

    def handle(seen):
        if parse_qs(seen.body.decode()).get("refresh_token", [""])[0] in spent:
            waiting.append(seen)
            release.wait(30)
        return real(seen)

    monkeypatch.setattr(tokens, "_handle", handle)
    return release, waiting


def test_renewals_that_hang_hold_no_database_connection_and_a_new_credential_is_saved_meanwhile(client, world, vendor, monkeypatch):
    api, tokens = vendor
    first = stored_xero(client, world, tokens, api)
    second = another_connection(world, tokens)
    loop, c, app = client
    release, waiting = hang(monkeypatch, tokens, {kept(world, first)["refresh_token"], kept(world, second)["refresh_token"]})
    pool = app.state.worker_db.pool

    async def run():
        made = [await stored.stored_connector(app.state.worker_db, world["tenant"], cid) for cid in (first, second)]
        renewing = [asyncio.ensure_future(m.grant.access()) for m in made]
        try:
            for _ in range(200):
                if len(waiting) == 2:
                    break
                await asyncio.sleep(0.05)
            assert len(waiting) == 2
            assert pool.get_size() - pool.get_idle_size() == 0, "a connection is held while the vendor does not answer"
            newer = tokens.another_refresh_token()
            r = await asyncio.wait_for(c.post("/api/platforms/connections/%s/credentials" % first, headers={"Authorization": "Bearer " + world["key"]},
                                              json={"credentials": {"tenant_id": api.tenant, "client_id": "the-client", "client_secret": "the-secret", "refresh_token": newer}}), 10)
            assert r.status_code == 200, r.text
            return kept(world, first)["refresh_token"]
        finally:
            release.set()
            await asyncio.gather(*renewing, return_exceptions=True)
            for cid, m in zip((first, second), made):
                await stored.keep_rotated(app.state.worker_db, world["tenant"], cid, m)
                await m.aclose()

    saved = loop.run_until_complete(run())
    # what a person saved while the old renewal was waiting is newer than anything that renewal brought back
    assert kept(world, first)["refresh_token"] == saved


def test_a_turn_left_by_a_run_that_stopped_is_taken_over_once_it_lapses(client, world, vendor):
    api, tokens = vendor
    cid = stored_xero(client, world, tokens, api)
    loop, _, app = client
    with psycopg.connect(DSN, autocommit=True) as conn, conn.cursor() as cur:
        cur.execute("select set_config('app.tenant_id', %s, false)", (world["tenant"],))
        cur.execute("update platform_connection set renewing_until = now() + interval '1 second' where id = %s", (cid,))

    async def run():
        made = await stored.stored_connector(app.state.worker_db, world["tenant"], cid)
        try:
            await asyncio.wait_for(made.grant.access(), 15)
        finally:
            await made.aclose()

    loop.run_until_complete(run())
    assert tokens.refused == 0 and kept(world, cid)["refresh_token"] == tokens.live_refresh_token
