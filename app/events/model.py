# LIFESPAN: permanent (the event ingest rules: what a batch from the SDK must look like and what is refused)
"""What the event collector accepts, as pure functions: no database, no clock of its own, no network.

A batch is the JSON the browser SDK posts (sdk/src/hub-events.ts). Each event is checked on its own, so one bad event never costs the rest of the batch its place: the answer lists the
accepted events and, for each refused one, its index and a reason, and the SDK drops a refused event instead of retrying it for ever (a 4xx is a "never", a 5xx is a "later").

WHAT IS REFUSED, and why each is on the list:
  - an event time more than five minutes ahead of the server, or older than 30 days: a wrong clock would put a purchase in the wrong week of every report.
    A device whose clock is wrong is corrected first, by the gap between the batch's `sent_at` and now, so its visits and sales are kept
  - a property whose key looks like personal data (email, phone, password, card, ...): the SDK is for behaviour, and a form value that leaked into a property must not be stored
  - a page path with a query string or fragment: it is cut off, not refused, because a URL with a token in it is exactly what a developer forgets to strip
  - a batch over 64 KB or over 50 events, a name that is not snake_case, a value that is not a whole number of minor units

THE CHANNEL is worked out here, once, at ingest (classify_channel), so a report never re-derives it from raw utm text. The rules are the usual ones: a paid medium or an ad click id beats
everything, then email, then social, then search, then a referrer, then direct.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from app.api.unsavable import holds_unsavable

MAX_BODY_BYTES = 64 * 1024
MAX_EVENTS = 50
MAX_PROPS = 20
MAX_FUTURE = timedelta(minutes=5)
MAX_AGE = timedelta(days=30)

NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
EVENT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
ANON_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
CURRENCY_RE = re.compile(r"^[A-Z]{3}$")
PROP_KEY_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,39}$")

#: Keys that look like personal data. Matched on the lower-cased key with separators removed, so "E-mail", "user_email" and "phoneNumber" are all caught.
PII_WORDS = ("email", "phone", "password", "passwd", "passcode", "card", "cvv", "ssn", "iban", "address", "firstname", "lastname", "fullname", "birthdate", "dob", "token", "secret")

CLICK_IDS = ("gclid", "fbclid", "ttclid", "msclkid")
PAID_MEDIA = {"cpc", "ppc", "paid", "paidsearch", "paid_search", "paidsocial", "paid_social", "display", "cpm", "cpv", "retargeting", "affiliate"}
SOCIAL_HOSTS = ("facebook.", "instagram.", "t.co", "twitter.", "x.com", "linkedin.", "tiktok.", "reddit.", "pinterest.", "youtube.", "lnkd.in", "fb.me")
SEARCH_HOSTS = ("google.", "bing.", "duckduckgo.", "yahoo.", "ecosia.", "baidu.", "yandex.", "brave.")
CHANNELS = ("paid_search", "paid_social", "email", "organic_social", "organic_search", "referral", "direct", "other")


@dataclass(frozen=True)
class Event:
    event_id: str
    name: str
    anonymous_id: str
    user_id: str | None
    occurred_at: datetime
    page_path: str | None
    channel: str
    source: str | None
    medium: str | None
    campaign: str | None
    click_id_kind: str | None
    click_id: str | None
    value_minor: int | None
    currency: str | None
    props: dict[str, Any]


@dataclass
class BatchResult:
    accepted: list[Event] = field(default_factory=list)
    rejected: list[dict[str, Any]] = field(default_factory=list)


class BatchRefused(ValueError):
    """The whole body is unusable (too big, not JSON, no key, no batch): a 400, nothing is read."""


def is_pii_key(key: str) -> bool:
    flat = re.sub(r"[^a-z0-9]", "", key.lower())
    return any(word in flat for word in PII_WORDS)


def classify_channel(source: str | None, medium: str | None, click_id_kind: str | None, referrer_host: str | None) -> str:
    """The channel an event's touch belongs to. Order matters and is the whole rule: an ad click id or a paid medium first, then email, then social, then search, then a referrer."""
    medium_l = (medium or "").strip().lower()
    source_l = (source or "").strip().lower()
    host = (referrer_host or "").strip().lower()
    if click_id_kind in ("gclid", "msclkid"):
        return "paid_search"
    if click_id_kind in ("fbclid", "ttclid"):
        return "paid_social"
    if medium_l in PAID_MEDIA:
        if any(s in source_l for s in ("facebook", "instagram", "tiktok", "linkedin", "twitter", "reddit", "pinterest", "meta", "snap")) or "social" in medium_l:
            return "paid_social"
        return "paid_search" if medium_l in ("cpc", "ppc", "paid", "paidsearch", "paid_search") else "other"
    if medium_l in ("email", "e-mail", "newsletter") or source_l in ("email", "newsletter"):
        return "email"
    if medium_l in ("social", "social-network", "social_media", "organic_social") or (not medium_l and any(source_l.startswith(s.rstrip(".")) for s in SOCIAL_HOSTS)):
        return "organic_social"
    if medium_l == "organic" or (not medium_l and any(source_l.startswith(s.rstrip(".")) for s in SEARCH_HOSTS)):
        return "organic_search"
    if medium_l == "referral":
        return "referral"
    if not (source_l or medium_l):
        if host:
            if any(h in host for h in SOCIAL_HOSTS):
                return "organic_social"
            if any(h in host for h in SEARCH_HOSTS):
                return "organic_search"
            return "referral"
        return "direct"
    return "other"


