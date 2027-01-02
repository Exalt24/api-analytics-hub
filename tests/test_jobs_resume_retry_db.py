"""A resumed application whose fill stops with an error: it really tries again when nothing can have gone in, ends when it may have, and a run a stopped
server left filling is ended. Needs PostgreSQL only; the browser is stood in."""
from __future__ import annotations

import asyncio
import os
import sys
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
psycopg = pytest.importorskip("psycopg")
pytest.importorskip("asyncpg")
pytest.importorskip("aio_pika")

from app.db import Database  # noqa: E402
from app.jobs import hitl  # noqa: E402

DSN = os.environ.get("ANALYTICS_TEST_DSN", "postgresql://analytics:analytics@127.0.0.1:5433/analytics")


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
        conn.execute("insert into tenant (id, slug, name) values (%s, 'jobs', 'jobs')", (made,))
    return made


def waiting(tenant) -> str:
    # the token is each run's own: the table refuses the same one twice
    return str(sql("insert into application_run (tenant_id, apply_url, state, resume_token) values (%s, 'http://127.0.0.1:1/apply', 'waiting_review', %s) returning id",
                   tenant, "tok-" + uuid.uuid4().hex)[0][0])


def held(run_id):
    return sql("select state, resume_token, coalesce(detail, '') from application_run where id = %s", run_id)[0]


def resume(tenant, run_id, token=None, **kwargs):
    token = token or held(run_id)[1] or "spent"

    async def go():
        db = Database(DSN, max_size=2)
        await db.connect()
        try:
            return await hitl.resume_run(db, {"tenant_id": tenant, "run_id": run_id, "token": token}, browser={"mode": "local"}, **kwargs)
        finally:
            await db.close()

    return asyncio.run(go())


class _Page:
    async def goto(self, url):
        return None


@asynccontextmanager
async def _opened(mode, **kwargs):
    yield type("Opened", (), {"page": _Page()})()


def test_a_page_that_does_not_answer_leaves_the_run_waiting_so_the_next_try_is_a_real_one(tenant, monkeypatch):
    @asynccontextmanager
    async def refused(mode, **kwargs):
        raise ConnectionError("ERR_CONNECTION_REFUSED")
        yield

    monkeypatch.setattr(hitl, "open_page", refused)
    run_id = waiting(tenant)
    for _try in range(2):
        with pytest.raises(ConnectionError):
            resume(tenant, run_id, submit=True)
        state, token, detail = held(run_id)
        assert state == "waiting_review" and token and token.startswith("tok-") and "send it to manual review" in detail


def test_a_fill_that_stops_after_it_began_submitting_ends_and_is_never_sent_again(tenant, monkeypatch):
    calls = []

    async def half(page, kb, **kwargs):
        calls.append(1)
        raise RuntimeError("the tab closed")

    monkeypatch.setattr(hitl, "open_page", _opened)
    monkeypatch.setattr(hitl.formfill, "fill_form", half)
    run_id = waiting(tenant)
    with pytest.raises(RuntimeError):
        resume(tenant, run_id, submit=True)
    state, token, detail = held(run_id)
    assert (state, token) == ("failed", None) and "may have been submitted" in detail
    assert resume(tenant, run_id, submit=True) is None and len(calls) == 1
    # one that submits nothing is safe to try again
    dry = waiting(tenant)
    with pytest.raises(RuntimeError):
        resume(tenant, dry, submit=False)
    assert held(dry)[0] == "waiting_review" and held(dry)[1]


def test_a_run_a_stopped_server_left_filling_is_ended_and_a_fresh_one_is_left_alone(tenant):
    old, fresh = [str(sql("insert into application_run (tenant_id, apply_url, state, updated_at) values (%s, 'http://127.0.0.1:1/a', 'filling', now() - %s::interval) returning id",
                          tenant, age)[0][0]) for age in ("2 hours", "1 minute")]

    async def go():
        db = Database(DSN, max_size=2)
        await db.connect()
        try:
            await hitl.give_up_stale(db, tenant, old)
            await hitl.give_up_stale(db, tenant, fresh)
        finally:
            await db.close()

    asyncio.run(go())
    assert held(old)[0] == "failed" and "server stopped" in held(old)[2]
    assert held(fresh)[0] == "filling"


class _Done(BaseException):
    pass


def test_the_worker_stays_when_the_queue_goes_away_and_connects_again(monkeypatch):
    """A restart of RabbitMQ ended the process, and no answered application was ever sent again."""
    from app.jobs import worker

    asked = []

    class Broker:
        async def consume_one(self, queue, handler, *, timeout=5.0):
            asked.append("asked")
            if asked.count("asked") == 1:
                raise ConnectionError("CONNECTION_FORCED")
            raise _Done

        async def drop(self):
            asked.append("dropped")

        async def close(self):
            asked.append("closed")

    class Db:
        def __init__(self, **kwargs):
            pass

        async def connect(self):
            pass

        async def close(self):
            pass

    async def built(db):
        return type("Runtime", (), {"broker": Broker()})()

    monkeypatch.setattr(worker, "Database", Db)
    monkeypatch.setattr(worker, "build_jobs_runtime", built)
    monkeypatch.setattr(worker, "RECONNECT_SECONDS", 0)
    with pytest.raises(_Done):
        asyncio.run(worker.main(once=False))
    assert asked == ["asked", "dropped", "asked", "closed"]
