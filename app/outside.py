"""Threads for calls that wait on another service.

`asyncio.to_thread` runs everything on one pool of a few dozen threads, and a service that stopped answering filled it: a receipt could not be read because
the parcel tracker was hanging. Each service has threads of its own here, so the calls that wait are only its own.
"""
from __future__ import annotations

import asyncio
import contextvars
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from typing import Any, Callable, TypeVar

T = TypeVar("T")

#: How many calls to one service wait at once. A further one waits behind them, which delays that service alone.
THREADS = 8

_pools: dict[str, ThreadPoolExecutor] = {}


async def run(service: str, work: Callable[..., T], /, *args: Any, **kwargs: Any) -> T:
    """`asyncio.to_thread` on the threads of `service`."""
    pool = _pools.get(service)
    if pool is None:
        pool = _pools[service] = ThreadPoolExecutor(max_workers=THREADS, thread_name_prefix="outside-" + service)
    call = partial(contextvars.copy_context().run, work, *args, **kwargs)
    return await asyncio.get_running_loop().run_in_executor(pool, call)
