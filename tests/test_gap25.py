"""The fourth and fifth rounds' failure findings: a partly read Amazon window, a lost schedule row and an outage told as a rate limit."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.connectors.amazon_sp_api import AmazonSpApiConnector
from app.connectors.base import CanonicalPoint, FetchResult
from app.sync import clock
from app.sync.runner import SyncRunner
from test_platforms_db import _reachable, call, client, fake_platform, rows, world  # noqa: E402,F401

needs_db = pytest.mark.skipif(not _reachable(), reason="Postgres not reachable, run docker compose up -d")


class NewestFirst:
    """Reads only the newest `per_turn` days of what it is asked, as a platform with a rate limit does, and writes a row for every day read."""

    fills_unread_days = "orders"

    def __init__(self, per_turn: int):
        self.per_turn, self.asked = per_turn, []

    async def fetch(self, *, window_start, window_end):
        self.asked.append((window_start, window_end))
        read = max(window_start, window_end - timedelta(days=self.per_turn))
        early = read > window_start
        self.degraded_metrics = {"orders"} if early else set()
        self.read_from = read if early else None
        yield FetchResult(points=[CanonicalPoint("orders", read + timedelta(days=n), 1, None, {}) for n in range((window_end - read).days)], api_calls=1)

    async def aclose(self):
        pass


def _connection(client_, world_, host):
    body = {"credentials": {"base_url": "https://%s.odoo.com" % host, "api_key": "one"}}
    return call(client_, world_, "post", "/api/platforms/odoo/connections", json=body).json()["id"]


def test_the_amazon_connector_says_it_writes_a_row_for_each_day_it_reads():
    assert AmazonSpApiConnector.fills_unread_days == "amazon_orders"


@needs_db
def test_days_a_partial_reading_left_out_are_asked_for_on_later_turns_until_none_is_left(client, world):
    cid = _connection(client, world, "slow")
    loop, _, app = client
    db, connector = app.state.worker_db, NewestFirst(20)
    end = datetime.now(timezone.utc).date() + timedelta(days=1)
    first = end - timedelta(days=clock.FIRST_WINDOW_DAYS)

    async def connector_for(tenant_id, connection_id):
        if connection_id != cid:
            raise RuntimeError("another connection of the world")
        return connector

    def turn():
        rows(world, "update sync_schedule set next_run_at = now() where connection_id = %s", cid)
        connector.asked.clear()
        loop.run_until_complete(clock.run_due(db, connector_for))
        return connector.asked

    held = "select count(*), min(observed_on) from metric_snapshot where connection_id = %s and metric_key = 'orders'"
    assert turn() == [(first, end)]
    assert rows(world, held, cid) == [(20, end - timedelta(days=20))]
    started = "select window_start from sync_run where connection_id = %s and status = 'partial'"
    assert rows(world, started, cid) == [(end - timedelta(days=20),)], "the run is recorded from the first day it holds"
    # the next turns read the last few days and then as much of what is still owed as they can
    # on the first turn of a day, which would read two months again, only the days since are read while older ones are owed
    rows(world, "update sync_schedule set last_succeeded_at = now() - interval '1 day' where connection_id = %s", cid)
    assert turn() == [(end - timedelta(days=clock.WINDOW_DAYS + 1), end), (first, end - timedelta(days=20))]
    turn()
    turn()
    assert rows(world, held, cid) == [(clock.FIRST_WINDOW_DAYS, first)]
    assert turn() == [(end - timedelta(days=clock.WINDOW_DAYS), end)], "nothing is owed, so nothing more is asked"
    assert loop.run_until_complete(clock.unread_days(db, cid, "orders", datetime.now(timezone.utc).date())) is None


@needs_db
def test_a_connection_whose_schedule_was_lost_is_put_back_on_it(client, world):
    cid = _connection(client, world, "lost")
    loop, _, app = client
    bare = str(rows(world, "insert into platform_connection (tenant_id, platform, external_account, credentials_enc) values (%s, 'odoo', 'no-credential', ''::bytea) returning id", world["tenant"])[0][0])
    rows(world, "delete from sync_schedule where connection_id = %s", cid)

    async def put_back():
        async with app.state.worker_db.unscoped() as conn:
            await clock.ensure_schedules(conn)

    loop.run_until_complete(put_back())
    scheduled = "select count(*) from sync_schedule where connection_id = %s"
    assert rows(world, scheduled, cid) == [(1,)] and rows(world, scheduled, bare) == [(0,)]


@needs_db
def test_the_dashboard_compares_sales_only_over_days_amazon_holds_too(client, world):
    today = datetime.now(timezone.utc).date()
    ids = {}
    for platform, days in (("lazada", 90), ("amazon_sp_api", 40)):
        ids[platform] = str(rows(world, "insert into platform_connection (tenant_id, platform, external_account, credentials_enc) values (%s, %s, %s, ''::bytea) returning id",
                                 world["tenant"], platform, "shop-" + platform)[0][0])
        for back in (1, days):
            rows(world, "insert into metric_snapshot (tenant_id, connection_id, metric_key, observed_on, value_numeric) values (%s, %s, 'orders', %s, 1) returning 1",
                 world["tenant"], ids[platform], today - timedelta(days=back))
    answer = call(client, world, "get", "/api/kpis?days=30").json()
    assert answer["store_from"] == (today - timedelta(days=40)).isoformat()


@needs_db
def test_a_partial_sync_pressed_by_hand_is_finished_back_to_its_first_day(client, world):
    cid = _connection(client, world, "byhand")
    loop, _, app = client
    end = datetime.now(timezone.utc).date() + timedelta(days=1)
    asked = end - timedelta(days=clock.LONGEST_HAND_DAYS)
    loop.run_until_complete(SyncRunner(app.state.worker_db).run_once(
        tenant_id=world["tenant"], connection_id=cid, connector=NewestFirst(20), window_start=asked, window_end=end, trigger="manual"))
    assert loop.run_until_complete(clock.unread_days(app.state.worker_db, cid, "orders", datetime.now(timezone.utc).date())) == (asked, end - timedelta(days=20))
