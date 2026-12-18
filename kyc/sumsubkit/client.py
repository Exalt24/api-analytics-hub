"""Client for the Sumsub applicant calls: create an applicant, find one, read its review status.

Failure handling, one rule each:
- every attempt is signed again with the clock at that moment, because Sumsub refuses a timestamp
  more than a minute from its own time and a retry minutes later would otherwise fail for good;
- a network error, a timeout, 429 and 5xx are retried with a growing delay; any other 4xx is not;
- a create that succeeded but lost its answer shows up as a duplicate on the retry (409), so a
  409 is resolved by looking the applicant up by externalUserId and returning it, never by creating
  a second one.
"""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Callable

from .signing import request_signature

_ID = re.compile(r"[0-9A-Za-z_-][0-9A-Za-z_.-]{0,63}")


class TransportError(Exception):
    """No HTTP answer: connection refused or reset, DNS failure, timeout."""


class SumsubError(Exception):
    def __init__(self, status: int, body: str):
        super().__init__(f"HTTP {status}: {body[:200]}")
        self.status = status
        self.body = body


@dataclass(frozen=True)
class Review:
    applicant_id: str
    status: str            # init, pending, prechecked, queued, completed, onHold
    answer: str | None     # GREEN or RED, only meaningful when status is completed
    reject_type: str | None  # FINAL or RETRY, only when the answer is RED
    labels: tuple[str, ...]


def urllib_transport(method: str, url: str, headers: dict, body: bytes | None, timeout: float):
    req = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, dict(resp.headers), resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), exc.read()
    except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
        raise TransportError(str(exc)) from exc


class SumsubClient:
    def __init__(self, base_url: str, app_token: str, secret: str, *, transport: Callable = urllib_transport,
                 clock: Callable[[], float] = time.time, sleep: Callable[[float], None] = time.sleep,
                 attempts: int = 4, backoff: float = 0.5, timeout: float = 10.0):
        self.base_url = base_url.rstrip("/")
        self.app_token = app_token
        self.secret = secret
        self.transport = transport
        self.clock = clock
        self.sleep = sleep
        self.attempts = attempts
        self.backoff = backoff
        self.timeout = timeout
        self.calls = 0  # HTTP attempts made, for tests and logs

    def _send(self, method: str, path: str, body: bytes = b""):
        last: Exception | None = None
        for n in range(self.attempts):
            ts = int(self.clock())
            headers = {
                "X-App-Token": self.app_token,
                "X-App-Access-Ts": str(ts),
                "X-App-Access-Sig": request_signature(self.secret, ts, method, path, body),
                "Accept": "application/json",
                "Content-Type": "application/json",
            }
            self.calls += 1
            try:
                status, _hdrs, raw = self.transport(method, self.base_url + path, headers, body or None, self.timeout)
            except TransportError as exc:
                last = exc
            else:
                if status == 429 or status >= 500:
                    last = SumsubError(status, raw.decode("utf-8", "replace"))
                else:
                    return status, raw
            if n < self.attempts - 1:
                self.sleep(self.backoff * (2 ** n))
        assert last is not None
        raise last

    @staticmethod
    def _check_id(value: str) -> str:
        if not _ID.fullmatch(value or ""):
            raise ValueError(f"not a usable id: {value!r}")
        return value

    def create_applicant(self, external_user_id: str, level_name: str, *, email: str | None = None,
                         phone: str | None = None, country: str | None = None) -> tuple[dict, bool]:
        """Returns (applicant, created). created is False when the applicant already existed."""
        self._check_id(external_user_id)
        payload: dict = {"externalUserId": external_user_id}
        if email:
            payload["email"] = email
        if phone:
            payload["phone"] = phone
        if country:
            payload["fixedInfo"] = {"country": country}
        body = json.dumps(payload, separators=(",", ":")).encode()
        path = "/resources/applicants?levelName=" + urllib.parse.quote(level_name, safe="")
        status, raw = self._send("POST", path, body)
        if status in (200, 201):
            return json.loads(raw), True
        if status == 409:
            return self.get_applicant_by_external_id(external_user_id), False
        raise SumsubError(status, raw.decode("utf-8", "replace"))

    def get_applicant_by_external_id(self, external_user_id: str) -> dict:
        self._check_id(external_user_id)
        status, raw = self._send("GET", f"/resources/applicants/-;externalUserId={external_user_id}/one")
        if status != 200:
            raise SumsubError(status, raw.decode("utf-8", "replace"))
        return json.loads(raw)

    def get_review(self, applicant_id: str) -> Review:
        self._check_id(applicant_id)
        status, raw = self._send("GET", f"/resources/applicants/{applicant_id}/status")
        if status != 200:
            raise SumsubError(status, raw.decode("utf-8", "replace"))
        doc = json.loads(raw)
        result = doc.get("reviewResult") or {}
        return Review(applicant_id=applicant_id, status=doc.get("reviewStatus", ""),
                      answer=result.get("reviewAnswer"), reject_type=result.get("reviewRejectType"),
                      labels=tuple(result.get("rejectLabels") or ()))
