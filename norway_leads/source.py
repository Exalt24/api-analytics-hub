"""Reads Enhetsregisteret: the nightly bulk file, the change feed and single entities, with retry and backoff.

Documentation: https://data.brreg.no/enhetsregisteret/api/dokumentasjon/no/index.html. The data is open under NLOD 2.0 and needs no key.
"""
from __future__ import annotations

import gzip
import json
import logging
import time
from collections.abc import Callable, Iterator
from datetime import timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import IO, Any

import httpx

from norway_leads import USER_AGENT

BASE = "https://data.brreg.no/enhetsregisteret/api"
BULK_URL = BASE + "/enheter/lastned"
UPDATES_URL = BASE + "/oppdateringer/enheter"
ENTITIES_URL = BASE + "/enheter"
BULK_ACCEPT = "application/vnd.brreg.enhetsregisteret.enhet.v2+gzip;charset=UTF-8"
UPDATES_ACCEPT = "application/vnd.brreg.enhetsregisteret.oppdatering.enhet.v1+json"
ENTITY_ACCEPT = "application/vnd.brreg.enhetsregisteret.enhet.v2+json"
UPDATE_PAGE = 10_000
ENTITY_BATCH = 100
GONE = (404, 410)

log = logging.getLogger("norway_leads")


class SourceError(RuntimeError):
    """The register could not be read, after every retry."""


def client() -> httpx.Client:
    return httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=httpx.Timeout(60.0, connect=15.0), follow_redirects=True)


def with_retry(action: Callable[[], Any], what: str, *, attempts: int = 5, base_delay: float = 2.0,
               sleep: Callable[[float], None] = time.sleep) -> Any:
    """Runs `action`, again after a doubling pause on a network fault, a 429 or a 5xx. Another 4xx is not retried: asking again cannot fix it."""
    for attempt in range(1, attempts + 1):
        wait = base_delay * 2 ** (attempt - 1)
        try:
            return action()
        except httpx.HTTPStatusError as error:
            status = error.response.status_code
            if status != 429 and status < 500:
                raise SourceError(f"{what}: HTTP {status}") from error
            reason = f"HTTP {status}"
            retry_after = error.response.headers.get("retry-after", "")
            if retry_after.isdigit():
                wait = max(wait, min(int(retry_after), 300))
        except (httpx.TransportError, OSError, EOFError, json.JSONDecodeError) as error:
            reason = f"{type(error).__name__}: {error}"
        if attempt == attempts:
            raise SourceError(f"{what}: {reason} after {attempts} attempts")
        log.warning("%s failed (%s), attempt %d of %d, waiting %.0f s", what, reason, attempt, attempts, wait)
        sleep(wait)
    raise SourceError(f"{what}: no attempt was made")


def get_json(http: httpx.Client, url: str, *, params: dict[str, Any] | None = None, accept: str = ENTITY_ACCEPT, **retry: Any) -> Any:
    def once() -> Any:
        response = http.get(url, params=params, headers={"Accept": accept})
        response.raise_for_status()
        return response.json()

    return with_retry(once, url, **retry)


def _production_time(header: str | None) -> str:
    """The file's `last-modified` as ISO 8601 UTC, or "" when it cannot be read. The live server writes it as
    `Thu Dec 24 04:27:56 CET 2026`, not as an HTTP date; its zone name is dropped and read as UTC, at most two hours late, which the one
    day overlap on the change feed covers."""
    try:
        made = parsedate_to_datetime(header or "")
    except (TypeError, ValueError):
        return ""
    return made.replace(tzinfo=made.tzinfo or timezone.utc).isoformat()


def download_bulk(http: httpx.Client, destination: Path, **retry: Any) -> str:
    """Downloads the bulk file to `destination`, replacing it only once the new file is complete. Returns the file's production time (ISO 8601)."""
    part = destination.with_name(destination.name + ".part")
    destination.parent.mkdir(parents=True, exist_ok=True)

    def once() -> str:
        with http.stream("GET", BULK_URL, headers={"Accept": BULK_ACCEPT}) as response:
            response.raise_for_status()
            with part.open("wb") as handle:
                for block in response.iter_raw(1 << 20):
                    handle.write(block)
            expected = response.headers.get("content-length")
            if expected and part.stat().st_size != int(expected):
                raise EOFError(f"{part.stat().st_size} of {expected} bytes arrived")
            modified = response.headers.get("last-modified")
        return _production_time(modified)

    produced = with_retry(once, "bulk download", **retry)
    part.replace(destination)
    return produced


