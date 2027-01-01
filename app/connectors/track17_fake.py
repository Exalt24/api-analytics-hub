"""A stand-in 17TRACK server, written from the page saved in docs/vendor-contract/17track/17track-api-doc.txt (read 2026-12-10). It is not 17TRACK.

It speaks what that page describes, under `/track/v2.4`: the `17token` header (a wrong key is HTTP 401), `POST /register`, `POST /changecarrier` and `POST /gettrackinfo` with a JSON list of `{"number", ...}` objects (at most 40,
else code -18010014), answers `{"code": 0, "data": {"accepted": [...], "rejected": [{"number", "error": {"code", "message"}}]}}`, and these rejections with the page's own codes and wording: -18010012
"The format of '1234' is invalid." (the page's own example number), -18019901 already registered, -18019902 not registered yet, -18019903 the carrier can not be detected, -18019908 the quota has
run out. A request limit (`quota` per `window` seconds, 3 a second on the page) answers HTTP 429. `push(number, status)` plays 17TRACK's side of a status push: `{"event": "TRACKING_UPDATED", "data": {...}}`
to the saved webhook URL with a `sign` header, which is the SHA-256 hex of the raw body, then "/", then the security key; any status other than 200 is a failed push, and `push_with_retries` repeats
it three more times as the page says (the real waits are 600, 1800 and 3600 seconds; here they are recorded in `waits`, not slept).

INVENTED by this stand-in, because the page does not say: that a number is well formed when it is 5 to 40 letters or digits, the carrier codes it detects (`RR...CN` is 3011, the page's own example; `1Z...`
is 100002; any other number needs a `carrier`), the HTTP status of a top level failure, and the shape of `data` on one.
"""
from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone
import json
import re
import time
import urllib.error
import urllib.request
from typing import Any, Callable

from .fake_http import Answer, FakeHTTP, Seen

KEY = "STANDIN17TRACKKEY"
MAX_NUMBERS = 40
RETRY_WAITS = (600, 1800, 3600)


def _detect(number: str) -> int | None:
    if re.fullmatch(r"RR\w+CN", number):
        return 3011
    if number.startswith("1Z"):
        return 100002
    return None


