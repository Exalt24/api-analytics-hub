"""A hold on a piece of work that lasts only while the process doing it is alive.

A row says "held until a time" so that two runs do not do one thing at once. The holder pushes that time on every few seconds, so a process that stops (a
deploy, a crash) leaves a hold that lapses within half a minute, and nothing goes on saying the work is being done when nothing is doing it.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Awaitable, Callable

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


async def drop(beat: asyncio.Task) -> None:
    """Stop renewing. Waited for, so that no renewal lands after the hold is let go."""
    beat.cancel()
    try:
        await beat
    except asyncio.CancelledError:
        pass
