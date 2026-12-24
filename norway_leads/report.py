"""Counts and CSV files. The counts hold no personal data; the CSV files do, and stay under the data directory."""
from __future__ import annotations

import csv
from collections import Counter
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from norway_leads.store import Store

EXPORT_COLUMNS = (
    "name", "org_number", "trade", "mentioned", "industry_code", "industry", "services", "municipality", "mobile", "other_phone", "email", "website",
    "website_status", "website_evidence", "source_link", "lookup_link", "accounts_year", "employees", "has_employees", "vat_registered",
    "date_checked", "conflict",
)


def _safe(value: Any) -> Any:
    """A company name starting with = + - or @ would run as a formula when the CSV is opened in a spreadsheet."""
    if isinstance(value, str) and value.startswith(("=", "+", "-", "@", "\t", "\r")):
        return "'" + value
    return value


def write_csv(path: Path, rows: Iterable[Mapping[str, Any]]) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(path.name + ".part")
    count = 0
    with part.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(EXPORT_COLUMNS)
        for row in rows:
            writer.writerow([_safe(row[column]) for column in EXPORT_COLUMNS])
            count += 1
    part.replace(path)
    return count


def export(store: Store, directory: Path) -> dict[str, int]:
    """One CSV per list, duplicates left out, records with a mobile first."""
    written = {}
    for letter in ("A", "B"):
        rows = store.rows("list = ? AND duplicate_of = '' ORDER BY mobile = '', email = '', municipality, name, org_number", (letter,))
        written[f"list_{letter.lower()}.csv"] = write_csv(directory / f"list_{letter.lower()}.csv", rows)
    return written


def build_report(store: Store) -> dict[str, Any]:
    lists: dict[str, Counter] = {"A": Counter(), "B": Counter()}
    by_source: Counter = Counter()
    by_industry: Counter = Counter()
    by_municipality: Counter = Counter()
    by_trade: Counter = Counter()
    by_mention: Counter = Counter()
    duplicates: Counter = Counter()
    websites: Counter = Counter()
    verified_how: Counter = Counter()
    conflicts = 0
    for row in store.rows():
        if row["duplicate_of"]:
            duplicates[row["duplicate_reason"]] += 1
            continue
        tally = lists[row["list"]]
        mobile, email = bool(row["mobile"]), bool(row["email"])
        tally.update(records=1, with_mobile=mobile, with_email=email, with_mobile_and_email=mobile and email,
                     landline_or_other_only=bool(row["other_phone"]) and not mobile,
                     no_phone_and_no_email=not (row["phones"] or email),
                     with_registered_website=row["website_status"] == "registered",
                     without_registered_website=row["website_status"] != "registered",
                     with_accounts_filed=row["accounts_year"] is not None, vat_registered=row["vat_registered"],
                     with_employees=row["has_employees"],
                     no_activity_evidence=row["accounts_year"] is None and not row["vat_registered"] and not row["has_employees"],
                     with_conflict=bool(row["conflict"]))
        conflicts += bool(row["conflict"])
        by_source[row["source"]] += 1
        by_industry[f"{row['industry_code']} {row['industry']}".strip() or "(no industry code)"] += 1
        by_municipality[row["municipality"] or "(none)"] += 1
        if row["list"] == "A":
            by_trade.update(row["trade"].split("; "))
            by_mention.update(filter(None, row["mentioned"].split("; ")))
        if row["website_status"] in ("verified", "unverified", "not found"):
            websites[row["website_status"]] += 1
            if row["website_status"] == "verified":
                verified_how[row["website_evidence"]] += 1      # the proof and where the guess came from, no address
    checked = sum(websites.values())
    ingest = store.get("ingest", {})
    return {
        "lists": {letter: dict(tally) for letter, tally in lists.items()},
        "duplicates_removed": {
            "org_number": ingest.get("repeated_org_numbers", 0),
            "phone_and_name": duplicates["phone_and_name"],
            "already_in_existing_records": duplicates["existing"],
        },
        "conflicts_flagged_and_kept": conflicts,
        "removed_as_inactive": ingest.get("inactive", {}),
        "not_listed": ingest.get("not_listed", {}),
        "register_entities_read": ingest.get("read", 0),
        "unreadable_phone_values": ingest.get("unreadable_phones", 0),
        "by_source": dict(by_source.most_common()),
        "by_trade": dict(by_trade.most_common()),
        "by_trade_named_in_own_text": dict(by_mention.most_common()),
        "by_industry": dict(by_industry.most_common()),
        "by_municipality": dict(by_municipality.most_common()),
        "website_check": {
            "checked": checked,
            **{status: websites[status] for status in ("verified", "unverified", "not found")},
            "verified_percent": round(100 * websites["verified"] / checked, 1) if checked else None,
            "verified_how": dict(verified_how.most_common()),
        },
        "updates_since_load": store.get("updates_since_load"),
    }