def _text(value: Any, limit: int) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("a text field was not text")
    value = value.strip()
    if not value:
        return None
    return value[:limit]


def _clean_path(value: Any) -> str | None:
    path = _text(value, 2048)
    if path is None:
        return None
    path = path.split("#", 1)[0].split("?", 1)[0]
    if not path.startswith("/"):
        raise ValueError("page_path must start with /")
    return path[:512]


def _clock_gap(sent_at: Any, now: datetime) -> timedelta:
    """How far the sending device's clock is from ours, read from the time the batch says it was sent. Nothing when they agree."""
    try:
        gap = now - _parse_time(sent_at)
    except ValueError:
        return timedelta(0)
    return gap if abs(gap) > MAX_FUTURE else timedelta(0)


def _parse_time(value: Any) -> datetime:
    if not isinstance(value, str):
        raise ValueError("ts must be an ISO 8601 string")
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        when = datetime.fromisoformat(text)
    except ValueError:
        raise ValueError("ts is not an ISO 8601 time") from None
    if when.tzinfo is None:
        raise ValueError("ts has no time zone")
    try:
        return when.astimezone(timezone.utc)
    except OverflowError:
        raise ValueError("ts is not an ISO 8601 time") from None


def _props(value: Any) -> dict[str, Any]:
    """The properties, or a ValueError. Anything that is not a scalar is refused, not flattened: a nested object is how a whole form gets sent by mistake."""
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError("props must be an object")
    if len(value) > MAX_PROPS:
        raise ValueError("more than %d properties" % MAX_PROPS)
    kept: dict[str, Any] = {}
    for key, item in value.items():
        if isinstance(key, str) and is_pii_key(key):
            raise ValueError("property %r looks like personal data" % key)
        if not isinstance(key, str) or not PROP_KEY_RE.match(key):
            raise ValueError("property key %r is not a plain name" % (key,))
        if isinstance(item, bool) or item is None or isinstance(item, (int, float)):
            kept[key] = item
        elif isinstance(item, str):
            kept[key] = item[:200]
        else:
            raise ValueError("property %r is not a plain value" % key)
    return kept


