# LIFESPAN: permanent (the event collector over HTTP against real Postgres as the request role)
"""POST /api/events and the report routes, attacked rather than asserted.

The write key is the part of this feature that sits in page source, so most of the file is about what that key may NOT do: read anything, send as another tenant, send twice without
being counted twice, or reach another tenant's rows. Each denial is paired with the same request succeeding for the key that should have it, because an API that refused everything would
pass every negative case.

Like the other database suites this DROPS and recreates the `public` schema of ANALYTICS_TEST_DSN (default the compose Postgres on 5433), so aim it at a scratch database. It skips when
Postgres is not reachable, and fails instead when EVENTS_REQUIRE_DB is set (CI sets it).
"""
from __future__ import annotations

import asyncio
import json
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


if os.environ.get("EVENTS_REQUIRE_DB") and not _reachable():
    raise RuntimeError("EVENTS_REQUIRE_DB is set and Postgres is not reachable at %s" % DSN)
pytestmark = pytest.mark.skipif(not _reachable(), reason="Postgres not reachable, run docker compose up -d --wait")

from app.api.auth import generate_key, hash_key  # noqa: E402

FIXTURE = ROOT / "sdk" / "contract" / "sample_batch.json"
MIGRATIONS = ("001_init.sql", "002_control_plane.sql", "003_api_keys.sql", "032_tracked_events.sql")


def stamp(minutes_ago: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)).isoformat().replace("+00:00", "Z")


def event(n: int, name: str = "page_view", minutes_ago: int = 10, anon: str = "browser-aaaa", **over) -> dict:
    out = {"event_id": "ev%014d" % n, "name": name, "anonymous_id": anon, "ts": stamp(minutes_ago), "page_path": "/p"}
    out.update(over)
    return out


@pytest.fixture(scope="module")
def world():
    keys = {label: generate_key() for label in ("a_collector", "a_viewer", "a_operator", "b_collector", "b_viewer", "revoked")}
    a, b = uuid.uuid4(), uuid.uuid4()
    with psycopg.connect(DSN, autocommit=True) as conn, conn.cursor() as cur:
        cur.execute("drop schema if exists public cascade")
        cur.execute("create schema public")
        for name in MIGRATIONS:
            cur.execute((ROOT / "migrations" / name).read_text(encoding="utf-8"))
        for tid, slug in ((a, "tenant-a"), (b, "tenant-b")):
            cur.execute("select set_config('app.tenant_id', %s, false)", (str(tid),))
            cur.execute("insert into tenant (id, slug, name) values (%s, %s, %s)", (tid, slug, slug.upper()))
        cur.execute("select set_config('app.tenant_id', '', false)")
        for label, tid, role, revoked in (("a_collector", a, "collector", False), ("a_viewer", a, "viewer", False), ("a_operator", a, "operator", False),
                                          ("b_collector", b, "collector", False), ("b_viewer", b, "viewer", False), ("revoked", a, "collector", True)):
            cur.execute("insert into api_key (tenant_id, key_hash, label, role, revoked_at) values (%s, %s, %s, %s, %s)",
                        (tid, hash_key(keys[label]), label, role, datetime.now(timezone.utc) if revoked else None))
    return {"keys": keys, "a": str(a), "b": str(b)}


@pytest.fixture(scope="module")
def client(world):
    os.environ["DATABASE_URL"] = DSN
    os.environ.setdefault("DASHBOARD_ORIGIN", "http://localhost:3000")
    os.environ["EVENTS_ALLOWED_ORIGINS"] = "https://shop.example.test"
    from app.api.main import app as fastapi_app

    loop = asyncio.new_event_loop()
    c = httpx.AsyncClient(transport=httpx.ASGITransport(app=fastapi_app), base_url="http://test")
    stack = AsyncExitStack()
    loop.run_until_complete(stack.enter_async_context(fastapi_app.router.lifespan_context(fastapi_app)))
    yield loop, c
    loop.run_until_complete(stack.aclose())
    loop.run_until_complete(c.aclose())
    loop.close()


