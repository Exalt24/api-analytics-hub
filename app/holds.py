"""A hold on a piece of work that lasts only while the process doing it is alive.

A row says "held until a time" so that two runs do not do one thing at once. A lock in the database would say it too, and would keep a connection for as
long as the work takes, which for a call to a vendor that does not answer is minutes. The holder pushes that time on every few seconds, so a process that stops (a
deploy, a crash) leaves a hold that lapses within half a minute, and nothing goes on saying the work is being done when nothing is doing it.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import Any, AsyncIterator, Awaitable, Callable

import asyncpg

log = logging.getLogger("hub")

#: How long a hold stands after it was last pushed on.
SECONDS = 30
#: The interval for `update ... set <column> = now() + $n::text::interval`.
INTERVAL = "%d seconds" % SECONDS
#: How often it is pushed on: several tries fit inside one hold, so a database that stumbles once does not let it go.
EVERY = 5.0


def keep(renew: Callable[[], Awaitable[Any]]) -> asyncio.Task:
    """Call `renew` every few seconds until `drop` is given the task this returns."""

    async def beat() -> None:
        while True:
            await asyncio.sleep(EVERY)
            try:
                await renew()
            except Exception as exc:  # noqa: BLE001  the work goes on, and the next beat tries again
                log.warning("a hold was not renewed", extra={"event": "hold_not_renewed", "error": type(exc).__name__})

    return asyncio.create_task(beat())


class StillHeld(RuntimeError):
    """Another run has had its turn for longer than any renewal takes."""


#: How long a run waits for another's turn to end: longer than a vendor's token address is given, which is three tries of 30 seconds.
PATIENCE = 150.0
#: How often a waiting run looks again.
LOOK = 0.2


@contextlib.asynccontextmanager
async def turn(db: Any, table: str, tenant_id: str, row_id: str) -> AsyncIterator[None]:
    """One run at a time at one row, across every process, with no database connection held while it works: the turn is a time on the row
    (migrations/076), pushed on while the holder lives. `table` is a name written in this code, never one from a request. A row that is gone has nobody
    to wait for."""
    claim = ("update %s set renewing_until = now() + $3::text::interval where id = $1::uuid and tenant_id = $2::uuid "
             "and (renewing_until is null or renewing_until < now()) returning true" % table)
    until = asyncio.get_running_loop().time() + PATIENCE
    while True:
        async with db.unscoped() as conn:
            mine = await conn.fetchval(claim, row_id, tenant_id, INTERVAL)
            there = mine or await conn.fetchval("select true from %s where id = $1::uuid and tenant_id = $2::uuid" % table, row_id, tenant_id)
        if mine or not there:
            break
        if asyncio.get_running_loop().time() > until:
            raise StillHeld("another run has had this turn for more than %d seconds" % PATIENCE)
        await asyncio.sleep(LOOK)

    async def renew() -> None:
        async with db.unscoped() as conn:
            await conn.execute("update %s set renewing_until = now() + $2::text::interval where id = $1::uuid" % table, row_id, INTERVAL)

    beat = keep(renew) if mine else None
    try:
        yield
    finally:
        if beat is not None:
            await drop(beat)
            try:
                async with db.unscoped() as conn:
                    await conn.execute("update %s set renewing_until = null where id = $1::uuid" % table, row_id)
            except Exception as exc:  # noqa: BLE001  it lapses by itself, and what the turn was for is already done
                log.warning("a turn was not given back", extra={"event": "turn_not_given_back", "error": type(exc).__name__})


@contextlib.asynccontextmanager
async def named_turn(db: Any, tenant_id: str, name: str) -> AsyncIterator[None]:
    """One run at a time at one piece of work that has no row of its own, across every process, with no database connection held while it works
    (migrations/082). A holder that stops leaves a turn that lapses."""
    claim = ("insert into work_turn (tenant_id, name, held_until) values ($1::uuid, $2, now() + $3::text::interval) "
             "on conflict (tenant_id, name) do update set held_until = excluded.held_until where work_turn.held_until < now() returning true")
    until = asyncio.get_running_loop().time() + PATIENCE
    while True:
        try:
            async with db.tenant(tenant_id) as conn:
                mine = await conn.fetchval(claim, tenant_id, name, INTERVAL)
        except asyncpg.UndefinedTableError:  # a database still without migration 082 has no turns to take: the work goes on as it did
            yield
            return
        if mine:
            break
        if asyncio.get_running_loop().time() > until:
            raise StillHeld("another run has had this turn for more than %d seconds" % PATIENCE)
        await asyncio.sleep(LOOK)

    async def renew() -> None:
        async with db.tenant(tenant_id) as conn:
            await conn.execute("update work_turn set held_until = now() + $3::text::interval where tenant_id = $1::uuid and name = $2", tenant_id, name, INTERVAL)

    beat = keep(renew)
    try:
        yield
    finally:
        await drop(beat)
        try:
            async with db.tenant(tenant_id) as conn:
                await conn.execute("delete from work_turn where tenant_id = $1::uuid and name = $2", tenant_id, name)
        except Exception as exc:  # noqa: BLE001  it lapses by itself, and what the turn was for is already done
            log.warning("a turn was not given back", extra={"event": "turn_not_given_back", "error": type(exc).__name__})


async def drop(beat: asyncio.Task) -> None:
    """Stop renewing. Waited for, so that no renewal lands after the hold is let go."""
    beat.cancel()
    try:
        await beat
    except asyncio.CancelledError:
        pass
