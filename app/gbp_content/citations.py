"""Directory citations checked against the one true name, address and phone of a business.

The rows come from a tracker the team keeps (directory, name, address, phone, status); nothing here logs into a directory or submits a listing.
"""
from __future__ import annotations

import re
from collections import Counter

#: A submission moves through these; anything else in a tracker row is reported.
STATUSES = ("to_submit", "submitted", "live", "rejected")

_SHORT = {"street": "st", "road": "rd", "avenue": "ave", "suite": "ste", "drive": "dr", "boulevard": "blvd", "lane": "ln", "north": "n", "south": "s",
          "east": "e", "west": "w"}


def _words(text: str) -> str:
    return " ".join(_SHORT.get(w, w) for w in re.findall(r"[a-z0-9]+", str(text).casefold()))


def _digits(text: str) -> str:
    """The last nine digits, so a country code or a leading zero is not a mismatch."""
    return re.sub(r"\D", "", str(text))[-9:]


def citation_problems(master: dict, rows: list[dict]) -> list[str]:
    """One line per thing to fix, in row order, then the duplicates. An empty list means every row agrees with the master record."""
    problems = []
    for row in rows:
        where = str(row.get("directory") or "unnamed directory")
        if row.get("status") not in STATUSES:
            problems.append("%s: unknown status %r" % (where, row.get("status")))
        if row.get("status") != "live":
            continue  # only a live listing shows anything to customers
        for field, same in (("name", _words), ("address", _words), ("phone", _digits)):
            if same(row.get(field, "")) != same(master[field]):
                problems.append("%s: %s differs" % (where, field))
    seen = Counter(_words(row.get("directory", "")) for row in rows if row.get("status") == "live")
    problems.extend("%s: listed %d times" % (name, count) for name, count in sorted(seen.items()) if count > 1)
    return problems


def status_counts(rows: list[dict]) -> dict[str, int]:
    """How many citations sit at each status."""
    counted = Counter(row.get("status") for row in rows)
    return {status: counted.get(status, 0) for status in STATUSES}
