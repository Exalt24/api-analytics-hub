"""17TRACK's public list of carriers, read when somebody looks for a carrier's code and kept for a day.

A parcel whose carrier 17TRACK cannot tell needs that carrier's number. The list is published for its API users at the address below and is searched here, so the page
never loads three thousand entries and no copy of it is kept in this repository.

CONFIGURATION: TRACK17_CARRIERS_URL (optional), another address for the same list.
"""
from __future__ import annotations

import os
import time

import httpx

LIST_URL = "https://res.17track.net/asset/carrier/info/apicarrier.all.json"
KEPT_SECONDS = 24 * 3600
#: Set by tests, which answer for 17TRACK.
TRANSPORT: httpx.AsyncBaseTransport | None = None

_kept: tuple[float, list[dict]] | None = None


class Unreadable(RuntimeError):
    """The list could not be fetched, or what came back is not the list."""


async def _listed() -> list[dict]:
    global _kept
    if _kept is not None and time.monotonic() - _kept[0] < KEPT_SECONDS:
        return _kept[1]
    try:
        async with httpx.AsyncClient(timeout=20, transport=TRANSPORT) as client:
            answer = await client.get(os.environ.get("TRACK17_CARRIERS_URL") or LIST_URL)
            answer.raise_for_status()
            rows = answer.json()
        found = [{"code": int(row["key"]), "name": str(row["_name"]), "country": str(row.get("_country_iso") or "")} for row in rows if row.get("key") and row.get("_name")]
    except (httpx.HTTPError, ValueError, TypeError, AttributeError, KeyError) as exc:
        raise Unreadable(type(exc).__name__) from exc
    if not found:
        raise Unreadable("empty")
    _kept = (time.monotonic(), found)
    return found


async def search(find: str, limit: int = 8) -> tuple[list[dict], int]:
    """The carriers whose name holds every word typed, those that start with it first, and how many there are in all."""
    words = find.casefold().split()
    if not words:
        return [], 0
    matches = [c for c in await _listed() if all(word in c["name"].casefold() for word in words)]
    matches.sort(key=lambda c: (not c["name"].casefold().startswith(words[0]), len(c["name"]), c["name"]))
    return matches[:limit], len(matches)
