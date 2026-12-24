"""The three jobs that change the store: load the bulk file, apply the change feed, check websites."""
from __future__ import annotations

import hashlib
import logging
import time
from collections import Counter
from collections.abc import Iterable, Iterator
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx

from norway_leads import records, source
from norway_leads.store import Store
from norway_leads.websites import Checker

log = logging.getLogger("norway_leads")

INACTIVE = frozenset(reason for _, reason in records.INACTIVE_SIGNS)
REMOVAL_EVENTS = frozenset({"Sletting", "Fjernet"})


def collect(store: Store, entities: Iterable[dict[str, Any]], *, checked: str | None = None, produced: str = "",
            force: bool = False) -> dict[str, Any]:
    """Rebuilds the store from every entity in the bulk file. The old records stay when the source fails part way, and when the new
    file would leave less than half as many records (a short file), unless `force`."""
    checked = checked or date.today().isoformat()
    started = time.monotonic()
    before = store.db.execute("SELECT count(*) FROM records").fetchone()[0]
    read = kept = unreadable = 0
    dropped: Counter = Counter()

    def leads() -> Iterator[dict[str, Any]]:
        nonlocal read, kept, unreadable
        for entity in entities:
            read += 1
            record, reason = records.build_record(entity, checked=checked, source="bulk")
            if record is None:
                dropped[reason] += 1
                continue
            kept += 1
            unreadable += record["unreadable_phones"]
            yield record
        if not read:
            raise source.SourceError("the bulk file holds no entities")
        if kept < before / 2 and not force:
            raise source.SourceError(f"the new file gives {kept} records where the store holds {before}; kept the old ones (--force to replace)")

    repeated = store.replace_all(leads())
    stats = {
        "read": read,
        "repeated_org_numbers": repeated,
        "inactive": {reason: count for reason, count in sorted(dropped.items()) if reason in INACTIVE},
        "not_listed": {reason: count for reason, count in sorted(dropped.items()) if reason not in INACTIVE},
        "unreadable_phones": unreadable,
    }
    # The change feed starts a day before the file was made: applying a change twice gives the same record.
    made = datetime.fromisoformat(produced) if produced else datetime.now(timezone.utc) - timedelta(days=1)
    since = (made.astimezone(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    with store.db:
        store.put("ingest", stats)
        store.put("feed", {"since": since, "last_id": None})
        store.put("updates_since_load", None)
    store.run_dedupe()
    _timing(store, "collect", time.monotonic() - started)
    return stats


def update(store: Store, http: httpx.Client, *, checked: str | None = None, **retry: Any) -> dict[str, int]:
    """Applies every change since the last run. The feed position moves in the same transaction as the changes, so a run that fails
    is simply run again."""
    checked = checked or date.today().isoformat()
    started = time.monotonic()
    feed = store.get("feed")
    if not feed:
        raise source.SourceError("the store is empty; run `collect` first")
    latest: dict[str, str] = {}
    last_id = feed["last_id"]
    events = 0
    for event in source.iter_updates(http, after_id=feed["last_id"], since=feed["since"], **retry):
        events += 1
        latest[event["organisasjonsnummer"]] = event["endringstype"]
        last_id = max(last_id or 0, event["oppdateringsid"])

    removed = {org for org, kind in latest.items() if kind in REMOVAL_EVENTS}
    entities, gone = source.fetch_entities(http, sorted(set(latest) - removed), **retry)
    removed.update(gone)
    counts: Counter = Counter(events=events, businesses=len(latest))
    with store.db:
        for org_number in removed:
            counts["removed"] += store.delete(org_number)
        for entity in entities:
            record, _ = records.build_record(entity, checked=checked, source="update")
            if record is None:
                counts["removed"] += store.delete(entity["organisasjonsnummer"])
            else:
                store.upsert(record)
                counts["added_or_changed"] += 1
        store.put("feed", {"since": feed["since"], "last_id": last_id})
        summary = {key: counts[key] for key in ("events", "businesses", "added_or_changed", "removed")}
        total = store.get("updates_since_load") or {}
        total = {key: total.get(key, 0) + value for key, value in {"runs": 1, **summary}.items()}
        store.put("updates_since_load", {**total, "last_date": checked})
    store.run_dedupe()
    _timing(store, "update", time.monotonic() - started)
    return summary


def website_sample(store: Store, limit: int, seed: int) -> list[Any]:
    """A fixed random sample of records the register gives no website: the same seed gives the same records, so a stopped run resumes."""
    rows = store.rows("duplicate_of = '' AND website_status != 'registered'").fetchall()
    rows.sort(key=lambda row: hashlib.sha256(f"{seed}:{row['org_number']}".encode()).digest())
    return rows[:limit]


def check_websites(store: Store, checker: Checker, *, limit: int = 200, seed: int = 1, max_seconds: float | None = None) -> dict[str, int]:
    started = time.monotonic()
    todo = [row for row in website_sample(store, limit, seed) if row["website_status"] == "not checked"]
    counts: Counter = Counter()
    for number, row in enumerate(todo, 1):
        if max_seconds is not None and time.monotonic() - started >= max_seconds:
            break
        try:
            result = checker.check(row["org_number"], row["name"], row["email"])
        except Exception:
            # One strange site must not end the run; the record stays "not checked" for the next one.
            log.exception("website check failed for record %d of the sample", number)
            counts["errors"] += 1
            continue
        evidence = f"{result.evidence} (guessed from {result.found_from})" if result.status == "verified" else result.evidence
        store.set_website(row["org_number"], result.website, result.status, evidence)
        counts[result.status] += 1
        counts["done"] += 1
    _timing(store, "website_check", time.monotonic() - started, add=True)
    return {"done": counts["done"], "left": len(todo) - counts["done"], "verified": counts["verified"],
            "unverified": counts["unverified"], "not found": counts["not found"], "errors": counts["errors"]}


def _timing(store: Store, job: str, seconds: float, *, add: bool = False) -> None:
    timings = store.get("seconds", {})
    timings[job] = round(seconds + (timings.get(job, 0) if add else 0), 1)
    with store.db:
        store.put("seconds", timings)


def note_download(store: Store, seconds: float, size: int) -> None:
    _timing(store, "download", seconds)
    with store.db:
        store.put("bulk_file_bytes", size)


def produced_marker(bulk: Path) -> Path:
    return bulk.with_name(bulk.name + ".produced")