class Fake17Track(FakeHTTP):
    def __init__(self, key: str = KEY, *, quota: int | None = None, window: float = 1.0, tracking_quota: int | None = None, clock: Callable[[], float] = time.monotonic):
        super().__init__()
        self.key, self.quota, self.window, self.clock = key, quota, window, clock
        self.tracking_quota = tracking_quota
        self._stamps: list[float] = []
        self.registered: dict[str, dict[str, Any]] = {}
        self.statuses: dict[str, tuple[str, str]] = {}
        self.times: dict[str, str] = {}
        self.news = 0
        self.webhook_url: str | None = None
        self.pushes: list[dict[str, Any]] = []
        self.waits: list[int] = []
        #: (code, message) every carrier change is refused with, while set.
        self.change_refusal: tuple[int, str] | None = None
        #: The next n registers are APPLIED and then their answer is dropped.
        self.lose_answers = 0

    @property
    def base(self) -> str:
        return self.url + "/track/v2.4"

    def _handle(self, seen: Seen):
        result = super()._handle(seen)
        if self.lose_answers and seen.path.endswith("/register") and result[0] == 200:
            self.lose_answers -= 1
            return 0, {}, b"", True
        return result

    def answer(self, seen: Seen) -> Answer:
        if seen.headers.get("17token") != self.key:
            return 401, {}, {"code": -18010002, "data": {"error": {"code": -18010002, "message": "Invalid security key."}}}
        if self.quota is not None:
            now = self.clock()
            self._stamps = [t for t in self._stamps if now - t < self.window]
            self._stamps.append(now)
            if len(self._stamps) > self.quota:
                return 429, {}, {"code": 429, "data": {}}
        if seen.method != "POST" or seen.path not in ("/track/v2.4/register", "/track/v2.4/gettrackinfo", "/track/v2.4/changecarrier"):
            return 404, {}, {"code": 404, "data": {}}
        try:
            items = json.loads(seen.body.decode("utf-8"))
        except ValueError:
            return 200, {}, {"code": -18010013, "data": {"error": {"code": -18010013, "message": "Invalid submitted data."}}}
        if not isinstance(items, list) or not items or not all(isinstance(i, dict) for i in items):
            return 200, {}, {"code": -18010013, "data": {"error": {"code": -18010013, "message": "Invalid submitted data."}}}
        if len(items) > MAX_NUMBERS:
            return 200, {}, {"code": -18010014, "data": {"error": {"code": -18010014, "message": "Request numbers exceed the maximum limit."}}}
        if seen.path.endswith("/changecarrier"):
            return self._change_carrier(items)
        return self._register(items) if seen.path.endswith("/register") else self._info(items)

    @staticmethod
    def _rej(number: Any, code: int, message: str) -> dict[str, Any]:
        return {"number": number, "error": {"code": code, "message": message}}

    def _register(self, items: list[dict[str, Any]]) -> Answer:
        accepted, rejected = [], []
        for item in items:
            number = str(item.get("number", ""))
            if not re.fullmatch(r"[A-Za-z0-9]{5,40}", number):
                rejected.append(self._rej(number, -18010012, "The format of '%s' is invalid." % number))
                continue
            if number in self.registered:
                rejected.append(self._rej(number, -18019901, "Tracking number %s is already registered." % number))
                continue
            carrier = item.get("carrier") or _detect(number)
            if not carrier:
                rejected.append(self._rej(number, -18019903, "The carrier can not be detected, please send in the carrier code."))
                continue
            if self.tracking_quota is not None and self.tracking_quota <= 0:
                rejected.append(self._rej(number, -18019908, "Your quotas have ran out."))
                continue
            if self.tracking_quota is not None:
                self.tracking_quota -= 1
            self.registered[number] = {"carrier": carrier, "tag": item.get("tag"), "order_no": item.get("order_no")}
            self.statuses.setdefault(number, ("NotFound", "NotFound_Other"))
            accepted.append({"origin": 1, "number": number, "carrier": carrier, "email": item.get("email"), "lang": item.get("lang")})
        return 200, {}, {"code": 0, "data": {"accepted": accepted, "rejected": rejected}}

    def _change_carrier(self, items: list[dict[str, Any]]) -> Answer:
        accepted, rejected = [], []
        for item in items:
            number, new = str(item.get("number", "")), item.get("carrier_new")
            held = self.registered.get(number)
            if self.change_refusal:
                rejected.append(self._rej(number, *self.change_refusal))
            elif held is None:
                rejected.append(self._rej(number, -18019902, "Tracking number %s is not registered yet. Please register first." % number))
            elif not isinstance(new, int):
                rejected.append(self._rej(number, -18019802, "The parameter carrier_new %s is incorrect." % new))
            elif held["carrier"] == new:
                rejected.append(self._rej(number, -18019803, "The Carrier Code to be changed can not be the same of the current one."))
            else:
                held["carrier"] = new
                accepted.append({"number": number, "carrier": new, "final_carrier": 0})
        return 200, {}, {"code": 0, "data": {"accepted": accepted, "rejected": rejected}}

    def _info(self, items: list[dict[str, Any]]) -> Answer:
        accepted, rejected = [], []
        for item in items:
            number = str(item.get("number", ""))
            if number not in self.registered:
                rejected.append(self._rej(number, -18019902, "Tracking number %s is not registered yet. Please register first." % number))
                continue
            status, sub = self.statuses[number]
            accepted.append({"number": number, "carrier": self.registered[number]["carrier"], "tag": self.registered[number]["tag"],
                             "track_info": self._track_info(number, status, sub)})
        return 200, {}, {"code": 0, "data": {"accepted": accepted, "rejected": rejected}}

    # -- the push side
    def set_status(self, number: str, status: str, sub_status: str | None = None) -> None:
        self.statuses[number] = (status, sub_status or status)
        # each piece of news has its own carrier time, as the vendor's latest_event does
        self.news += 1
        self.times[number] = (datetime(2026, 3, 1, tzinfo=timezone.utc) + timedelta(minutes=self.news)).strftime("%Y-%m-%dT%H:%M:%SZ")

    def _track_info(self, number: str, status: str, sub: str) -> dict[str, Any]:
        info: dict[str, Any] = {"latest_status": {"status": status, "sub_status": sub, "sub_status_descr": None}}
        if number in self.times:
            info["latest_event"] = {"time_utc": self.times[number]}
        return info

    def push(self, number: str, *, key: str | None = None, signature: str | None = None, event: str = "TRACKING_UPDATED") -> int:
        """One push of the number's current status to the saved webhook URL. Returns the HTTP status the receiver answered with."""
        assert self.webhook_url, "no webhook URL saved"
        status, sub = self.statuses[number]
        data = {"number": number, "carrier": self.registered[number]["carrier"], "param": None, "tag": self.registered[number]["tag"],
                "track_info": self._track_info(number, status, sub)}
        raw = json.dumps({"event": event, "data": data}, separators=(",", ":")).encode("utf-8")
        sign = signature if signature is not None else hashlib.sha256(raw + b"/" + (key or self.key).encode("utf-8")).hexdigest()
        request = urllib.request.Request(self.webhook_url, data=raw, method="POST", headers={"sign": sign, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=10) as resp:  # nosec - the URL is the test's own receiver on loopback
                code = resp.status
        except urllib.error.HTTPError as err:
            code = err.code
        self.pushes.append({"number": number, "status": status, "answered": code})
        return code

    def push_with_retries(self, number: str, **kw: Any) -> int:
        """A failed push is repeated "another 3 times" at the page's intervals; the waits are recorded, not slept."""
        code = self.push(number, **kw)
        for wait in RETRY_WAITS:
            if code == 200:
                break
            self.waits.append(wait)
            code = self.push(number, **kw)
        return code
