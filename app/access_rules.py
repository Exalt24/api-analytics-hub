"""What one access key may do beyond its role, decided by app/abac.py: an end date, no file downloads, and reports only from a month on.

The role answers "what kind of person is this". These answer the cases a role cannot: an accountant who needs figures from this year only, a
contractor whose key ends with the month, a screen on a wall that shows numbers and hands out no files.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

from fastapi import HTTPException, status

from app.abac import Condition, Decision, Policy, decide

#: Stand-ins for "no limit". Every attribute a rule reads always has a value, because a missing one counts against a deny.
NEVER = "9999-12-31"
ALL_MONTHS = "0000-00"

USE = "key.use"
READ_REPORT = "report.read"
DOWNLOAD_REPORT = "report.download"
DOWNLOAD_FILE = "file.download"

POLICIES = (
    Policy("any key of the account", "allow", frozenset({USE, READ_REPORT, DOWNLOAD_REPORT, DOWNLOAD_FILE})),
    Policy("the key's last day has passed", "deny", frozenset({USE}),
           (Condition("environment.today", "gte", "subject.stops_on", ref=True), Condition("environment.today", "ne", "subject.stops_on", ref=True))),
    Policy("downloads are off for this key", "deny", frozenset({DOWNLOAD_REPORT, DOWNLOAD_FILE}), (Condition("subject.downloads", "eq", False),)),
    Policy("this key sees reports from a later month", "deny", frozenset({READ_REPORT, DOWNLOAD_REPORT}),
           (Condition("resource.month", "lte", "subject.reports_from", ref=True), Condition("resource.month", "ne", "subject.reports_from", ref=True))),
)


def known_zone(name: str | None) -> str | None:
    """The time zone name when this server knows it, else None, which is UTC."""
    if not name:
        return None
    try:
        ZoneInfo(name)
    except (KeyError, ValueError, OSError):
        return None
    return name


def today_in(zone: str | None) -> date:
    """The date it is now where a key's last day was chosen."""
    name = known_zone(zone)
    return datetime.now(ZoneInfo(name) if name else timezone.utc).date()


def check(principal, action: str, today: date | None = None, **resource) -> Decision:
    subject = {"tenant_id": principal.tenant_id, "stops_on": principal.stops_on or NEVER, "downloads": principal.downloads,
               "reports_from": principal.reports_from or ALL_MONTHS}
    return decide(POLICIES, action, subject, {"tenant_id": principal.tenant_id, **resource}, {"today": (today or today_in(getattr(principal, "stops_zone", None))).isoformat()})


def first_day(principal) -> date | None:
    """The first day a key may see figures of, or None for a key with no such limit. A route that answers figures by date leaves out everything before it."""
    return date.fromisoformat(principal.reports_from + "-01") if principal.reports_from else None


def wider(principal, stops_on: date | None, downloads: bool, reports_from: str | None) -> str | None:
    """Why a key with these limits would do more than the key making it, or None. A new key is never wider than its maker."""
    if principal.stops_on and (stops_on is None or stops_on.isoformat() > principal.stops_on):
        return "Your key stops working after %s, so a key it makes needs a last day no later than that." % principal.stops_on
    if not principal.downloads and downloads:
        return "Downloads are off for your key, so tick No file downloads for a key it makes."
    if principal.reports_from and (reports_from is None or reports_from < principal.reports_from):
        return "Your key sees reports from %s, so a key it makes needs that month or a later one." % principal.reports_from
    return None


def require(principal, action: str, **resource) -> None:
    """403 with the rule's own name when a key's limit refuses the action."""
    decision = check(principal, action, **resource)
    if not decision.allowed:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=decision.reason.removeprefix("denied by ").capitalize() + ".")