def post(client, key, events, **kw):
    loop, c = client
    body = kw.pop("raw", None)
    if body is None:
        body = json.dumps({"write_key": key, "batch": events})
    return loop.run_until_complete(c.post("/api/events", content=body, headers={"content-type": "text/plain", **kw.pop("headers", {})}))


def get(client, path, key=None):
    loop, c = client
    return loop.run_until_complete(c.get(path, headers={"Authorization": "Bearer %s" % key} if key else {}))


def rows(where="true", args=()):
    with psycopg.connect(DSN, autocommit=True) as conn, conn.cursor() as cur:
        cur.execute("select tenant_id::text, event_id, name from tracked_event where %s order by event_id" % where, args)
        return cur.fetchall()


# ------------------------------------------------------------ the write key

def test_a_collector_key_stores_events_for_its_own_tenant(client, world):
    r = post(client, world["keys"]["a_collector"], [event(1), event(2, "signup")])
    assert r.status_code == 200, r.text
    assert r.json() == {"stored": 2, "duplicates": 0, "rejected": []}
    assert [(t, n) for t, _, n in rows("event_id in ('ev00000000000001', 'ev00000000000002')")] == [(world["a"], "page_view"), (world["a"], "signup")]


def test_the_same_batch_sent_again_is_counted_once(client, world):
    first = post(client, world["keys"]["a_collector"], [event(10), event(11)])
    again = post(client, world["keys"]["a_collector"], [event(10), event(11), event(12)])
    assert first.json()["stored"] == 2
    assert again.json() == {"stored": 1, "duplicates": 2, "rejected": []}
    assert len(rows("event_id like 'ev0000000000001_'")) == 3


def test_one_bad_event_is_listed_and_its_neighbours_are_stored(client, world):
    r = post(client, world["keys"]["a_collector"], [event(20), event(21, "Bad Name"), event(22, props={"email": "x@y.test"}), event(23)])
    assert r.status_code == 200
    body = r.json()
    assert body["stored"] == 2 and [x["index"] for x in body["rejected"]] == [1, 2]
    assert [n for _, n, _ in rows("event_id like 'ev0000000000002_'")] == ["ev00000000000020", "ev00000000000023"]


def test_a_batch_of_only_bad_events_is_a_422_that_names_each(client, world):
    r = post(client, world["keys"]["a_collector"], [event(30, "Bad Name"), event(31, ts="nope")])
    assert r.status_code == 422
    assert r.json()["stored"] == 0 and len(r.json()["rejected"]) == 2
    assert rows("event_id like 'ev0000000000003_'") == []


@pytest.mark.parametrize("raw,status", [("not json", 400), ('{"write_key": "x"}', 400), ('{"batch": [1]}', 400)])
def test_a_body_that_cannot_be_used_is_a_400(client, raw, status):
    assert post(client, None, None, raw=raw).status_code == status


def test_an_oversize_body_is_refused_before_it_is_parsed(client, world):
    big = json.dumps({"write_key": world["keys"]["a_collector"], "batch": [event(40, props={"note": "x" * 190})] * 1, "pad": "y" * 70000})
    assert post(client, None, None, raw=big).status_code == 400
    assert rows("event_id = 'ev00000000000040'") == []


def test_an_unknown_and_a_revoked_key_are_both_a_401_and_a_good_key_is_not(client, world):
    assert post(client, "aah_not_a_real_key", [event(50)]).status_code == 401
    assert post(client, world["keys"]["revoked"], [event(51)]).status_code == 401
    assert post(client, world["keys"]["a_collector"], [event(52)]).status_code == 200
    assert rows("event_id in ('ev00000000000050', 'ev00000000000051')") == []


def test_a_viewer_key_may_not_send_and_an_operator_key_may(client, world):
    assert post(client, world["keys"]["a_viewer"], [event(60)]).status_code == 403
    assert post(client, world["keys"]["a_operator"], [event(61)]).status_code == 200
    assert [e for _, e, _ in rows("event_id in ('ev00000000000060', 'ev00000000000061')")] == ["ev00000000000061"]