def iter_json_array(handle: IO[str], block: int = 1 << 20) -> Iterator[dict[str, Any]]:
    """The objects of one large JSON array, one at a time. A file that stops before the closing bracket raises, so half a file never looks whole."""
    decoder = json.JSONDecoder()
    buffer = handle.read(block).lstrip("﻿ \t\r\n")
    if not buffer.startswith("["):
        raise SourceError("the bulk file is not a JSON array")
    position = 1
    while True:
        while position < len(buffer) and buffer[position] in " \t\r\n,":
            position += 1
        if position < len(buffer):
            if buffer[position] == "]":
                return
            try:
                item, position_after = decoder.raw_decode(buffer, position)
            except json.JSONDecodeError:
                pass
            else:
                if not isinstance(item, dict):
                    raise SourceError("the bulk file holds something that is not an object")
                position = position_after
                yield item
                continue
        more = handle.read(block)
        if not more:
            raise SourceError("the bulk file ends before the array does (truncated or damaged)")
        buffer, position = buffer[position:] + more, 0


def iter_bulk(path: Path) -> Iterator[dict[str, Any]]:
    try:
        with gzip.open(path, "rt", encoding="utf-8") as handle:
            yield from iter_json_array(handle)
    except (OSError, EOFError, UnicodeDecodeError) as error:
        raise SourceError(f"cannot read {path.name}: {error}") from error


def iter_updates(http: httpx.Client, *, after_id: int | None = None, since: str | None = None, page: int = UPDATE_PAGE,
                 **retry: Any) -> Iterator[dict[str, Any]]:
    """Change events in order. Starts after `after_id`, or at the time `since` when there is no id yet. Moves on by id, never by page number."""
    if after_id is None and not since:
        raise SourceError("the change feed needs a starting id or time; run `collect` first")
    params: dict[str, Any] = {"size": page}
    if after_id is None:
        params["dato"] = since
    else:
        params["oppdateringsid"] = after_id + 1
    last = after_id or 0
    while True:
        body = get_json(http, UPDATES_URL, params=params, accept=UPDATES_ACCEPT, **retry)
        events = body.get("_embedded", {}).get("oppdaterteEnheter", [])
        fresh = [event for event in events if event["oppdateringsid"] > last]
        yield from fresh
        if len(events) < page or not fresh:
            return
        last = fresh[-1]["oppdateringsid"]
        params = {"size": page, "oppdateringsid": last + 1}


def fetch_entities(http: httpx.Client, org_numbers: list[str], **retry: Any) -> tuple[list[dict[str, Any]], list[str]]:
    """(current entities, org numbers the register no longer serves). Asks in batches; one missing from a batch is asked for on its own
    before it counts as gone, so a short answer never deletes a record."""
    found: list[dict[str, Any]] = []
    gone: list[str] = []
    for start in range(0, len(org_numbers), ENTITY_BATCH):
        batch = org_numbers[start:start + ENTITY_BATCH]
        body = get_json(http, ENTITIES_URL, params={"organisasjonsnummer": ",".join(batch), "size": len(batch)}, **retry)
        entities = body.get("_embedded", {}).get("enheter", [])
        found.extend(entities)
        answered = {entity["organisasjonsnummer"] for entity in entities}
        for org_number in batch:
            if org_number in answered:
                continue

            def once(number: str = org_number) -> dict[str, Any] | None:
                response = http.get(f"{ENTITIES_URL}/{number}", headers={"Accept": ENTITY_ACCEPT})
                if response.status_code in GONE:
                    return None
                response.raise_for_status()
                return response.json()

            entity = with_retry(once, f"entity {org_number}", **retry)
            if entity is None:
                gone.append(org_number)
            else:
                found.append(entity)
    return found, gone
