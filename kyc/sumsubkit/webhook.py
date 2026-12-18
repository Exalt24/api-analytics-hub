"""Webhook receiver for Sumsub style events.

Answer codes follow the retry rules on Sumsub's webhook manager page: 401, 403 and 404 are permanent
(never retried), every other non-2xx answer and every timeout is retried five times. So:
- a bad or missing signature answers 401 (nothing legitimate is lost, a forger learns nothing);
- a store failure answers 500, so the vendor resends and the delivery is applied then;
- a signed body that cannot be read answers 400 and is kept as a dead letter (hash and size only);
- a repeat of a delivery already applied answers 200 and changes nothing.
"""
from __future__ import annotations

import json

from .signing import digest_matches
from .store import Store

STATE_FOR_TYPE = {"applicantCreated": "init", "applicantPending": "pending", "applicantOnHold": "onHold"}


def _header(headers: dict, name: str):
    for k, v in headers.items():
        if k.lower() == name:
            return v
    return None


def review_state(payload: dict):
    """(state, answer, reject_type) for the payload, or None when the type is not tracked."""
    wtype = payload.get("type")
    if wtype in STATE_FOR_TYPE:
        return STATE_FOR_TYPE[wtype], None, None
    if wtype == "applicantReviewed":
        result = payload.get("reviewResult") or {}
        answer = result.get("reviewAnswer")
        if "reviewStatus" not in payload:
            raise ValueError("applicantReviewed without a review status")
        if payload["reviewStatus"] != "completed":
            return "pending", None, None
        if answer == "GREEN":
            return "approved", "GREEN", None
        if answer == "RED":
            if result.get("reviewRejectType") == "FINAL":
                return "rejected", "RED", "FINAL"
            return "resubmission_requested", "RED", result.get("reviewRejectType")
        raise ValueError("applicantReviewed without a review answer")
    return None


class Receiver:
    def __init__(self, store: Store, secret: str, *, allow_sha1: bool = False, accept_sandbox: bool = False):
        self.store = store
        self.secret = secret
        self.allow_sha1 = allow_sha1
        self.accept_sandbox = accept_sandbox

    def handle(self, headers: dict, raw: bytes) -> tuple[int, str]:
        if not digest_matches(self.secret, raw, _header(headers, "x-payload-digest"),
                              _header(headers, "x-payload-digest-alg"), self.allow_sha1):
            return 401, "bad signature"
        try:
            payload = json.loads(raw)
            wtype = payload["type"]
            applicant_id = payload["applicantId"]
            created = str(payload["createdAtMs"])
            state = review_state(payload)
        except (ValueError, KeyError, TypeError) as exc:
            self.store.dead_letter(f"unreadable: {type(exc).__name__}", raw)
            return 400, "unreadable body"
        if payload.get("testMode") is True:
            return 200, "test event ignored"
        if payload.get("sandboxMode") is True and not self.accept_sandbox:
            return 200, "sandbox event ignored"
        key = f"{wtype}|{applicant_id}|{payload.get('correlationId', '')}|{created}"
        state_name, answer, reject_type = state if state else (None, None, None)
        try:
            outcome = self.store.process(key, applicant_id, wtype, payload.get("externalUserId"),
                                         state_name, answer, reject_type, created)
        except Exception:
            return 500, "store failure"
        return 200, outcome
