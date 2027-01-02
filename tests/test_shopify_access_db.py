"""The Access page's Shopify store: any of the three ways in is tried, kept encrypted, named for what it is, and renewed by a later read."""
from __future__ import annotations

import asyncio
import json
import os
import sys
import uuid
from contextlib import AsyncExitStack
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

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
from app.connectors import shopify_access, stored  # noqa: E402
from app.connectors.fake_http import Fault  # noqa: E402
from app.connectors.oauth_fake import FakeTokens  # noqa: E402
from app.connectors.shopify import ShopifyConnector  # noqa: E402
from app.crypto import CredentialCipher, generate_key as generate_crypto_key  # noqa: E402
from test_shopify_token_renewal import CLIENT, OFFLINE, SECRET, Admin  # noqa: E402

CREDENTIAL_KEYS = "1:%s" % generate_crypto_key()
UNTRIED = " It was saved without being tried, so the next sync is its first use."


@pytest.fixture(scope="module")
def world():
    tenant, key = str(uuid.uuid4()), generate_key()
    with psycopg.connect(DSN, autocommit=True) as conn, conn.cursor() as cur:
        cur.execute("drop schema if exists public cascade; create schema public")
        for path in sorted((ROOT / "migrations").glob("*.sql")):
            cur.execute(path.read_text(encoding="utf-8"))
        cur.execute("select set_config('app.tenant_id', %s, false)", (tenant,))
        cur.execute("insert into tenant (id, slug, name) values (%s, 'shop', 'shop')", (tenant,))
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
def shopify(monkeypatch, world):
    monkeypatch.setenv("CREDENTIAL_KEYS", CREDENTIAL_KEYS)
    with FakeTokens("shopify", client_secret=SECRET) as tokens:
        monkeypatch.setenv("SHOPIFY_TOKEN_URL", tokens.token_url)
        admin = Admin(tokens, "shpat_forever")

        async def no_wait(seconds):
            return None

        monkeypatch.setattr(shopify_access, "ShopifyConnector", lambda **v: ShopifyConnector(client=admin.client(), sleep=no_wait, **v))
        yield admin, tokens
    with psycopg.connect(DSN, autocommit=True) as conn, conn.cursor() as cur:
        cur.execute("select set_config('app.tenant_id', %s, false)", (world["tenant"],))
        cur.execute("delete from platform_connection")


def call(client, world, method, url, **kw):
    loop, c, _ = client
    return loop.run_until_complete(getattr(c, method)(url, headers={"Authorization": "Bearer %s" % world["key"]}, **kw))


def kept(world, connection_id):
    with psycopg.connect(DSN, autocommit=True) as conn, conn.cursor() as cur:
        cur.execute("select set_config('app.tenant_id', %s, false)", (world["tenant"],))
        cur.execute("select credentials_enc from platform_connection where id = %s", (connection_id,))
        blob = cur.fetchone()[0]
    return json.loads(CredentialCipher().decrypt(bytes(blob), CredentialCipher.aad(world["tenant"], connection_id, "shopify")).reveal())


def count() -> int:
    with psycopg.connect(DSN, autocommit=True) as conn:
        return conn.execute("select count(*) from platform_connection").fetchone()[0]


def connect(client, world, shop="acme-test.myshopify.com", **given):
    return call(client, world, "post", "/api/access/connections", json={"shop": shop, **given})


def stores(client, world):
    return call(client, world, "get", "/api/access").json()["stores"]


def read_by_the_clock(client, world, connection_id):
    loop, _, app = client

    async def go():
        connector = await stored.stored_connector(app.state.worker_db, world["tenant"], connection_id)
        try:
            await connector.verify()
        finally:
            await connector.aclose()

    loop.run_until_complete(go())


@pytest.mark.parametrize("given, kind, refresh", [(CLIENT, "client", None), (OFFLINE, "refresh", "rt-2")], ids=["client", "refresh"])
def test_what_renews_is_tried_kept_and_named(client, world, shopify, given, kind, refresh):
    admin, tokens = shopify
    made = connect(client, world, **given)
    assert made.status_code == 201, made.text
    said = made.json()
    assert (said["kind"], said["kept"]) == (kind, shopify_access.KEPT[kind] + (UNTRIED if kind == "token" else "")) and "SECRET" not in made.text
    assert admin.sent == ["access-1"]
    assert kept(world, said["id"]) == ({**CLIENT, "refresh_token": refresh} if refresh else CLIENT)
    assert stores(client, world) == [{"id": said["id"], "shop": "acme-test.myshopify.com", "name": None, "sign_in": shopify_access.SHORT[kind]}]


