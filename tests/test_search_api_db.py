"""The search queries panel's route: the most clicked, the ones like a text, one tenant only."""
from __future__ import annotations

import asyncio
import os
import sys
import uuid
from contextlib import AsyncExitStack
from datetime import datetime, timedelta, timezone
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

ROWS = {"mine": [("Roof repair near me", 9, 100, 3000), ("roof repair cost", 4, 80, 5000), ("wedding cake", 1, 10, 8000)],
        "theirs": [("their secret roof", 99, 990, 1000)]}


@pytest.fixture(scope="module")
def client():
    keys = {}
    with psycopg.connect(DSN, autocommit=True) as conn, conn.cursor() as cur:
        cur.execute("drop schema if exists public cascade; create schema public")
        for name in ("001_init.sql", "002_control_plane.sql", "003_api_keys.sql", "004_observability.sql", "006_ga4_metrics.sql",
                     "008_search_metrics.sql", "010_query_embeddings.sql", "051_search_lookup.sql"):
            cur.execute((ROOT / "migrations" / name).read_text(encoding="utf-8"))
        for slug, rows in ROWS.items():
            tenant = str(uuid.uuid4())
            cur.execute("select set_config('app.tenant_id', %s, false)", (tenant,))
            cur.execute("insert into tenant (id, slug, name) values (%s, %s, %s)", (tenant, slug, slug))
            keys[slug] = generate_key()
            cur.execute("insert into api_key (tenant_id, key_hash, label, role) values (%s, %s, %s, 'viewer')", (tenant, hash_key(keys[slug]), slug))
            cur.execute("insert into platform_connection (tenant_id, platform, external_account, display_name, credentials_enc) "
                        "values (%s, 'gsc', 'sc-domain:' || %s, 'search', 'x') returning id", (tenant, slug))
            connection = cur.fetchone()[0]
            for query, clicks, shown, position in rows:
                cur.execute("insert into search_top_row (tenant_id, connection_id, observed_on, dimension, key, clicks, impressions, position_milli) "
                            "values (%s, %s, %s, 'query', %s, %s, %s, %s)",
                            (tenant, connection, datetime.now(timezone.utc).date() - timedelta(days=2), query, clicks, shown, position))
    saved = dict(os.environ)
    os.environ["DATABASE_URL"] = DSN
    os.environ.setdefault("DASHBOARD_ORIGIN", "http://localhost:3000")
    from app.api.main import app as fastapi_app

    loop = asyncio.new_event_loop()
    c = httpx.AsyncClient(transport=httpx.ASGITransport(app=fastapi_app), base_url="http://test")
    stack = AsyncExitStack()
    loop.run_until_complete(stack.enter_async_context(fastapi_app.router.lifespan_context(fastapi_app)))

    def get(slug, url):
        return loop.run_until_complete(c.get(url, headers={"Authorization": "Bearer " + keys[slug]}))

    yield get
    loop.run_until_complete(stack.aclose())
    loop.run_until_complete(c.aclose())
    loop.close()
    os.environ.clear()
    os.environ.update(saved)


def test_the_most_clicked_queries_of_this_tenant_only(client):
    body = client("mine", "/api/search").json()
    assert [r["query"] for r in body["top"]] == ["roof repair near me", "roof repair cost", "wedding cake"]
    assert body["top"][0] == {"query": "roof repair near me", "clicks": 9, "impressions": 100, "position": 3.0}
    assert body["like"] is None


def test_queries_like_a_text_come_nearest_first_and_stay_inside_the_tenant(client):
    near = client("mine", "/api/search?like=roof%20repairs").json()["like"]
    assert [r["query"] for r in near][:2] == ["roof repair cost", "roof repair near me"] or [r["query"] for r in near][:2] == ["roof repair near me", "roof repair cost"]
    assert "wedding cake" not in [r["query"] for r in near], "a query that is nothing like the words is not listed"
    assert all("secret" not in r["query"] for r in near)
    assert near[0]["clicks"] > 0


def test_words_nothing_is_like_list_nothing_and_words_a_query_holds_list_it(client):
    assert client("mine", "/api/search?like=zzzzqq").json()["like"] == []
    assert [r["query"] for r in client("mine", "/api/search?like=cake").json()["like"]] == ["wedding cake"]
    assert [r["query"] for r in client("mine", "/api/search?like=WED").json()["like"]][:1] == ["wedding cake"]
