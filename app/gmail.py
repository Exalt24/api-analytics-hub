"""A small Gmail API client: send a message, list messages and read the replies in a thread (standard library only).

Written from Google's public Gmail API and OAuth 2.0 documentation (saved under docs/vendor-contract/gmail) and tested only against a
stand-in HTTP server (tests/gmail_stand_in.py). It has never been run against the live API.

Three rules shape it:

* A send that may already have gone out is never repeated here. A 5xx, a timeout, a dropped connection or an unreadable 200 raises
  `SendOutcomeUnknown`; only a refusal (401, 429, a 403 rate limit) or a refused connection is retried.
* Reads are safe to repeat, so they are retried on all of those.
* Tokens and the client secret never reach a log line, an exception message or a repr.
"""
from __future__ import annotations

import base64
import http.client
import json
import logging
import os
import re
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from email.message import EmailMessage
from typing import Callable, Mapping

log = logging.getLogger("app.gmail")

DEFAULT_API_URL = "https://gmail.googleapis.com"
DEFAULT_TOKEN_URL = "https://oauth2.googleapis.com/token"
#: 403 reasons Google documents as rate limits to back off on. Other 403 reasons are refusals.
RATE_REASONS = frozenset({"rateLimitExceeded", "userRateLimitExceeded"})
_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
_ADDRESS = re.compile(r"[^@\s<>,;\"]+@[^@\s<>,;\"]+\.[^@\s<>,;\"]+")


class GmailError(Exception):
    """Base class. Messages are built from known-safe parts."""


class ConfigError(GmailError):
    pass


class InvalidRequest(GmailError, ValueError):
    """Refused before any request was made."""


class ApiError(GmailError):
    def __init__(self, message: str, status: int | None = None, reason: str = ""):
        super().__init__(message)
        self.status = status
        self.reason = reason


class AuthError(ApiError):
    """The refresh token or client was refused, or a fresh access token was refused too."""


class RateLimited(ApiError):
    pass


class NetworkError(GmailError):
    pass


class BadReply(GmailError):
    """A 200 whose body is not what the reference describes."""


class SendOutcomeUnknown(GmailError):
    """The message may or may not have been sent. Look in the Sent mailbox before sending again."""


@dataclass(frozen=True)
class Credentials:
    client_id: str
    refresh_token: str = field(repr=False)
    client_secret: str = field(repr=False, default="")

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> "Credentials":
        env = os.environ if environ is None else environ
        missing = [n for n in ("GMAIL_CLIENT_ID", "GMAIL_REFRESH_TOKEN") if not env.get(n)]
        if missing:
            raise ConfigError("missing environment variable(s): " + ", ".join(missing))
        return cls(env["GMAIL_CLIENT_ID"], env["GMAIL_REFRESH_TOKEN"], env.get("GMAIL_CLIENT_SECRET", ""))


@dataclass(frozen=True)
class Sent:
    id: str
    thread_id: str


@dataclass(frozen=True)
class Message:
    id: str
    thread_id: str
    sender: str
    subject: str
    text: str
    labels: tuple[str, ...]


def build_raw(to: str, subject: str, text: str) -> str:
    """The RFC 2822 message, base64url encoded, as the `raw` field wants it."""
    if not isinstance(to, str) or not _ADDRESS.fullmatch(to):
        raise InvalidRequest("recipient must be one email address")
    if not subject or "\r" in subject or "\n" in subject:
        raise InvalidRequest("subject must be one non-empty line")
    if not text or not text.strip():
        raise InvalidRequest("message text is empty")
    message = EmailMessage()
    message["To"] = to
    message["Subject"] = subject
    message.set_content(text)
    return base64.urlsafe_b64encode(message.as_bytes()).decode("ascii")


def _decode(data: str) -> str:
    try:
        return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode("utf-8", "replace")
    except ValueError as exc:
        raise BadReply("a message body is not base64url") from exc


def _plain_text(part: dict) -> str:
    """The first text/plain body in a MessagePart tree, attachments skipped."""
    if part.get("mimeType") == "text/plain" and not part.get("filename"):
        data = (part.get("body") or {}).get("data")
        if data:
            return _decode(data)
    for child in part.get("parts") or []:
        found = _plain_text(child)
        if found:
            return found
    return ""


