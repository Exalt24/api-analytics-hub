"""Gap round 24: figures a sync must not take away."""
from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from app.connectors import stored  # noqa: E402
from app.connectors.base import RateLimited  # noqa: E402
from app.connectors.msgraph import MicrosoftGraphConnector  # noqa: E402
from app.connectors.ninjaone import NinjaOneConnector  # noqa: E402
from app.connectors.ninjaone_fake import FakeNinjaOne  # noqa: E402
from app.connectors.registry import registry  # noqa: E402
from app.connectors.shopify import ShopifyConnector  # noqa: E402
from app.sync import runner  # noqa: E402
from app.sync.runner import SyncRunner  # noqa: E402
from test_gap23 import figures, order, shop  # noqa: E402
from test_platforms_db import _reachable, call, client, fake_platform, rows, world  # noqa: E402,F401
from vendor_helpers import client as http, retrier  # noqa: E402

needs_db = pytest.mark.skipif(not _reachable(), reason="Postgres not reachable, run docker compose up -d")


def test_a_changed_order_on_a_day_the_store_no_longer_serves_whole_leaves_that_day_alone():
    connector, asked = shop([order("2026-08-01", "5.00")], changed=[order("2026-06-04", "1.00"), order("2026-06-05", "2.00")])
    connector.changed_since = datetime(2026, 8, 2, tzinfo=timezone.utc)
    got = figures(connector)                                   # the window ends on 3 August, and 60 days before that is 4 June
    assert ("orders", date(2026, 6, 4)) in got and ("orders", date(2026, 6, 5)) in got
    connector, _ = shop([order("2026-08-01", "5.00")], changed=[order("2026-06-03", "1.00")])
    connector.changed_since = datetime(2026, 8, 2, tzinfo=timezone.utc)
    assert ("orders", date(2026, 6, 3)) not in figures(connector)


def test_a_source_that_lists_what_is_there_now_says_which_counts_only_grow():
    assert NinjaOneConnector.counts_only_grow == {"nj_alerts_created"}
    assert MicrosoftGraphConnector.counts_only_grow == {"sp_register_items_created", "sp_register_items_modified"}


def _connection(client_, world_, host):
    body = {"credentials": {"base_url": "https://%s.odoo.com" % host, "api_key": "one"}}
    return call(client_, world_, "post", "/api/platforms/odoo/connections", json=body).json()["id"]


@needs_db
def test_a_later_read_never_takes_a_counted_alert_off_its_day(client, world):
    rows(world, (ROOT / "migrations" / "027_ninjaone_metrics.sql").read_text(encoding="utf-8"))
    cid = _connection(client, world, "alerts")
    loop, _, app = client
    end = datetime.now(timezone.utc).date() + timedelta(days=1)
    then = datetime.now(timezone.utc) - timedelta(days=20)
    with FakeNinjaOne(client_id="c", client_secret="s") as server:
        server.add_device(1)
        for uid in ("a", "b"):
            server.add_alert(uid, 1, then)

        def read():
            connector = NinjaOneConnector(client_id="c", client_secret="s", base_url=server.url, client=http(), retrier=retrier(None), epoch_unit=server.epoch_unit)
            return loop.run_until_complete(SyncRunner(app.state.worker_db).run_once(
                tenant_id=world["tenant"], connection_id=cid, connector=connector, window_start=end - timedelta(days=62), window_end=end))

        stored = "select value_numeric from metric_snapshot where connection_id = %s and metric_key = 'nj_alerts_created' and observed_on = %s"
        assert read().status == "succeeded" and rows(world, stored, cid, then.date()) == [(2,)]
        server.alerts.clear()                                  # the technicians reset both
        assert read().status == "succeeded" and rows(world, stored, cid, then.date()) == [(2,)]
        for uid in ("c", "d", "e"):
            server.add_alert(uid, 1, then)
        assert read().status == "succeeded" and rows(world, stored, cid, then.date()) == [(3,)]
        active = "select value_numeric from metric_snapshot where connection_id = %s and metric_key = 'nj_alerts_active' and observed_on = %s"
        server.alerts.clear()
        read()
        assert rows(world, active, cid, datetime.now(timezone.utc).date()) == [(0,)], "a gauge still follows the source down"


class Stopped:
    """A connector that read only part of its window and says so."""

    degraded_metrics = {"orders"}
    partial_reason = "Only the last week was read."

    async def fetch(self, *, window_start, window_end):
        return
        yield


@needs_db
def test_a_read_that_stopped_early_says_in_the_sync_log_why_it_is_partial(client, world):
    cid = _connection(client, world, "partial")
    loop, _, app = client
    out = loop.run_until_complete(SyncRunner(app.state.worker_db).run_once(tenant_id=world["tenant"], connection_id=cid, connector=Stopped()))
    assert out.status == "partial"
    run = call(client, world, "get", "/api/runs?connection_id=%s" % cid).json()["runs"][0]
    assert (run["status"], run["error_detail"]) == ("partial", "Only the last week was read.")


