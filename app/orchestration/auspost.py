"""Australia Post clients: domestic parcel price (Postage Assessment Calculator, "PAC") and parcel tracking (Shipping and Tracking "Track Items").

Written from the pages saved in docs/vendor-contract/auspost/ (read 2026-12-22).

  * PAC: GET under https://digitalapi.auspost.com.au/postage/..., the key in an `auth-key` header. `.../parcel/domestic/service.json` lists the services for a parcel with a price each,
    `.../parcel/domestic/calculate.json` prices one `service_code`. Sizes are in centimetres, weight in kilograms, money arrives as a decimal STRING ("15.05") and is kept here as integer cents.
  * Track Items: GET /shipping/v1/track?tracking_ids=a,b with HTTP Basic auth and an `account-number` header. "The request must contain 10 or less AP article ids", so a longer list is
    chunked. A 200 can still carry an error for one id, so every id comes back as its own result. "10 per minute", and past it a 429 whose body uses `error_code` and `error_name`; the page
    names no Retry-After, so a 429 without one waits `window` (60 seconds) and the retries are bounded.

The pages do not give the status or body for a wrong key, or a PAC error body: 401 and 403 are read as AuthError, any other non 2xx as ApiError.
A reply that is not the documented shape raises MalformedReply, so a sign in page or a cut off body is never read as "no services" or "no events".
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any, Callable, Iterable

import httpx

from . import http
from .errors import ApiError, OrchestrationError

BASE_URL = "https://digitalapi.auspost.com.au"
#: "The request must contain 10 or less AP article ids, consignment ids, or barcode ids." (error 51101)
MAX_TRACKING_IDS = 10


class MalformedReply(OrchestrationError):
    """A 2xx answer that is not the documented shape."""


@dataclass(frozen=True)
class Parcel:
    from_postcode: str
    to_postcode: str
    length_cm: float
    width_cm: float
    height_cm: float
    weight_kg: float

    def params(self) -> dict[str, str]:
        for name, code in (("from_postcode", self.from_postcode), ("to_postcode", self.to_postcode)):
            if not (isinstance(code, str) and len(code) == 4 and code.isascii() and code.isdigit()):
                raise ValueError("%s must be a 4 digit Australian postcode as text, got %r" % (name, code))
        sizes = {"length": self.length_cm, "width": self.width_cm, "height": self.height_cm, "weight": self.weight_kg}
        for name, value in sizes.items():
            if not 0 < value < float("inf"):
                raise ValueError("%s must be a positive number, got %r" % (name, value))
        return {"from_postcode": self.from_postcode, "to_postcode": self.to_postcode, **{k: "%g" % v for k, v in sizes.items()}}


@dataclass(frozen=True)
class Service:
    code: str
    name: str
    price_cents: int


@dataclass(frozen=True)
class Quote:
    service: str
    total_cents: int
    delivery_time: str | None


@dataclass(frozen=True)
class Event:
    description: str
    date: str
    location: str | None


@dataclass
class TrackResult:
    tracking_id: str
    status: str | None = None
    events: list[Event] = field(default_factory=list)
    #: (code, name) pairs Australia Post returned for this one id, for example ("ESB-10001", "Invalid tracking ID").
    errors: list[tuple[str, str]] = field(default_factory=list)


def cents(value: Any) -> int:
    """A price string to integer cents. Refuses anything that is not a whole number of cents, zero or more."""
    try:
        amount = Decimal(value) * 100 if isinstance(value, str) else None
    except InvalidOperation:
        amount = None
    if amount is None or not amount.is_finite() or amount < 0 or amount != amount.to_integral_value():
        raise MalformedReply("not a price: %r" % (value,))
    return int(amount)


def _many(value: Any) -> list[Any]:
    """The documented examples write a single child as an object and several as a list."""
    return value if isinstance(value, list) else [value]


def _dicts(value: Any, what: str) -> list[dict[str, Any]]:
    if not isinstance(value, list) or not all(isinstance(v, dict) for v in value):
        raise MalformedReply("%s is not a list of objects" % what)
    return value


def _json(response: httpx.Response, key: str) -> Any:
    try:
        body = response.json()
    except ValueError as exc:
        raise MalformedReply("the answer is not JSON: %r" % response.text[:80]) from exc
    if not isinstance(body, dict) or key not in body:
        raise MalformedReply("the answer has no %r" % key)
    return body[key]


class PostageClient:
    def __init__(self, api_key: str, *, base_url: str = BASE_URL, client: httpx.Client | None = None, sleep: Callable[[float], None] = time.sleep):
        self._headers = {"auth-key": api_key}
        self._base = base_url.rstrip("/")
        self._client = client or httpx.Client(timeout=20.0)
        self._sleep = sleep

    def _get(self, resource: str, params: dict[str, str]) -> httpx.Response:
        return http.send(self._client, "GET", "%s/postage/parcel/domestic/%s.json" % (self._base, resource), params=params, headers=self._headers, sleep=self._sleep)

    def services(self, parcel: Parcel) -> list[Service]:
        holder = _json(self._get("service", parcel.params()), "services")
        if not isinstance(holder, dict) or "service" not in holder:
            raise MalformedReply("services has no 'service'")
        out = []
        for entry in _dicts(_many(holder["service"]), "service"):
            if not isinstance(entry.get("code"), str) or not isinstance(entry.get("name"), str):
                raise MalformedReply("a service has no code or name")
            out.append(Service(entry["code"], entry["name"], cents(entry.get("price"))))
        return out

    def calculate(self, parcel: Parcel, service_code: str) -> Quote:
        if not service_code:
            raise ValueError("service_code is required")
        result = _json(self._get("calculate", {**parcel.params(), "service_code": service_code}), "postage_result")
        if not isinstance(result, dict) or not isinstance(result.get("service"), str):
            raise MalformedReply("postage_result has no service")
        return Quote(result["service"], cents(result.get("total_cost")), result.get("delivery_time"))


class TrackingClient:
    def __init__(self, api_key: str, password: str, account_number: str, *, base_url: str = BASE_URL, client: httpx.Client | None = None,
                 sleep: Callable[[float], None] = time.sleep, window: float = 60.0, max_retries: int = 2):
        self._auth = (api_key, password)
        self._headers = {"account-number": account_number}
        self._base = base_url.rstrip("/")
        self._client = client or httpx.Client(timeout=20.0)
        self._sleep = sleep
        self._window = window
        self._max_retries = max_retries

    def track(self, tracking_ids: Iterable[str]) -> list[TrackResult]:
        """One result per distinct id, in the order given. An id the answer leaves out comes back with a NOT_RETURNED error."""
        ids = list(dict.fromkeys(i.strip() for i in tracking_ids if i and i.strip()))
        for one in ids:
            if "," in one:
                raise ValueError("a tracking id cannot hold a comma: %r" % one)
        found: dict[str, TrackResult] = {}
        for start in range(0, len(ids), MAX_TRACKING_IDS):
            response = http.send(self._client, "GET", self._base + "/shipping/v1/track", params={"tracking_ids": ",".join(ids[start:start + MAX_TRACKING_IDS])},
                                 auth=self._auth, headers=self._headers, sleep=self._sleep, default_wait=self._window, max_wait=self._window, max_retries=self._max_retries)
            for entry in _dicts(_json(response, "tracking_results"), "tracking_results"):
                result = _result(entry)
                found[result.tracking_id] = result
        return [found.get(i) or TrackResult(i, errors=[("NOT_RETURNED", "the answer had no entry for this id")]) for i in ids]


def _result(entry: dict[str, Any]) -> TrackResult:
    tracking_id = entry.get("tracking_id")
    if not isinstance(tracking_id, str):
        raise MalformedReply("a tracking result has no tracking_id")
    errors = [(str(e.get("code", "")), str(e.get("name", ""))) for e in _dicts(entry.get("errors", []), "errors")]
    # The page shows three layouts: events on `consignment` (StarTrack), on `trackable_items[]`, and on `trackable_items[].items[]`. The consignment wins when it is there.
    holders = [entry["consignment"]] if isinstance(entry.get("consignment"), dict) else []
    if not holders:
        for item in _dicts(entry.get("trackable_items", []), "trackable_items"):
            holders.extend(_dicts(item["items"], "items") if "items" in item else [item])
    status = entry.get("status") or next((h["status"] for h in holders if h.get("status")), None)
    events = []
    for holder in holders:
        for event in _dicts(holder.get("events", []), "events"):
            if not isinstance(event.get("description"), str) or not isinstance(event.get("date"), str):
                raise MalformedReply("an event has no description or date")
            events.append(Event(event["description"], event["date"], event.get("location") or None))
    if not errors and status is None and not events:
        raise MalformedReply("the result for %s has no status, events or errors" % tracking_id)
    return TrackResult(tracking_id, status, events, errors)


__all__ = ["ApiError", "BASE_URL", "Event", "MalformedReply", "Parcel", "PostageClient", "Quote", "Service", "TrackResult", "TrackingClient", "cents"]