def test_a_token_on_its_own_is_kept_unasked_and_said_for_what_it_is(client, world, shopify):
    admin, tokens = shopify
    made = connect(client, world, access_token=" shpat_forever ")
    assert made.status_code == 201, made.text
    assert made.json()["kind"] == "token" and made.json()["kept"] == shopify_access.KEPT["token"] + UNTRIED
    assert kept(world, made.json()["id"]) == {"access_token": "shpat_forever"} and admin.sent == [] and tokens.grants == []
    assert stores(client, world)[0]["sign_in"] == "access token"
    read_by_the_clock(client, world, made.json()["id"])
    assert admin.sent == ["shpat_forever"]


def test_each_later_read_renews_and_stores_the_replaced_refresh_token(client, world, shopify):
    admin, tokens = shopify
    ident = connect(client, world, **OFFLINE).json()["id"]
    read_by_the_clock(client, world, ident)
    assert kept(world, ident)["refresh_token"] == "rt-3"
    read_by_the_clock(client, world, ident)
    assert kept(world, ident)["refresh_token"] == "rt-4" and tokens.refused == 0 and admin.sent == ["access-1", "access-2", "access-3"]


@pytest.mark.parametrize("given, status, words", [
    ({**CLIENT, "client_secret": "shpss_wrong-SECRET"}, 422, "client ID or client secret"),
    ({**CLIENT, "refresh_token": "rt-dead"}, 422, "refresh token"),
    ({}, 422, "client ID and client secret"),
    ({"client_id": "the-client"}, 422, "client secret"),
    ({"access_token": "shpss_0123456789"}, 422, "client secret, not an access token"),
])
def test_what_cannot_sign_in_is_said_and_nothing_is_kept(client, world, shopify, given, status, words):
    refused = connect(client, world, **given)
    assert refused.status_code == status and words in refused.json()["detail"], refused.text
    assert "SECRET" not in refused.text and "0123456789" not in refused.text and count() == 0


def test_a_shopify_that_cannot_be_reached_keeps_nothing(client, world, shopify):
    admin, tokens = shopify
    tokens.faults.extend([Fault(503, {}, {"Retry-After": "0"})] * 40)  # past every retry of the renewal and of the call behind it
    refused = connect(client, world, **CLIENT)
    assert refused.status_code == 424 and "nothing was saved" in refused.json()["detail"] and count() == 0


def test_a_store_already_connected_is_refused_before_its_refresh_token_is_spent(client, world, shopify):
    admin, tokens = shopify
    assert connect(client, world, access_token="shpat_forever").status_code == 201
    again = connect(client, world, **OFFLINE)
    assert again.status_code == 409 and tokens.grants == []


def test_a_token_is_replaced_by_what_renews_and_back(client, world, shopify):
    admin, tokens = shopify
    ident = connect(client, world, access_token="shpat_forever").json()["id"]
    url = "/api/access/connections/%s/token" % ident
    refused = call(client, world, "post", url, json={**CLIENT, "client_secret": "shpss_wrong-SECRET"})
    assert refused.status_code == 422 and kept(world, ident) == {"access_token": "shpat_forever"}
    changed = call(client, world, "post", url, json=OFFLINE)
    assert changed.status_code == 200, changed.text
    assert changed.json() == {"id": ident, "kind": "refresh", "kept": shopify_access.KEPT["refresh"]}
    assert kept(world, ident) == {**CLIENT, "refresh_token": "rt-2"}
    assert call(client, world, "post", url, json={"access_token": "shpat_forever"}).json()["kind"] == "token"
    assert kept(world, ident) == {"access_token": "shpat_forever"}


def test_replacing_the_token_of_a_store_of_another_account_is_not_tried(client, world, shopify):
    admin, tokens = shopify
    refused = call(client, world, "post", "/api/access/connections/%s/token" % uuid.uuid4(), json=OFFLINE)
    assert refused.status_code == 404 and tokens.grants == []