def test_the_write_key_reads_nothing(client, world):
    for path in ("/api/events/attribution", "/api/events/funnel?steps=page_view,signup", "/api/events/churn", "/api/events/revenue", "/api/kpis?days=7", "/api/runs"):
        assert get(client, path, world["keys"]["a_collector"]).status_code == 403, path
    assert get(client, "/api/events/funnel?steps=page_view,signup", world["keys"]["a_viewer"]).status_code == 200      # the control


def test_the_tenant_comes_from_the_key_never_from_the_body(client, world):
    r = post(client, world["keys"]["a_collector"], [event(70, tenant_id=world["b"], props={"tenant_id": "x"})])
    assert r.status_code == 200
    assert [t for t, _, _ in rows("event_id = 'ev00000000000070'")] == [world["a"]]


def test_two_tenants_may_use_the_same_event_id_and_neither_sees_the_other(client, world):
    assert post(client, world["keys"]["a_collector"], [event(80, "purchase", value_minor=1000, currency="USD")]).json()["stored"] == 1
    assert post(client, world["keys"]["b_collector"], [event(80, "purchase", value_minor=7777, currency="USD")]).json()["stored"] == 1
    assert sorted(t for t, _, _ in rows("event_id = 'ev00000000000080'")) == sorted([world["a"], world["b"]])
    a = get(client, "/api/events/revenue?days=7", world["keys"]["a_viewer"]).json()["channels"]
    b = get(client, "/api/events/revenue?days=7", world["keys"]["b_viewer"]).json()["channels"]
    assert [(c["channel"], c["revenue_minor"]) for c in a if c["revenue_minor"] in (1000, 7777)] == [("direct", 1000)]
    assert [(c["channel"], c["revenue_minor"]) for c in b if c["revenue_minor"] in (1000, 7777)] == [("direct", 7777)]


def test_cors_answers_only_an_origin_on_the_list_and_a_wildcard_only_when_configured(client, world, monkeypatch):
    ok = post(client, world["keys"]["a_collector"], [event(90)], headers={"origin": "https://shop.example.test"})
    assert ok.headers["access-control-allow-origin"] == "https://shop.example.test"
    other = post(client, world["keys"]["a_collector"], [event(91)], headers={"origin": "https://evil.example.test"})
    assert "access-control-allow-origin" not in other.headers and other.status_code == 200
    monkeypatch.setenv("EVENTS_ALLOWED_ORIGINS", "*")
    star = post(client, world["keys"]["a_collector"], [event(92)], headers={"origin": "https://anything.example.test"})
    assert star.headers["access-control-allow-origin"] == "*"


# ------------------------------------------------------------ the reports, end to end

def recent_fixture() -> list[dict]:
    """The batch the SDK's own test wrote, moved to the last hour: the SDK's contract file keeps its fixed 2026-12-01 times."""
    batch = json.loads(FIXTURE.read_text(encoding="utf-8"))["batch"]
    for i, e in enumerate(batch):
        e["event_id"] = "fx%014d" % i
        e["anonymous_id"] = "fixture-browser"
        e["ts"] = stamp(50 - 5 * i)
    return batch


def test_the_sdk_batch_goes_in_and_the_attribution_report_credits_the_click(client, world):
    r = post(client, world["keys"]["a_collector"], recent_fixture())
    assert r.status_code == 200 and r.json()["stored"] == 4, r.text
    report = get(client, "/api/events/attribution?model=last_touch&days=7", world["keys"]["a_viewer"]).json()
    assert {"channel": "paid_search", "currency": "USD", "credit_minor": 4999, "conversions": 1} in report["channels"]
    funnel = get(client, "/api/events/funnel?steps=page_view,add_to_cart,purchase&days=7", world["keys"]["a_viewer"]).json()["steps"]
    assert funnel[0]["people"] >= 2 and [s["people"] for s in funnel][1:] == [1, 1]       # the other browser of tenant A never added to a cart
    stored = rows("event_id ~ '^fx'")
    assert len(stored) == 4



