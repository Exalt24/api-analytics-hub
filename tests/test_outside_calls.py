"""Calls that wait on something outside the app: each service has threads of its own, and none is made with a database transaction open."""
from __future__ import annotations

import ast
import asyncio
import contextlib
import contextvars
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest

APP = Path(__file__).resolve().parents[1] / "app"

#: Work of this process's own, or a read of this process's own input: no other service can make it slow.
LOCAL = {("jobs/documents.py", "render.to_pdf"), ("msp/mcp_server.py", "source.readline")}


def test_a_service_that_does_not_answer_uses_up_only_its_own_threads():
    from app import outside

    async def run():
        asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(max_workers=1))
        release = threading.Event()
        hung = [asyncio.ensure_future(outside.run("one", release.wait, 30)) for _ in range(outside.THREADS * 3)]
        try:
            assert await asyncio.wait_for(outside.run("another", lambda: 1), 5) == 1
            # the event loop uses the shared pool for its own work, such as looking a host name up
            assert await asyncio.wait_for(asyncio.to_thread(lambda: 2), 5) == 2
        finally:
            release.set()
            await asyncio.gather(*hung)

    asyncio.run(run())


def test_the_context_of_the_request_goes_with_the_call():
    from app import outside

    asked = contextvars.ContextVar("asked", default="nobody")

    async def run():
        asked.set("request 7")
        return await outside.run("one", lambda suffix, end="": asked.get() + suffix + end, "!", end="?")

    assert asyncio.run(run()) == "request 7!?"


class Stall:
    """A call that is answered only once the event loop has noticed it is waiting. Made on the loop's own thread, nothing can notice, and it gives up."""

    def __init__(self):
        self.asked, self.let_go, self.went_on = threading.Event(), threading.Event(), None

    def __call__(self, answer=None):
        self.asked.set()
        self.went_on = self.let_go.wait(5)
        return answer


async def meanwhile(work, stall: Stall):
    task = asyncio.ensure_future(work)
    while not stall.asked.is_set() and not task.done():
        await asyncio.sleep(0.01)
    stall.let_go.set()
    try:
        return await task
    finally:
        assert stall.asked.is_set()
        assert stall.went_on, "the app did nothing else while it waited"


def test_checking_a_typed_server_address_does_not_stop_the_app(monkeypatch):
    # the check looks the host name up, and a name server that does not answer is waited for
    from app.api import platforms
    from app.api.refused import Refused
    from app.connectors import stored

    stall = Stall()

    def slow(platform, typed):
        stall()
        raise stored.BadCredentials("That server address could not be found.")

    monkeypatch.setattr(stored, "clean_fields", slow)
    with pytest.raises(Refused):
        asyncio.run(meanwhile(platforms._checked("shopify", {}), stall))


@pytest.mark.parametrize("stalled", ["the archive", "the window", "the index", "a search"])
def test_a_job_store_that_does_not_answer_does_not_stop_the_app(stalled):
    pytest.importorskip("redis")
    pytest.importorskip("qdrant_client")
    from jobs_fixtures import DSN, add_tenant, job, port_open, reset_schema

    if not port_open(DSN):
        pytest.skip("Postgres not reachable")
    from app.api import jobs
    from app.db import Database
    from app.jobs.pipeline import JobPipeline

    stall = Stall()
    reset_schema()
    tenant = add_tenant("tenant-a")
    archive = SimpleNamespace(put_batch=lambda *a: stall("key") if stalled == "the archive" else "key")
    dedupe = SimpleNamespace(seen_many=lambda tenant_id, members, mark=True: stall([False] * len(members)) if stalled == "the window" else [False] * len(members))
    index = SimpleNamespace(add=lambda tenant_id, rows: stall(len(rows)) if stalled == "the index" else len(rows),
                            search=lambda tenant_id, q, k: stall([]))

    async def run():
        db = Database(DSN, max_size=3)
        await db.connect()
        try:
            pipeline = JobPipeline(db, archive=archive, dedupe=dedupe, index=index)
            if stalled == "a search":
                request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(db=db, jobs=SimpleNamespace(index=index))))
                found = await meanwhile(jobs.list_jobs(request, q="engineer", limit=5, principal=SimpleNamespace(tenant_id=tenant)), stall)
                assert found == {"jobs": []}
            else:
                done = await meanwhile(pipeline.ingest_batch(tenant, "greenhouse", "batch-1", {}, [job(1)]), stall)
                assert done.new_jobs == 1 and done.embedded == 1 and done.archive_key == "key"
        finally:
            await db.close()

    asyncio.run(run())


def _name(node) -> str:
    if isinstance(node, ast.Attribute):
        return _name(node.value) + "." + node.attr
    if isinstance(node, ast.Call):
        return _name(node.func) + "()"
    return node.id if isinstance(node, ast.Name) else "?"


def _trees():
    for path in sorted(APP.rglob("*.py")):
        yield path.relative_to(APP).as_posix(), ast.parse(path.read_text(encoding="utf-8"))


def test_nothing_waits_for_another_service_on_the_pool_every_call_shares():
    shared = [(file, node.lineno) for file, tree in _trees() for node in ast.walk(tree)
              if isinstance(node, ast.Call) and _name(node.func).split(".")[-1] in ("to_thread", "run_in_threadpool")
              and (file, _name(node.args[0])) not in LOCAL]
    assert shared == []


def test_no_call_to_another_service_is_made_with_a_database_transaction_open():
    inside = []
    for file, tree in _trees():
        for block in ast.walk(tree):
            if not isinstance(block, ast.AsyncWith) or not any(
                    isinstance(i.context_expr, ast.Call) and _name(i.context_expr.func).split(".")[-1] in ("tenant", "unscoped", "acquire", "session") for i in block.items):
                continue
            inside.extend((file, node.lineno) for part in block.body for node in ast.walk(part)
                          if isinstance(node, ast.Call) and _name(node.func) in ("outside.run", "asyncio.to_thread"))
    # the monthly mail job is a process of its own: it holds its month while it sends, and nothing else waits on its connections
    assert [found for found in inside if found[0] != "report/schedule.py"] == []


def test_two_threads_that_reach_the_index_first_make_its_collection_once(monkeypatch):
    # the index is asked from threads of its own, so the first uses of it after a start can run side by side
    pytest.importorskip("qdrant_client")
    from app.jobs import embed

    monkeypatch.setattr(embed, "QdrantVectorStore", lambda **kwargs: SimpleNamespace(add_texts=lambda texts, metadatas, ids: None))
    made = []
    both = threading.Barrier(2)

    def measure(text):
        with contextlib.suppress(threading.BrokenBarrierError):
            both.wait(0.5)  # lines the two up where nothing else holds one of them back
        return [0.0]

    def create(name, vectors_config):
        if name in made:
            raise RuntimeError("Collection %s already exists" % name)
        made.append(name)

    client = SimpleNamespace(collection_exists=lambda name: name in made, create_collection=create, create_payload_index=lambda *a, **k: None)
    index = embed.JobIndex(client, SimpleNamespace(embed_query=measure))
    with ThreadPoolExecutor(max_workers=2) as pool:
        written = list(pool.map(lambda n: index.add("tenant", [{"id": n, "title": "Engineer"}]), ("a", "b")))
    assert written == [1, 1] and made == ["job_postings"]