@pytest.mark.parametrize("answers, waits", [([429, 429], [7.0, 7.0]), ([503, 500, 502], [1.0, 2.0, 4.0]), (["throttled"], [1.0])])
def test_a_page_the_shop_refused_is_asked_again(answers, waits):
    left, slept = list(answers), []

    def handler(request):
        if left:
            answer = left.pop(0)
            if answer == "throttled":
                return httpx.Response(200, json={"errors": [{"message": "Throttled", "extensions": {"code": "THROTTLED"}}]})
            return httpx.Response(answer, headers={"Retry-After": "7"} if answer == 429 else {})
        return httpx.Response(200, json={"data": {"shop": {"name": "Shop", "myshopifyDomain": "test.myshopify.com"}}})

    async def sleep(seconds):
        slept.append(seconds)

    connector = ShopifyConnector(shop_domain="test.myshopify.com", access_token="t", client=httpx.AsyncClient(transport=httpx.MockTransport(handler)), sleep=sleep)
    assert asyncio.run(connector.verify()).startswith("Shop") and slept == waits


@pytest.mark.parametrize("answer, calls", [(httpx.Response(429, headers={"Retry-After": "120"}), 1), (httpx.Response(503), 4)])
def test_a_shop_that_stays_busy_is_left_to_the_next_run(answer, calls):
    asked = []

    async def sleep(seconds):
        return None

    connector = ShopifyConnector(shop_domain="test.myshopify.com", access_token="t", sleep=sleep,
                                 client=httpx.AsyncClient(transport=httpx.MockTransport(lambda request: asked.append(1) or answer)))
    with pytest.raises(RateLimited):
        asyncio.run(connector.verify())
    assert len(asked) == calls


def test_a_heartbeat_that_failed_is_tried_again(monkeypatch):
    monkeypatch.setattr(runner, "HEARTBEAT_SECONDS", 0.001)
    beats = []

    class Db:
        @contextlib.asynccontextmanager
        async def unscoped(self):
            beats.append(1)
            if len(beats) == 1:
                raise ConnectionError("the database blinked")
            yield self

        async def execute(self, *args):
            return None

    async def go():
        task = asyncio.create_task(SyncRunner(Db())._heartbeat("run", "token"))
        while len(beats) < 3 and not task.done():
            await asyncio.sleep(0.001)
        alive = not task.done()
        task.cancel()
        return alive

    assert asyncio.run(go())


@needs_db
def test_a_token_saved_by_a_person_while_a_sync_ran_stays(client, world):
    cid = _connection(client, world, "tokens")
    loop, _, app = client
    running = loop.run_until_complete(stored.stored_connector(app.state.worker_db, world["tenant"], cid))
    assert call(client, world, "post", "/api/platforms/connections/%s/credentials" % cid,
                json={"credentials": {"base_url": "https://tokens.odoo.com", "api_key": "typed-since"}}).status_code == 200
    running.window = None                                   # the run renewed its own token
    assert loop.run_until_complete(stored.keep_rotated(app.state.worker_db, world["tenant"], cid, running)) is False
    again = loop.run_until_complete(stored.stored_connector(app.state.worker_db, world["tenant"], cid))
    assert again.values["api_key"] == "typed-since"
    again.window = None
    assert loop.run_until_complete(stored.keep_rotated(app.state.worker_db, world["tenant"], cid, again)) is True


@needs_db
def test_a_busy_platform_saves_nothing_when_no_token_was_renewed(client, world, monkeypatch):
    class Busy:
        external_account = "busy"

        def __init__(self, **values):
            self.values = values

        async def verify(self):
            raise RateLimited(detail="busy")

        def rotated_credentials(self):
            return {"api_key": self.values["api_key"]}

        async def aclose(self):
            return None

    monkeypatch.setitem(registry._specs, "odoo", dataclasses.replace(registry.get("odoo"), factory=Busy))
    before = rows(world, "select count(*) from platform_connection")
    r = call(client, world, "post", "/api/platforms/odoo/connections", json={"credentials": {"base_url": "https://busy.odoo.com", "api_key": "typo"}})
    assert r.status_code == 424, r.text
    assert rows(world, "select count(*) from platform_connection") == before


def test_a_query_whose_caller_asks_again_itself_is_asked_once():
    asked, waits = [], []

    def handler(request):
        asked.append(1)
        return httpx.Response(503, json={"errors": "down"})

    async def sleep(seconds):
        waits.append(seconds)

    connector = ShopifyConnector(shop_domain="test.myshopify.com", access_token="t", client=httpx.AsyncClient(transport=httpx.MockTransport(handler)), sleep=sleep)
    with pytest.raises(RateLimited):
        asyncio.run(connector.graphql("{ shop { name } }"))
    assert (len(asked), waits) == (1, [])
