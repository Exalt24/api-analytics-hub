"""A client for 17TRACK's tracking API (register a number, read its status) and a receiver for its status webhook.

Written from the page saved in docs/vendor-contract/17track/17track-api-doc.txt (read 2026-12-10). The page's examples post to `https://api.17track.net/track/v2.4/...`.

  * Authentication: the security key goes in the `17token` header. Every call is a POST with a JSON body that is a list of objects.
  * Answer: `{"code": 0, "data": {"accepted": [...], "rejected": [{"number", "error": {"code", "message"}}]}}`. A request can be 200 and still reject some numbers, so the client sorts every number
    into accepted, already registered, or rejected with a CLASS (see `classify`), and a top level `code` other than 0 is a failure of the whole call.
  * Register takes "40 numbers at most at a single time", so a longer list is chunked. A number sent twice is answered `-18019901 Tracking number {0} is already registered`: that is the vendor's own
    idempotency, so register is retried after a 5xx or a lost answer and an "already registered" rejection counts as success.
  * Limits: "The interface frequency limit is 3req/s, a 429 error code will be returned when exceeding the limit". The page names no Retry-After, so a 429 waits `default_wait` (1 second, which clears
    a 1 second window) and the retries are bounded.
  * Webhook: "If a 200 HTTP Status code is returned, the request was processed successfully. Any HTTP Status code other than 200 is considered as a failed push"; a failed push is retried 3 times
    (after 600, 1800 and 3600 seconds). The `sign` header is the SHA-256 hex of the raw body, then "/", then the security key.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Mapping

import httpx

from . import http
from .errors import ApiError, AuthError, NotYet, OrchestrationError, UnreadableAnswer
from .webhook import MAX_BODY, Reply

DEFAULT_BASE = "https://api.17track.net/track/v2.4"
MAX_REGISTER = 40

# Error classes. A caller decides from the class, never from the message text.
ALREADY = "already_registered"
INVALID = "invalid_number"
NEEDS_CARRIER = "needs_carrier"
NEEDS_EXTRA = "needs_extra_field"
QUOTA = "quota"
AUTH = "auth"
TRANSIENT = "transient"
OTHER = "other"
NOT_REGISTERED = -18019902
SAME_CARRIER = -18019803
NO_RESULT_YET = -18019808  # a carrier can be changed only after the last registration has a result

_CLASS = {
    -18019901: ALREADY,
    -18010011: INVALID, -18010012: INVALID, -18010013: INVALID, -18019910: INVALID, -18010015: INVALID,
    -18019903: NEEDS_CARRIER,
    -18010018: NEEDS_EXTRA, -18010019: NEEDS_EXTRA, -18010020: NEEDS_EXTRA, -18010022: NEEDS_EXTRA,
    -18019907: QUOTA, -18019908: QUOTA,
    -18010001: AUTH, -18010002: AUTH, -18010004: AUTH, -18010005: AUTH, -18019912: AUTH,
    -18010003: TRANSIENT, -18019815: TRANSIENT, -18019816: TRANSIENT, -18019817: TRANSIENT,
}


def classify(code: int) -> str:
    return _CLASS.get(int(code), OTHER)


class QuotaExhausted(OrchestrationError):
    """The account has no tracking quota left (-18019907 or -18019908). Waiting does not fix it; a person must top it up."""


@dataclass
class Registration:
    accepted: list[dict[str, Any]] = field(default_factory=list)
    already: list[str] = field(default_factory=list)
    rejected: list[dict[str, Any]] = field(default_factory=list)

    @property
    def usable(self) -> set[str]:
        """Numbers 17TRACK is now tracking: newly accepted, or registered before."""
        return {str(a["number"]) for a in self.accepted} | set(self.already)


def sign(body: bytes, key: str) -> str:
    return hashlib.sha256(body + b"/" + key.encode("utf-8")).hexdigest()


def verify_signature(body: bytes, key: str, header: str | None) -> bool:
    """`sign` over the RAW body, compared in constant time. The page: "The info needed to create the signature should not be changed"."""
    return bool(header) and hmac.compare_digest(sign(body, key), header.strip().lower())


class Track17Client:
    def __init__(self, key: str, base_url: str = DEFAULT_BASE, *, transport: httpx.BaseTransport | None = None, sleep: Callable[[float], None] = time.sleep,
                 max_retries: int = 4, max_wait: float = 60.0, timeout: float = 30.0):
        if not key:
            raise ValueError("a 17TRACK security key is required")
        self._client = httpx.Client(base_url=base_url.rstrip("/"), transport=transport, timeout=timeout, headers={"17token": key, "Content-Type": "application/json"})
        self._sleep, self._max_retries, self._max_wait = sleep, max_retries, max_wait

    def close(self) -> None:
        self._client.close()

    def _post(self, path: str, items: list[dict[str, Any]]) -> dict[str, Any]:
        response = http.send(self._client, "POST", path, sleep=self._sleep, max_retries=self._max_retries, max_wait=self._max_wait, idempotent=True, json=items)
        try:
            body = response.json()
        except ValueError as exc:
            raise UnreadableAnswer(response.status_code, ["the answer is not JSON"]) from exc
        if not isinstance(body, dict) or "code" not in body:
            raise UnreadableAnswer(response.status_code, ["the answer has no code"])
        if body["code"] != 0:
            message = str((body.get("data") or {}).get("error", {}).get("message", "")) if isinstance(body.get("data"), dict) else ""
            if classify(body["code"]) == AUTH:
                raise AuthError(response.status_code, ["17TRACK code %s %s" % (body["code"], message)])
            raise ApiError(response.status_code, ["17TRACK code %s %s" % (body["code"], message)], retryable=classify(body["code"]) == TRANSIENT)
        data = body.get("data")
        if not isinstance(data, dict):
            raise ApiError(response.status_code, ["the answer has no data"])
        return data

    def register(self, numbers: Iterable[str | Mapping[str, Any]], *, carrier: int | None = None) -> Registration:
        """POST /register. Each entry is a number or a dict with `number` and any documented field (`carrier`, `tag`, `order_no`, `lang`, `email` ...)."""
        items: list[dict[str, Any]] = []
        seen: set[str] = set()
        for entry in numbers:
            item = {"number": str(entry)} if isinstance(entry, str) else dict(entry)
            if not item.get("number"):
                raise ValueError("a tracking number is required")
            if carrier is not None and "carrier" not in item:
                item["carrier"] = carrier
            if item["number"] in seen:
                continue
            seen.add(item["number"])
            items.append(item)
        result = Registration()
        for start in range(0, len(items), MAX_REGISTER):
            data = self._post("/register", items[start:start + MAX_REGISTER])
            result.accepted.extend(data.get("accepted") or [])
            for rej in data.get("rejected") or []:
                error = rej.get("error") or {}
                kind = classify(error.get("code", 0))
                if kind == ALREADY:
                    result.already.append(str(rej.get("number")))
                elif kind == QUOTA:
                    raise QuotaExhausted("17TRACK says the quota is spent: %s" % error.get("message"))
                elif kind == AUTH:
                    raise AuthError(200, ["17TRACK code %s" % error.get("code")])
                else:
                    result.rejected.append({"number": rej.get("number"), "class": kind, "code": error.get("code"), "message": error.get("message", ""), "retryable": kind == TRANSIENT})
        return result

    def change_carrier(self, number: str, carrier: int) -> str | None:
        """POST /changecarrier for a number already registered. None when 17TRACK holds that carrier now, its own words when it refuses for good; raises when waiting can mend it."""
        data = self._post("/changecarrier", [{"number": number, "carrier_new": carrier}])
        for rej in data.get("rejected") or []:
            error = rej.get("error") or {}
            code, message = int(error.get("code", 0)), str(error.get("message") or "")
            if code == SAME_CARRIER:
                return None
            if code == NO_RESULT_YET:
                raise NotYet(200, [message or "17TRACK code %s" % code], retryable=True)
            if classify(code) == TRANSIENT:
                raise ApiError(200, ["17TRACK code %s %s" % (code, message)], retryable=True)
            if classify(code) == AUTH:
                raise AuthError(200, ["17TRACK code %s" % code])
            return message or "code %s" % code
        if not data.get("accepted"):
            raise ApiError(200, ["17TRACK answered neither accepted nor rejected"], retryable=True)
        return None

    def get_track_info(self, numbers: Iterable[str]) -> dict[str, dict[str, Any]]:
        """POST /gettrackinfo: {number: {"status": ..., "sub_status": ...}} for every number the vendor answered. One it says it does not hold (deleted there) is
        {"status": None, "gone": True}; the rest are left out."""
        items = [{"number": n} for n in dict.fromkeys(numbers)]
        out: dict[str, dict[str, Any]] = {}
        for start in range(0, len(items), MAX_REGISTER):
            data = self._post("/gettrackinfo", items[start:start + MAX_REGISTER])
            for row in data.get("accepted") or []:
                latest = ((row.get("track_info") or {}).get("latest_status")) or {}
                out[str(row.get("number"))] = {"status": latest.get("status"), "sub_status": latest.get("sub_status"), "carrier": row.get("carrier"), "at": _event_time(row)}
            for rej in data.get("rejected") or []:
                if (rej.get("error") or {}).get("code") == NOT_REGISTERED:
                    out[str(rej.get("number"))] = {"status": None, "gone": True}
        return out


def _event_time(row: Mapping[str, Any]) -> str | None:
    """When the carrier says its newest event happened (`track_info.latest_event.time_utc`), when it says."""
    return (((row.get("track_info") or {}).get("latest_event")) or {}).get("time_utc") or None


# -- the status webhook

#: The notification states the page lists: "TRACKING_UPDATED" and "TRACKING_STOPPED".
EVENTS = ("TRACKING_UPDATED", "TRACKING_STOPPED")


def parse_event(payload: Mapping[str, Any]) -> dict[str, Any]:
    """A notification reduced to what a flow acts on: event, number, carrier, tag, status, sub_status. Raises ValueError for a body that is not one."""
    event = payload.get("event")
    data = payload.get("data")
    if event not in EVENTS or not isinstance(data, dict) or not data.get("number"):
        raise ValueError("not a 17TRACK notification")
    latest = ((data.get("track_info") or {}).get("latest_status")) or {}
    return {"event": event, "number": str(data["number"]), "carrier": data.get("carrier"), "tag": data.get("tag"), "status": latest.get("status"), "sub_status": latest.get("sub_status"),
            "at": _event_time(data)}


class Track17Webhook:
    """Receives pushes: signature first, then one handling per distinct notification, 200 only when it was handled (or already was)."""

    def __init__(self, key: str, handler: Callable[[dict[str, Any]], None], hook_id: str = "17track"):
        self.key, self.handler, self.hook_id = key, handler, hook_id
        self.handled: set[str] = set()
        self.failures: dict[str, int] = {}
        self.refused: list[str] = []

    def handle(self, hook_id: str, headers: Mapping[str, str], body: bytes) -> Reply:
        """Served at /hooks/17track/<hook_id> by `webhook.serve(receiver, prefix="17track")`."""
        h = {k.lower(): v for k, v in headers.items()}
        if hook_id != self.hook_id:
            self.refused.append("unknown_hook")
            return Reply(404)
        if len(body) > MAX_BODY:
            self.refused.append("too_large")
            return Reply(413)
        if not verify_signature(body, self.key, h.get("sign")):
            self.refused.append("bad_signature")
            return Reply(401)
        try:
            event = parse_event(json.loads(body.decode("utf-8")))
        except (ValueError, UnicodeDecodeError, AttributeError):
            self.refused.append("malformed")
            return Reply(400)
        # "Each webhook notification contains the complete info of a tracking number", so the same push twice is the same body.
        key = hashlib.sha256(body).hexdigest()
        if key in self.handled:
            return Reply(200)
        try:
            self.handler(event)
        except Exception:  # noqa: BLE001 - a failed handler asks 17TRACK to push again, whatever went wrong
            self.failures[key] = self.failures.get(key, 0) + 1
            return Reply(500)
        self.handled.add(key)
        return Reply(200)
