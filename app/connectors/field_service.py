"""What the two field service connectors (servicem8.py, servicetitan.py) share: a whole job list read in a thread, cut into days here, written once.

The vendor clients are the synchronous ones in app/orchestration/. Neither connector asks the vendor to filter by date (ServiceM8 shows no example of a filter
with its cursor, and no ServiceTitan filter was confirmed), so every job is read and the window is cut here, bounded by `MAX_JOBS`. No resume cursor is issued, so
a run cannot write half a day, and a day with no job is written as zero because the whole list was read.
"""
from __future__ import annotations

import os
from datetime import date, timedelta
from typing import Any, AsyncIterator, Iterable

from app import outside
from app.orchestration.errors import ApiError, AuthError, OrchestrationError, RateLimitedError

from .base import AuthRevoked, CanonicalPoint, Connector, FetchResult, RateLimited, UpstreamBroken

MAX_JOBS = 200_000


def operator_address(variable: str, default: str) -> str:
    """The vendor's address, or the one an operator set for a local run against a stand-in. A tenant never types it."""
    return os.environ.get(variable) or default


async def call(what: str, work, *args: Any) -> Any:
    """Run a blocking vendor call and say its failures the way the sync runner reads them."""
    try:
        return await outside.run(what, work, *args)
    except AuthError as exc:
        raise AuthRevoked("%s did not accept the credential (HTTP %d)" % (what, exc.status)) from None
    except RateLimitedError as exc:
        raise RateLimited(exc.retry_after, "%s asked to wait" % what) from None
    except ApiError as exc:
        raise UpstreamBroken("%s refused the request (HTTP %d)" % (what, exc.status)) from None
    except OrchestrationError as exc:
        raise UpstreamBroken("%s: %s" % (what, type(exc).__name__)) from None


class JobCounter(Connector):
    """Jobs opened and finished per day."""

    what = "the platform"
    created_key: str
    completed_key: str
    _client: Any

    def _jobs(self) -> Iterable[dict[str, Any]]:
        raise NotImplementedError

    def _days(self, job: dict[str, Any]) -> tuple[date | None, date | None]:
        """(the day the job was opened, the day it was finished), None where there is none."""
        raise NotImplementedError

    async def aclose(self) -> None:
        await outside.run(self.what, self._client.close)

    def _count(self, start: date, end: date) -> tuple[dict[date, int], dict[date, int]]:
        opened: dict[date, int] = {}
        done: dict[date, int] = {}
        for seen, job in enumerate(self._jobs()):
            if seen >= MAX_JOBS:
                raise ApiError(0, ["more than %d jobs: the scan is bounded" % MAX_JOBS])
            created, completed = self._days(job)
            if created is not None and start <= created < end:
                opened[created] = opened.get(created, 0) + 1
            if completed is not None and start <= completed < end:
                done[completed] = done.get(completed, 0) + 1
        return opened, done

    async def fetch(self, *, window_start: date, window_end: date, cursor: str | None = None) -> AsyncIterator[FetchResult]:
        if window_end <= window_start:
            raise ValueError("the window must hold at least one day")
        if cursor:
            raise ValueError("this connector issues no cursor, so none can be resumed")
        opened, done = await call(self.what, self._count, window_start, window_end)
        points: list[CanonicalPoint] = []
        day = window_start
        while day < window_end:
            raw = {"source": "jobs"}
            points += [CanonicalPoint(self.created_key, day, opened.get(day, 0), None, raw), CanonicalPoint(self.completed_key, day, done.get(day, 0), None, raw)]
            day += timedelta(days=1)
        yield FetchResult(points=points, cursor=None, api_calls=1)
