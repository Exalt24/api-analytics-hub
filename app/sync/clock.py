"""The clock of the sync: every connection that is due is synced, with nobody pressing anything.

`run_due` is the one path the scheduler loop, the Shopify webhook and the tick route all call. `claim_sync` stays the only lock, so two callers can never run one
connection at the same time. A connection takes its turn BEFORE it runs: a failing one then waits its cadence like any other, and a webhook that arrives while it
runs marks it due again, so the order that came in mid-run is read on the next turn.
"""
from __future__ import annotations

import logging
from datetime import date, datetime, timedelta, timezone
from typing import Awaitable, Callable

from app.connectors.base import RateLimited
from app.connectors.registry import registry
from app.connectors.stored import keep_rotated
from app.sync.runner import RunOutcome, SyncRunner

log = logging.getLogger("hub")

#: Seconds between two scheduled reads of one connection. A webhook brings an order in sooner than this.
CADENCE_SECONDS = 3600
#: Days re-read on each turn, today included. The first turn of a day reads FIRST_WINDOW_DAYS instead, so a late refund, edit, cancellation or
#: restated figure older than this still lands.
WINDOW_DAYS = 3
#: Days read the first time: two calendar months at their longest, so last month is whole on whatever day a store is connected. A platform that
#: serves less is read as far as it goes.
FIRST_WINDOW_DAYS = 62
#: The most one scheduled turn reads after a gap, for a platform that names no limit of its own.
LONGEST_WINDOW_DAYS = 366
#: After this many failures in a row the schedule stops and says why. A revoked token otherwise retries forever. A failure counts only when half a
#: cadence has passed since the last counted one: every order webhook starts a read, so an outage of seconds in a busy store is still one failure.
PAUSE_AFTER = 8
#: The same for a platform that is down or asks us to slow down, which mends itself: three days of hourly reads, so that a night's outage ends in figures.
PAUSE_AFTER_OUTAGE = 72
#: An account under `.invalid`, a name reserved never to resolve, holds sample data: there is nothing to read from it, so it is never queued and
#: a pause left on it is not announced. A LIKE pattern, matched without case.
SAMPLE_ACCOUNT = "%.invalid"

ConnectorFor = Callable[[str, str], Awaitable[object]]


def window_days(platform: str, last_read: date | None, today: date) -> int:
    """How many days a turn reads, today included: the first time and on the first turn of a day, two months; otherwise the last few. After a
    pause or a disconnection it reads back over the missed days, as far as the platform serves."""
    reach = registry.max_backfill_days(platform)
    if last_read is None:
        return min(FIRST_WINDOW_DAYS, reach or FIRST_WINDOW_DAYS)
    missed = max((today - last_read).days, 0)
    days = max(WINDOW_DAYS + missed, FIRST_WINDOW_DAYS) if missed else WINDOW_DAYS
    return min(days, reach or LONGEST_WINDOW_DAYS)


async def ensure_schedules(conn, cadence: int = CADENCE_SECONDS) -> None:
    """A schedule row for every active connection that can be read and has none: a Shopify store, and any platform that holds a credential.
    A sample account is left off. Connecting puts the row on in a step of its own, so a database blip between the two is put right here."""
    await conn.execute(
        "insert into sync_schedule (connection_id, tenant_id, cadence_seconds) "
        "select id, tenant_id, $1 from platform_connection where status = 'active' and (platform = 'shopify' or (platform = any($2::text[]) and octet_length(credentials_enc) > 0)) "
        "and external_account not ilike $3 on conflict (connection_id) do nothing",
        cadence, registry.platforms(), SAMPLE_ACCOUNT,
    )


async def restart(conn, connection_id: str, tenant_id: str, cadence: int = CADENCE_SECONDS) -> None:
    """A connection just given a working credential: on the schedule, due now, and no longer paused for the old one's failures."""
    await conn.execute(
        "insert into sync_schedule (connection_id, tenant_id, cadence_seconds) values ($1::uuid, $2::uuid, $3) "
        "on conflict (connection_id) do update set enabled = true, consecutive_failures = 0, last_failed_at = null, paused_reason = null, next_run_at = now()",
        connection_id, tenant_id, cadence,
    )


async def recovered(db, connection_id: str) -> None:
    """A read by hand that worked: the connection is fine again, so a paused schedule is switched back on. ``last_succeeded_at`` stays the clock's
    own, so a connection the clock never read still gets its first month from it. `db` is a pool in the worker role."""
    async with db.unscoped() as conn:
        await conn.execute(
            "update sync_schedule set enabled = true, consecutive_failures = 0, last_failed_at = null, paused_reason = null, "
            "next_run_at = case when enabled then next_run_at else now() + make_interval(secs => cadence_seconds) end "
            "where connection_id = $1::uuid",
            connection_id,
        )


async def mark_due(conn, connection_id: str) -> None:
    await conn.execute("update sync_schedule set next_run_at = now() where connection_id = $1::uuid and enabled", connection_id)