def parse_message(data: object) -> Message:
    if not isinstance(data, dict) or not isinstance(data.get("id"), str) or not isinstance(data.get("threadId"), str):
        raise BadReply("not a Message resource")
    payload = data.get("payload") or {}
    headers = {str(h.get("name", "")).lower(): str(h.get("value", "")) for h in payload.get("headers") or []}
    return Message(data["id"], data["threadId"], headers.get("from", ""), headers.get("subject", ""),
                   _plain_text(payload) or str(data.get("snippet", "")), tuple(data.get("labelIds") or ()))


class _NotSent(Exception):
    """Connection refused or name not found: nothing was written."""


class _Unknown(Exception):
    """Written, or possibly written, with no usable answer."""


class GmailClient:
    def __init__(self, credentials: Credentials, *, api_url: str = DEFAULT_API_URL, token_url: str = DEFAULT_TOKEN_URL, user_id: str = "me",
                 timeout: float = 10.0, max_retries: int = 3, backoff_base: float = 1.0, sleep: Callable[[float], None] = time.sleep,
                 clock: Callable[[], float] = time.monotonic):
        self._creds = credentials
        self._api = f"{api_url.rstrip('/')}/gmail/v1/users/{urllib.parse.quote(user_id)}"
        self._token_url = token_url
        self.timeout, self.max_retries, self.backoff_base = timeout, max_retries, backoff_base
        self._sleep, self._clock = sleep, clock
        self._token, self._expires = "", 0.0

    def __repr__(self) -> str:
        return f"GmailClient(api={self._api!r})"

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None, **options) -> "GmailClient":
        env = os.environ if environ is None else environ
        options.setdefault("api_url", env.get("GMAIL_API_URL") or DEFAULT_API_URL)
        options.setdefault("token_url", env.get("GMAIL_TOKEN_URL") or DEFAULT_TOKEN_URL)
        return cls(Credentials.from_env(env), **options)

    # -- public

    def send(self, to: str, subject: str, text: str) -> Sent:
        """POST users.messages.send once. A returned id means accepted, not delivered."""
        raw = build_raw(to, subject, text)
        data = self._request("POST", "/messages/send", body={"raw": raw})
        if not isinstance(data, dict) or not isinstance(data.get("id"), str) or not isinstance(data.get("threadId"), str):
            raise SendOutcomeUnknown("the answer to the send was not a Message resource; check the Sent mailbox")
        return Sent(data["id"], data["threadId"])

    def list_messages(self, query: str = "", *, limit: int = 100) -> list[dict]:
        """users.messages.list, following nextPageToken until `limit` ids are held. Each entry has only id and threadId."""
        found: list[dict] = []
        token, seen = "", set()
        while len(found) < limit:
            params = {"maxResults": str(min(500, limit - len(found)))}
            if query:
                params["q"] = query
            if token:
                params["pageToken"] = token
            data = self._request("GET", "/messages?" + urllib.parse.urlencode(params))
            if not isinstance(data, dict):
                raise BadReply("the message list is not an object")
            found.extend(data.get("messages") or [])
            token = data.get("nextPageToken") or ""
            if not token:
                break
            if token in seen:
                raise BadReply("the same page token came back twice")
            seen.add(token)
        return found[:limit]

    def get_message(self, message_id: str) -> Message:
        return parse_message(self._request("GET", f"/messages/{self._id(message_id)}?format=full"))

    def replies(self, thread_id: str) -> list[Message]:
        """The messages of a thread that this account did not send (no SENT label), oldest first as returned."""
        data = self._request("GET", f"/threads/{self._id(thread_id)}?format=full")
        if not isinstance(data, dict) or not isinstance(data.get("messages"), list):
            raise BadReply("not a Thread resource")
        return [m for m in map(parse_message, data["messages"]) if "SENT" not in m.labels]

    # -- internals

    @staticmethod
    def _id(value: str) -> str:
        if not isinstance(value, str) or not _ID.fullmatch(value):
            raise InvalidRequest("not a Gmail id")
        return value

    def _access_token(self) -> str:
        if self._token and self._clock() < self._expires:
            return self._token
        form = {"client_id": self._creds.client_id, "refresh_token": self._creds.refresh_token, "grant_type": "refresh_token"}
        if self._creds.client_secret:
            form["client_secret"] = self._creds.client_secret
        try:
            status, raw = self._once("POST", self._token_url, urllib.parse.urlencode(form).encode(), {"Content-Type": "application/x-www-form-urlencoded"})
        except (_NotSent, _Unknown) as exc:
            raise NetworkError(f"the token endpoint did not answer ({exc})") from None
        data = self._json(raw)
        if status != 200:
            code = data.get("error") if isinstance(data, dict) else None
            code = code if isinstance(code, str) and re.fullmatch(r"[a-z_]{1,40}", code) else "unreadable"
            kind = AuthError if status in (400, 401) else ApiError
            raise kind(f"the token refresh was refused: HTTP {status} ({code})", status, code)
        if not isinstance(data, dict) or not isinstance(data.get("access_token"), str):
            raise BadReply("the token answer has no access_token")
        self._token = data["access_token"]
        lifetime = data.get("expires_in")
        self._expires = self._clock() + max(0, (lifetime if isinstance(lifetime, int) else 0) - 60)
        return self._token

    def _request(self, method: str, path: str, *, body: dict | None = None):
        sending = method == "POST"
        payload = json.dumps(body).encode() if body is not None else None
        attempt, refreshed = 0, False
        while True:
            headers = {"Authorization": "Bearer " + self._access_token(), "Accept": "application/json"}
            if payload is not None:
                headers["Content-Type"] = "application/json"
            try:
                status, raw = self._once(method, self._api + path, payload, headers)
            except _Unknown as exc:
                if sending:
                    raise SendOutcomeUnknown(f"no usable answer to the send ({exc}); check the Sent mailbox before sending again") from None
                status, raw, why = 0, b"", str(exc)
            except _NotSent as exc:
                status, raw, why = 0, b"", str(exc)
            else:
                why = f"HTTP {status}"
            if status == 200:
                data = self._json(raw)
                if data is None and not sending:
                    raise BadReply("the answer is not JSON")
                return data
            reason, text = self._error_of(raw)
            if status == 401 and not refreshed:
                refreshed, self._token = True, ""
                continue
            if status == 401:
                raise AuthError("a freshly issued access token was refused", status, reason)
            limited = status == 429 or (status == 403 and reason in RATE_REASONS)
            if status >= 500 and sending:
                raise SendOutcomeUnknown(f"HTTP {status} to the send; check the Sent mailbox before sending again")
            if not (limited or status >= 500 or status == 0):
                raise ApiError(f"Gmail refused the request: HTTP {status} {reason}: {text}", status, reason)
            if attempt >= self.max_retries:
                if limited:
                    raise RateLimited(f"rate limited after {attempt + 1} tries", status, reason)
                if status:
                    raise ApiError(f"Gmail answered HTTP {status} on every try", status, reason)
                raise NetworkError(f"Gmail unreachable after {attempt + 1} tries ({why})")
            delay = self.backoff_base * 2 ** attempt
            log.warning("gmail retry %d in %.1fs: %s", attempt + 1, delay, why)
            self._sleep(delay)
            attempt += 1

    def _once(self, method: str, url: str, data: bytes | None, headers: dict) -> tuple[int, bytes]:
        request = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                return response.status, response.read()
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, exc.read()
            except (OSError, http.client.HTTPException):
                raise _Unknown("error body lost") from None
            finally:
                exc.close()
        except urllib.error.URLError as exc:
            if isinstance(exc.reason, (ConnectionRefusedError, socket.gaierror)):
                raise _NotSent(type(exc.reason).__name__) from None
            raise _Unknown(type(exc.reason).__name__) from None
        except (OSError, http.client.HTTPException) as exc:
            raise _Unknown(type(exc).__name__) from None

    @staticmethod
    def _json(raw: bytes):
        try:
            return json.loads(raw.decode("utf-8"))
        except ValueError:
            return None

    def _error_of(self, raw: bytes) -> tuple[str, str]:
        """(reason, message) from the documented {"error": {"errors": [{"reason"}], "message"}} body."""
        data = self._json(raw)
        error = data.get("error") if isinstance(data, dict) else None
        if not isinstance(error, dict):
            return "", "no readable error body"
        errors = error.get("errors")
        reason = str(errors[0].get("reason", "")) if isinstance(errors, list) and errors and isinstance(errors[0], dict) else ""
        text = str(error.get("message", ""))
        for secret in (self._token, self._creds.refresh_token, self._creds.client_secret):
            if secret:
                text = text.replace(secret, "<redacted>")
        return reason[:60], text[:200]
