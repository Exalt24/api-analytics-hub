"""Inbound messaging webhooks: Twilio SMS opt-out (STOP) and Resend email events, both signed.

Pure Python, standard library only, no network and no database, so every rule is tested on its own
(tests/test_messaging_inbound.py). Written from Twilio's request-validation page and Resend's webhook
page (Resend signs with Svix). Neither was run against a live account; see docs/sms.md.

What it does:
  * verifies the signature before it reads a single field (HMAC-SHA1 for Twilio, HMAC-SHA256 for
    Resend), with a constant time compare and, for Resend, a five minute window;
  * reads a STOP, START or HELP keyword the way carriers do (the whole message, any case, no other words);
  * records an opt-out once per provider message id, so a redelivered webhook writes nothing new;
  * refuses to send to an opted-out number or address, and learns an opt-out from Twilio's own
    refusal (error 21610) when the inbound webhook was missed.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import sqlite3
import threading
import time
from dataclasses import dataclass
from typing import Callable, Mapping, Protocol

__all__ = [
    "BadSignature", "GuardedSmsSender", "InboundResult", "OptedOut", "SqliteOptOutStore",
    "handle_resend_event", "handle_twilio_inbound", "keyword", "resend_signature", "twilio_signature",
    "verify_resend", "verify_twilio",
]

STOP_WORDS = frozenset({"STOP", "STOPALL", "UNSUBSCRIBE", "CANCEL", "END", "QUIT", "REVOKE", "OPTOUT"})
START_WORDS = frozenset({"START", "YES", "UNSTOP"})
HELP_WORDS = frozenset({"HELP", "INFO"})
#: Twilio's error code for "message to a number that replied STOP".
TWILIO_UNSUBSCRIBED = 21610
RESEND_TOLERANCE_SECONDS = 300
_E164 = re.compile(r"\+[0-9]{8,15}")


class InboundError(Exception):
    """Base class."""


class BadSignature(InboundError):
    """The signature header is missing, malformed or does not match. Nothing was read or written."""


class OptedOut(InboundError):
    """A send was refused because the recipient opted out."""


# ---------------------------------------------------------------- the opt-out list

class OptOutStore(Protocol):
    def is_opted_out(self, address: str) -> bool: ...
    def opt_out(self, address: str, *, source: str, event_id: str, at: float) -> bool: ...
    def opt_in(self, address: str, *, event_id: str, at: float) -> bool: ...


class SqliteOptOutStore:
    """A durable list. `events` has a primary key on the provider's event id, so a redelivery changes nothing."""

    def __init__(self, path: str = ":memory:"):
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._lock = threading.Lock()
        with self._lock, self._db:
            self._db.execute("create table if not exists events (event_id text primary key, address text not null, kind text not null, source text not null, at real not null)")
            self._db.execute("create table if not exists opted_out (address text primary key, since real not null, source text not null)")

    def is_opted_out(self, address: str) -> bool:
        with self._lock:
            return self._db.execute("select 1 from opted_out where address = ?", (address,)).fetchone() is not None

    def opt_out(self, address: str, *, source: str, event_id: str, at: float) -> bool:
        """True when this call changed the list, False for a repeat of an event or of an existing opt-out."""
        with self._lock, self._db:
            seen = self._db.execute("insert or ignore into events values (?, ?, 'stop', ?, ?)", (event_id, address, source, at)).rowcount
            if not seen:
                return False
            return self._db.execute("insert or ignore into opted_out values (?, ?, ?)", (address, at, source)).rowcount == 1

    def opt_in(self, address: str, *, event_id: str, at: float) -> bool:
        with self._lock, self._db:
            seen = self._db.execute("insert or ignore into events values (?, ?, 'start', 'sms', ?)", (event_id, address, at)).rowcount
            if not seen:
                return False
            return self._db.execute("delete from opted_out where address = ?", (address,)).rowcount == 1


# ---------------------------------------------------------------- Twilio

def twilio_signature(auth_token: str, url: str, params: Mapping[str, str]) -> str:
    """Twilio's scheme: the full URL, then each POST field as name plus value in name order, HMAC-SHA1, base64."""
    signed = url + "".join(k + params[k] for k in sorted(params))
    return base64.b64encode(hmac.new(auth_token.encode(), signed.encode(), hashlib.sha1).digest()).decode()


def verify_twilio(auth_token: str, url: str, params: Mapping[str, str], header: str | None) -> None:
    if not auth_token:
        raise BadSignature("no auth token is configured")
    if not header:
        raise BadSignature("the X-Twilio-Signature header is missing")
    if not hmac.compare_digest(twilio_signature(auth_token, url, params).encode(), header.encode("utf-8", "replace")):
        raise BadSignature("the Twilio signature does not match")


def keyword(body: str) -> str | None:
    """'stop', 'start', 'help' or None. The whole message must be the word, so 'please stop texting' is not one."""
    joined = re.sub(r"[^\w]", "", body or "").upper()
    word = joined if len((body or "").split()) <= 1 or joined == "OPTOUT" else ""
    if word in STOP_WORDS:
        return "stop"
    if word in START_WORDS:
        return "start"
    if word in HELP_WORDS:
        return "help"
    return None