def test_half_an_emoji_costs_its_own_event_only_and_a_shop_page_can_read_the_answer(client, world):
    shop = {"origin": "https://shop.example.test"}
    events = [event(901, "purchase", value_minor=12900, currency="USD"), event(902, props={"q": "a\ud800"}), event(903, props={"q": "a\x00"})]
    r = post(client, world["keys"]["a_collector"], events, headers=shop)
    assert r.status_code == 200 and r.headers["access-control-allow-origin"] == shop["origin"]
    assert r.json()["stored"] == 1 and [x["index"] for x in r.json()["rejected"]] == [1, 2]
    bad_key = post(client, "x\ud800", [event(904)], headers=shop)
    assert bad_key.status_code == 400 and bad_key.headers["access-control-allow-origin"] == shop["origin"]

def test_the_report_routes_check_their_inputs(client, world):
    viewer = world["keys"]["a_viewer"]
    assert get(client, "/api/events/attribution?model=position&days=7", viewer).status_code == 422
    assert get(client, "/api/events/attribution?days=5", viewer).status_code == 422
    assert get(client, "/api/events/funnel?steps=only_one&days=7", viewer).status_code == 422
    assert get(client, "/api/events/churn?days=30&inactive_days=3", viewer).status_code == 422
    assert get(client, "/api/events/attribution?days=7").status_code == 401
    assert get(client, "/api/events/attribution?model=linear&days=7", viewer).status_code == 200


# ------------------------------------------------------------ the database underneath

def as_request_role(tenant: str | None, sql: str, args=()):
    with psycopg.connect(DSN, autocommit=False) as conn, conn.cursor() as cur:
        cur.execute("set local role app_request")
        cur.execute("select set_config('app.tenant_id', %s, true)", (tenant or "",))
        cur.execute(sql, args)
        out = cur.fetchall() if cur.description else cur.rowcount
        conn.rollback()
        return out


def test_row_level_security_filters_by_tenant_and_shows_nothing_without_one(world):
    owner_a, owner_b = len(rows("tenant_id = %s", (world["a"],))), len(rows("tenant_id = %s", (world["b"],)))
    assert owner_a > 0 and owner_b > 0                      # the control: both tenants hold rows, so the zeros below mean the policy worked
    assert as_request_role(world["a"], "select count(*) from tracked_event") == [(owner_a,)]
    assert as_request_role(world["b"], "select count(*) from tracked_event") == [(owner_b,)]
    assert as_request_role(world["a"], "select count(*) from tracked_event where tenant_id = %s", (world["b"],)) == [(0,)]
    assert as_request_role(None, "select count(*) from tracked_event") == [(0,)]


def test_the_request_role_cannot_write_a_row_for_another_tenant(world):
    insert = ("insert into tracked_event (tenant_id, event_id, name, anonymous_id, occurred_at, channel) values (%s, 'zz00000000000001', 'page_view', 'browser-zzzz', now(), 'direct')")
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        as_request_role(world["a"], insert, (world["b"],))
    assert as_request_role(world["a"], insert, (world["a"],)) == 1       # the control: its own tenant is fine


@pytest.mark.parametrize("sql", ["update tracked_event set name = 'x'", "delete from tracked_event"])
def test_the_request_role_can_neither_change_nor_delete_an_event(world, sql):
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        as_request_role(world["a"], sql)