async def _after(db, connection_id: str, outcome: RunOutcome | None) -> None:
    async with db.unscoped() as conn:
        if outcome is not None and not outcome.claimed:
            # someone else is reading it now: come back shortly, in case their window missed what woke us
            await conn.execute("update sync_schedule set next_run_at = now() + interval '30 seconds' where connection_id = $1::uuid", connection_id)
        elif outcome is not None and outcome.status in ("succeeded", "partial"):
            await conn.execute("update sync_schedule set last_succeeded_at = now(), consecutive_failures = 0, last_failed_at = null where connection_id = $1::uuid", connection_id)
        else:
            limit = PAUSE_AFTER_OUTAGE if outcome is not None and outcome.error_code == RateLimited.code else PAUSE_AFTER
            await conn.execute(
                "update sync_schedule set consecutive_failures = consecutive_failures + 1, last_failed_at = now(), "
                "enabled = consecutive_failures + 1 < $2, "
                "paused_reason = case when consecutive_failures + 1 < $2 then paused_reason else 'it failed ' || (consecutive_failures + 1) || ' times in a row' end "
                "where connection_id = $1::uuid and (last_failed_at is null or last_failed_at <= now() - make_interval(secs => cadence_seconds / 2.0))",
                connection_id, limit,
            )


#: The longest a sync pressed by hand may ask for, so a partial one is still finished later.
LONGEST_HAND_DAYS = 90
#: How far back a day that was never read is still asked for.
OLDEST_UNREAD_DAYS = 730


async def unread_days(db, connection_id: str, metric: str, today: date) -> tuple[date, date] | None:
    """The newest run of days before today that readings of this account asked for and never got, as [first, stop). For a platform that
    writes a row of `metric` for every day it reads, a day without one was not read. None when every day since the first reading is held."""
    async with db.unscoped() as conn:
        found = await conn.fetchrow(
            "with began as (select greatest(min(started_at::date - case when trigger = 'manual' then $6::int else $3::int end), $2::date - $5::int) as first from sync_run "
            "  where connection_id = $1::uuid and status in ('succeeded', 'partial') having count(*) > 0), "
            "unread as (select d::date as day from began, generate_series(began.first::timestamp, ($2::date - 1)::timestamp, interval '1 day') d "
            "  where not exists (select 1 from metric_snapshot m where m.connection_id = $1::uuid and m.metric_key = $4 and m.observed_on = d::date)) "
            "select min(day) as first, max(day) + 1 as stop from (select day, day - (row_number() over (order by day))::int as block from unread) g "
            "group by block order by block desc limit 1",
            connection_id, today, FIRST_WINDOW_DAYS - 1, metric, OLDEST_UNREAD_DAYS, LONGEST_HAND_DAYS - 1)
    return (found["first"], found["stop"]) if found else None


async def run_due(db, connector_for: ConnectorFor, *, limit: int = 10) -> list[RunOutcome]:
    """Sync what is due, oldest first. `db` is a pool in the worker role."""
    async with db.unscoped() as conn:
        await ensure_schedules(conn)
        due = await conn.fetch(
            "select s.connection_id, s.tenant_id, c.platform, s.last_succeeded_at from sync_schedule s join platform_connection c on c.id = s.connection_id "
            "where s.enabled and c.platform = any($2::text[]) and c.status = 'active' and c.external_account not ilike $3 and s.next_run_at <= now() "
            "order by s.next_run_at limit $1",
            limit, registry.platforms(), SAMPLE_ACCOUNT,
        )
    outcomes: list[RunOutcome] = []
    for row in due:
        connection_id, tenant_id = str(row["connection_id"]), str(row["tenant_id"])
        async with db.unscoped() as conn:
            taken = await conn.fetchval(
                "update sync_schedule set next_run_at = now() + make_interval(secs => cadence_seconds) "
                "where connection_id = $1::uuid and next_run_at <= now() returning 1",
                connection_id,
            )
        if not taken:
            continue
        outcome = None
        connector = None
        try:
            connector = await connector_for(tenant_id, connection_id)
            end = datetime.now(timezone.utc).date() + timedelta(days=1)  # the first day NOT read, so today's orders are in
            last = row["last_succeeded_at"]
            days = window_days(row["platform"], last.astimezone(timezone.utc).date() if last else None, datetime.now(timezone.utc).date())
            day_metric = getattr(connector, "fills_unread_days", None)
            if day_metric and last and await unread_days(db, connection_id, day_metric, datetime.now(timezone.utc).date()):
                # older days are still owed, so the daily long reading is left out: its calls would be spent before they were reached
                days = min(days, WINDOW_DAYS + max((datetime.now(timezone.utc).date() - last.astimezone(timezone.utc).date()).days, 0))
            if hasattr(connector, "changed_since"):
                connector.changed_since = last  # a platform that can say what changed also re-reads older days the window does not reach
            outcome = await SyncRunner(db).run_once(
                tenant_id=tenant_id, connection_id=connection_id, connector=connector,
                window_start=end - timedelta(days=days), window_end=end, trigger="schedule",
            )
            outcomes.append(outcome)
            if day_metric and outcome.status == "succeeded":
                gap = await unread_days(db, connection_id, day_metric, datetime.now(timezone.utc).date())
                if gap:
                    outcomes.append(await SyncRunner(db).run_once(tenant_id=tenant_id, connection_id=connection_id, connector=connector,
                                                                  window_start=gap[0], window_end=gap[1], trigger="backfill"))
        except Exception:  # noqa: BLE001  one broken connection must not stop the others; the failure is recorded below
            log.exception("scheduled sync failed", extra={"event": "scheduled_sync_failed"})
        finally:
            if connector is not None:
                try:
                    await keep_rotated(db, tenant_id, connection_id, connector)
                except Exception:  # noqa: BLE001  the figures are already written; the next run says if the old token is refused
                    log.exception("a renewed token could not be stored", extra={"event": "token_keep_failed"})
                await connector.aclose()
        await _after(db, connection_id, outcome)
    return outcomes