def parse_event(raw: Any, *, now: datetime, clock_gap: timedelta = timedelta(0)) -> Event:
    """One event or a ValueError saying what is wrong with it."""
    if not isinstance(raw, dict):
        raise ValueError("an event must be an object")
    if holds_unsavable(raw):
        raise ValueError("holds a character that cannot be saved")
    event_id = raw.get("event_id")
    if not isinstance(event_id, str) or not EVENT_ID_RE.match(event_id):
        raise ValueError("event_id must be 16 to 64 letters, digits, - or _")
    name = raw.get("name")
    if not isinstance(name, str) or not NAME_RE.match(name):
        raise ValueError("name must be snake_case, at most 64 characters")
    anonymous_id = raw.get("anonymous_id")
    if not isinstance(anonymous_id, str) or not ANON_ID_RE.match(anonymous_id):
        raise ValueError("anonymous_id must be 8 to 64 letters, digits, - or _")
    user_id = _text(raw.get("user_id"), 128)
    try:
        occurred_at = _parse_time(raw.get("ts")) + clock_gap
    except OverflowError:
        raise ValueError("ts is not an ISO 8601 time") from None
    if occurred_at > now + MAX_FUTURE:
        raise ValueError("ts is more than five minutes ahead of the server")
    if occurred_at < now - MAX_AGE:
        raise ValueError("ts is older than 30 days")
    touch = raw.get("touch") or {}
    if not isinstance(touch, dict):
        raise ValueError("touch must be an object")
    source, medium, campaign = _text(touch.get("source"), 100), _text(touch.get("medium"), 100), _text(touch.get("campaign"), 200)
    click_kind, click_id = _text(touch.get("click_id_kind"), 20), _text(touch.get("click_id"), 200)
    if (click_kind is None) != (click_id is None):
        raise ValueError("click_id and click_id_kind go together")
    if click_kind is not None and click_kind not in CLICK_IDS:
        raise ValueError("click_id_kind must be one of %s" % ", ".join(CLICK_IDS))
    referrer_host = _text(touch.get("referrer_host"), 253)
    value_minor, currency = raw.get("value_minor"), raw.get("currency")
    if value_minor is not None:
        if isinstance(value_minor, bool) or not isinstance(value_minor, int) or value_minor < 0 or value_minor > 10**12:
            raise ValueError("value_minor must be a whole number of minor units, zero or more")
        if not isinstance(currency, str) or not CURRENCY_RE.match(currency):
            raise ValueError("a value needs a three letter currency in capitals")
    elif currency is not None:
        raise ValueError("a currency without a value")
    props = _props(raw.get("props"))
    return Event(event_id, name, anonymous_id, user_id, occurred_at, _clean_path(raw.get("page_path")),
                 classify_channel(source, medium, click_kind, referrer_host), source, medium, campaign, click_kind, click_id,
                 value_minor, currency, props)


def parse_body(body: bytes, *, now: datetime) -> tuple[str, BatchResult]:
    """The write key and the checked events of one posted body. Raises BatchRefused when nothing in it can be used."""
    if len(body) > MAX_BODY_BYTES:
        raise BatchRefused("the body is over %d bytes" % MAX_BODY_BYTES)
    try:
        doc = json.loads(body)
    except (ValueError, UnicodeDecodeError):
        raise BatchRefused("the body is not JSON") from None
    if not isinstance(doc, dict):
        raise BatchRefused("the body must be an object")
    key = doc.get("write_key")
    if not isinstance(key, str) or not key:
        raise BatchRefused("write_key is missing")
    if holds_unsavable(key):
        raise BatchRefused("write_key holds a character that cannot be saved")
    batch = doc.get("batch")
    if not isinstance(batch, list) or not batch:
        raise BatchRefused("batch must be a list with at least one event")
    if len(batch) > MAX_EVENTS:
        raise BatchRefused("a batch holds at most %d events" % MAX_EVENTS)
    result = BatchResult()
    seen: set[str] = set()
    clock_gap = _clock_gap(doc.get("sent_at"), now)
    for index, raw in enumerate(batch):
        try:
            event = parse_event(raw, now=now, clock_gap=clock_gap)
            if event.event_id in seen:
                raise ValueError("event_id repeated inside the batch")
            seen.add(event.event_id)
            result.accepted.append(event)
        except ValueError as exc:
            result.rejected.append({"index": index, "reason": str(exc)})
    return key, result