def test_the_table_enforces_its_own_shape_whatever_the_application_does(world):
    base = "insert into tracked_event (tenant_id, event_id, name, anonymous_id, occurred_at, channel%s) values (%%s, %%s, %%s, 'browser-bbbb', now(), %%s%s)"
    cases = [("a bad name", "ev_bad_name_000001", "Bad Name", "direct", "", ""), ("an unknown channel", "ev_bad_chan_000001", "page_view", "paid_magic", "", ""),
             ("a value without a currency", "ev_bad_value_00001", "purchase", "direct", ", value_minor", ", 100"), ("a click id without its kind", "ev_bad_click_00001", "page_view", "direct", ", click_id", ", 'abc'"),
             ("a negative value", "ev_bad_neg_0000001", "purchase", "direct", ", value_minor, currency", ", -5, 'USD'")]
    with psycopg.connect(DSN, autocommit=True) as conn, conn.cursor() as cur:
        for label, event_id, name, channel, cols, vals in cases:
            with pytest.raises(psycopg.errors.CheckViolation):
                cur.execute("select set_config('app.tenant_id', %s, false)", (world["a"],))
                cur.execute(base % (cols, vals), (world["a"], event_id, name, channel))
        cur.execute("select set_config('app.tenant_id', %s, false)", (world["a"],))
        cur.execute(base % (", value_minor, currency", ", 100, 'USD'"), (world["a"], "ev_ok_00000000001", "purchase", "direct"))   # the control: the same shape done right
        assert cur.rowcount == 1


def test_the_new_key_role_is_allowed_and_an_unknown_one_still_is_not(world):
    with psycopg.connect(DSN, autocommit=True) as conn, conn.cursor() as cur:
        with pytest.raises(psycopg.errors.CheckViolation):
            cur.execute("insert into api_key (tenant_id, key_hash, label, role) values (%s, %s, 'x', 'root')", (world["a"], hash_key(generate_key())))
        cur.execute("insert into api_key (tenant_id, key_hash, label, role) values (%s, %s, 'x', 'collector')", (world["a"], hash_key(generate_key())))
        assert cur.rowcount == 1


def test_the_events_table_is_in_the_row_level_security_invariant(world):
    with psycopg.connect(DSN, autocommit=True) as conn, conn.cursor() as cur:
        cur.execute("select relrowsecurity, relforcerowsecurity from pg_class where relname = 'tracked_event'")
        assert cur.fetchone() == (True, True)


def test_a_test_order_is_not_counted_as_a_sale(client, world):
    def sales():
        answer = get(client, "/api/events/attribution?days=30", world["keys"]["b_viewer"])
        return sum(c["conversions"] for c in answer.json()["channels"])

    before = sales()
    with psycopg.connect(DSN, autocommit=True) as conn, conn.cursor() as cur:
        cur.execute("select set_config('app.tenant_id', %s, false)", (world["b"],))
        for event_id, test in (("real-order-000001", "false"), ("test-order-000001", "true")):
            cur.execute("insert into tracked_event (tenant_id, event_id, name, anonymous_id, occurred_at, channel, value_minor, currency, props) "
                        "values (%s, %s, 'purchase', %s, now() - interval '1 hour', 'direct', 500, 'USD', %s::jsonb)",
                        (world["b"], event_id, event_id, '{"source": "shopify_webhook", "test": %s}' % test))
    assert sales() == before + 1


def test_past_the_row_cap_a_report_keeps_the_newest_events_and_says_it_left_older_ones_out(client, world, monkeypatch):
    from app.api import events as events_api

    assert "only_newest_events" not in get(client, "/api/events/revenue?days=7", world["keys"]["b_viewer"]).json()
    old = [event(9000 + n, minutes_ago=600 + n, anon="browser-cap1") for n in range(3)]
    assert post(client, world["keys"]["b_collector"], old + [event(9100, "purchase", minutes_ago=1, anon="browser-cap2", value_minor=4242, currency="USD")]).status_code == 200
    monkeypatch.setattr(events_api, "MAX_ROWS", 2)
    body = get(client, "/api/events/revenue?days=7", world["keys"]["b_viewer"]).json()
    assert body["only_newest_events"] == 2 and 12019 in [c["revenue_minor"] for c in body["channels"]]      # 4242 posted a minute ago and the 7777 of ten minutes ago