@dataclass(frozen=True)
class InboundResult:
    status: int
    action: str  # opted_out, already_opted_out, opted_in, help, ignored, replayed, rejected
    reply: str = ""


def handle_twilio_inbound(store: OptOutStore, auth_token: str, url: str, form: Mapping[str, str], header: str | None,
                          *, now: Callable[[], float] = time.time) -> InboundResult:
    """The whole inbound route: verify first, then act once per MessageSid. A bad signature answers 403 and touches nothing."""
    try:
        verify_twilio(auth_token, url, form, header)
    except BadSignature:
        return InboundResult(403, "rejected")
    number, sid = form.get("From", ""), form.get("MessageSid", "")
    if not _E164.fullmatch(number) or not sid:
        return InboundResult(400, "rejected")
    kind = keyword(form.get("Body", ""))
    if kind == "stop":
        changed = store.opt_out(number, source="sms", event_id=sid, at=now())
        return InboundResult(200, "opted_out" if changed else "already_opted_out")
    if kind == "start":
        store.opt_in(number, event_id=sid, at=now())
        return InboundResult(200, "opted_in")
    if kind == "help":
        return InboundResult(200, "help", "Reply STOP to stop messages.")
    return InboundResult(200, "ignored")


# ---------------------------------------------------------------- a sender that checks the list first

class GuardedSmsSender:
    """Wraps anything with send(to, body, **kw) such as app.sms.SmsSender. The list is read before the request is made."""

    def __init__(self, inner, store: OptOutStore, *, now: Callable[[], float] = time.time):
        self._inner, self._store, self._now = inner, store, now

    def send(self, to: str, body: str, **kwargs):
        if self._store.is_opted_out(to):
            raise OptedOut("the recipient replied STOP; nothing was sent")
        try:
            return self._inner.send(to, body, **kwargs)
        except Exception as exc:
            if getattr(exc, "code", None) == TWILIO_UNSUBSCRIBED:
                # Twilio refused it for us: the inbound webhook was missed, so learn it here.
                self._store.opt_out(to, source="twilio-21610", event_id=f"21610:{to}", at=self._now())
                raise OptedOut("Twilio reports the recipient replied STOP; recorded") from exc
            raise


# ---------------------------------------------------------------- Resend (Svix signatures)

def _resend_key(secret: str) -> bytes:
    raw = secret[6:] if secret.startswith("whsec_") else secret
    try:
        return base64.b64decode(raw, validate=True)
    except ValueError as exc:
        raise BadSignature("the Resend signing secret is not base64") from exc


def resend_signature(secret: str, msg_id: str, timestamp: str, body: bytes) -> str:
    signed = f"{msg_id}.{timestamp}.".encode() + body
    return "v1," + base64.b64encode(hmac.new(_resend_key(secret), signed, hashlib.sha256).digest()).decode()


def verify_resend(secret: str, headers: Mapping[str, str], body: bytes, *, now: Callable[[], float] = time.time) -> None:
    """Checks the raw bytes, never a re-serialised body. Refuses a stale or future timestamp, then compares against every v1 value."""
    lower = {k.lower(): v for k, v in headers.items()}
    msg_id, stamp, given = lower.get("svix-id"), lower.get("svix-timestamp"), lower.get("svix-signature")
    if not (msg_id and stamp and given):
        raise BadSignature("a Svix header is missing")
    try:
        age = now() - int(stamp)
    except ValueError as exc:
        raise BadSignature("the timestamp is not a number") from exc
    if abs(age) > RESEND_TOLERANCE_SECONDS:
        raise BadSignature("the timestamp is outside the five minute window")
    want = resend_signature(secret, msg_id, stamp, body).encode()
    if not any(hmac.compare_digest(want, part.encode("utf-8", "replace")) for part in given.split(" ") if part.startswith("v1,")):
        raise BadSignature("no v1 signature matches")


def handle_resend_event(store: OptOutStore, secret: str, headers: Mapping[str, str], body: bytes,
                        *, now: Callable[[], float] = time.time) -> InboundResult:
    """A bounce or a spam complaint suppresses the address once per event id; other events are acknowledged and ignored."""
    try:
        verify_resend(secret, headers, body, now=now)
    except BadSignature:
        return InboundResult(403, "rejected")
    try:
        event = json.loads(body)
    except ValueError:
        return InboundResult(400, "rejected")
    if not isinstance(event, dict):
        return InboundResult(400, "rejected")
    kind = event.get("type", "")
    if kind not in ("email.bounced", "email.complained"):
        return InboundResult(200, "ignored")
    msg_id = {k.lower(): v for k, v in headers.items()}["svix-id"]
    changed = False
    for address in (event.get("data") or {}).get("to") or []:
        if isinstance(address, str) and address:
            changed |= store.opt_out(address.lower(), source=kind, event_id=f"{msg_id}:{address.lower()}", at=now())
    return InboundResult(200, "opted_out" if changed else "replayed")
