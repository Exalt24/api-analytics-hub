"""What a listing is missing: its Business Information API location record, plus the calendar and the review queue.

It only reports. Nothing here writes to a listing, since a change to a name, an address or a category is a person's decision. Field names are from
https://developers.google.com/my-business/reference/businessinformation/rest/v1/accounts.locations (read 2026-12-25); it has not read a real listing.
"""
from __future__ import annotations

from datetime import date, timedelta

from .store import Store

#: A profile with no published post for this long is reported.
STALE_POST = timedelta(days=7)

_FIELDS = (
    ("no business name", lambda r: (r.get("title") or "").strip()),
    ("no primary category", lambda r: (r.get("categories") or {}).get("primaryCategory")),
    ("no business description", lambda r: ((r.get("profile") or {}).get("description") or "").strip()),
    ("no phone number", lambda r: (r.get("phoneNumbers") or {}).get("primaryPhone")),
    ("no website", lambda r: r.get("websiteUri")),
    ("no opening hours", lambda r: (r.get("regularHours") or {}).get("periods")),
    ("no services listed", lambda r: r.get("serviceItems")),
)


def listing_gaps(store: Store, business_key: str, location: dict, *, today: date) -> list[str]:
    """What to fix on one profile, in a fixed order. An empty list means nothing this check looks at is missing."""
    gaps = [label for label, present in _FIELDS if not present(location)]
    last = store.one("SELECT max(day) AS day FROM post WHERE business = ? AND status = 'published'", business_key)["day"]
    if last is None or today - date.fromisoformat(last) > STALE_POST:
        gaps.append("no post published in the last %d days" % STALE_POST.days)
    waiting = store.one("SELECT count(*) AS n FROM review WHERE business = ? AND status IN ('queued', 'escalated')", business_key)["n"]
    if waiting:
        gaps.append("reviews waiting for a reply: %d" % waiting)
    return gaps
