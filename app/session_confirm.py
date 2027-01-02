"""Ask someone to confirm a session by text and email, then mark it from their "yes" or "no" text with one automated reply.

Uses app.sms (Twilio), app.messaging_inbound (signed inbound webhook, STOP list) and app.gmail. Run against stand-in servers only
(scripts/session_confirm_demo.py, tests/test_session_confirm.py); see docs/session-confirm.md.

    python -m app.session_confirm      # a small HTTP service, settings from the environment
"""
from __future__ import annotations

import hmac
import json
import logging
import os
import re
import sqlite3
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable, Mapping
from xml.sax.saxutils import escape

from app import gmail, sms
from app.messaging_inbound import GuardedSmsSender, InboundResult, OptedOut, SqliteOptOutStore, handle_twilio_inbound

log = logging.getLogger("app.session_confirm")

ANSWERS = {"YES": "confirmed", "NO": "declined"}
REPLIES = {"confirmed": "Thanks, your session is confirmed.", "declined": "Got it, your session is not confirmed. We will be in touch."}
INBOUND_PATH = "/twilio/inbound"
# an unanswered question closes after this long, so the next one to that number can be asked
OPEN_SECONDS = 5 * 24 * 3600
# a row still "sending" after this long was left by a stopped process: what happened is not known
SENDING_SECONDS = 300


class SessionError(ValueError):
    """The request was refused before anything was sent."""


class SessionService:
    def __init__(self, sender: sms.SmsSender, mail: gmail.GmailClient, auth_token: str, db_path: str = ":memory:", now: Callable[[], float] = time.time):
        self._now = now
        self.optouts = SqliteOptOutStore(db_path)
        self._texts = GuardedSmsSender(sender, self.optouts)
        self._mail = mail
        self._auth_token = auth_token
        self._db = sqlite3.connect(db_path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock, self._db:
            self._db.execute("create table if not exists sessions (id text primary key, phone text not null, email text not null, "
                             "starts text not null, status text not null, sms text not null, mail text not null, thread_id text not null, asked real not null default 0)")
            if "asked" not in [c[1] for c in self._db.execute("pragma table_info(sessions)")]:
                # a file from before questions closed by age: its open ones count from now
                self._db.execute("alter table sessions add column asked real not null default 0")
                self._db.execute("update sessions set asked = ?", (self._now(),))
            # One open question per number, so a "yes" can only mean one session.
            self._db.execute("create unique index if not exists one_pending_per_phone on sessions (phone) where status = 'pending'")
            self._db.execute("create table if not exists answered (message_sid text primary key)")

    def get(self, session_id: str) -> dict | None:
        with self._lock:
            row = self._db.execute("select * from sessions where id = ?", (session_id,)).fetchone()
        return dict(row) if row else None

    def _expire(self, phone: str) -> None:
        """Called under the lock: the open question of this number is closed once it is too old to mean anything."""
        self._db.execute("update sessions set status = 'expired' where phone = ? and status = 'pending' and asked < ?", (phone, self._now() - OPEN_SECONDS))

    def cancel(self, session_id: str) -> dict | None:
        """Close an open question by hand, for a session that moved or a request that went wrong. An answered one is left as it is."""
        with self._lock, self._db:
            self._db.execute("update sessions set status = 'cancelled' where id = ? and status = 'pending'", (session_id,))
        return self.get(session_id)

    def _set(self, session_id: str, **values) -> None:
        sets = ", ".join(f"{name} = ?" for name in values)
        with self._lock, self._db:
            self._db.execute(f"update sessions set {sets} where id = ?", (*values.values(), session_id))

    def request_confirmation(self, session_id: str, phone: str, email: str, starts: str) -> dict:
        """Send the text and the email once. Asking again for the same session id returns the record and sends nothing."""
        if not isinstance(session_id, str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,80}", session_id):
            raise SessionError("session_id must be 1 to 80 letters, digits, dot, dash or underscore")
        if not isinstance(starts, str) or not re.fullmatch(r"[^\r\n]{1,80}", starts):
            raise SessionError("starts must be one line of text, at most 80 characters")
        sms.validate_to(phone)
        text = f"Confirm your session on {starts}. Reply YES to confirm or NO to decline."
        gmail.build_raw(email, "Confirm your session", text)      # refuse a bad address before the text goes out
        existing = self.get(session_id)
        if existing:
            if (existing["phone"], existing["email"], existing["starts"]) != (phone, email, starts):
                raise SessionError("that session_id was already used with other details")
            with self._lock, self._db:
                left = self._db.execute("update sessions set sms = case sms when 'sending' then 'unknown' else sms end, mail = case mail when 'sending' then 'unknown' else mail end "
                                        "where id = ? and (sms = 'sending' or mail = 'sending') and asked < ?", (session_id, self._now() - SENDING_SECONDS)).rowcount
            return self.get(session_id) if left else existing
        try:
            with self._lock, self._db:
                self._expire(phone)
                self._db.execute("insert into sessions values (?, ?, ?, ?, 'pending', 'sending', 'sending', '', ?)", (session_id, phone, email, starts, self._now()))
        except sqlite3.IntegrityError:
            existing = self.get(session_id)
            if existing:
                return existing
            raise SessionError("that number already has a session waiting for an answer") from None

        try:
            self._texts.send(phone, text, idempotency_key=f"confirm-{session_id}")
            by_text = "sent"
        except OptedOut:
            by_text = "opted_out"
        except sms.SendOutcomeUnknown:
            by_text = "unknown"
        except sms.SmsError as exc:
            log.error("confirmation text failed session=%s: %s", session_id, exc)
            by_text = "failed"

        thread_id = ""
        try:
            thread_id = self._mail.send(email, "Confirm your session", text + "\n\nThe YES or NO goes by text message.").thread_id
            by_mail = "sent"
        except gmail.SendOutcomeUnknown:
            by_mail = "unknown"
        except gmail.GmailError as exc:
            log.error("confirmation email failed session=%s: %s", session_id, exc)
            by_mail = "failed"

        self._set(session_id, sms=by_text, mail=by_mail, thread_id=thread_id)
        record = self.get(session_id)
        if by_text in ("failed", "opted_out") and by_mail == "failed":
            # Certainly nothing went out: forget the row so the same request can be made again.
            with self._lock, self._db:
                self._db.execute("delete from sessions where id = ? and status = 'pending'", (session_id,))
            record["status"] = "not_sent"
        return record

    def email_replies(self, session_id: str) -> list[dict]:
        """What came back on the confirmation email. Shown to a person; it does not change the session."""
        record = self.get(session_id)
        if not record or not record["thread_id"]:
            return []
        return [{"from": m.sender, "text": m.text} for m in self._mail.replies(record["thread_id"])]

    def inbound_text(self, url: str, form: Mapping[str, str], signature: str | None) -> InboundResult:
        """The Twilio webhook. Signature first; STOP and HELP as before; then YES or NO for the one pending session."""
        result = handle_twilio_inbound(self.optouts, self._auth_token, url, form, signature)
        if result.status != 200 or result.action in ("opted_out", "already_opted_out", "help"):
            return result
        answer = ANSWERS.get(form.get("Body", "").strip().rstrip(".!").upper())
        if not answer:
            return InboundResult(200, "ignored")
        phone, message_sid = form["From"], form["MessageSid"]
        with self._lock, self._db:
            if not self._db.execute("insert or ignore into answered values (?)", (message_sid,)).rowcount:
                return InboundResult(200, "replayed")
            self._expire(phone)
            row = self._db.execute("select id from sessions where phone = ? and status = 'pending'", (phone,)).fetchone()
            if not row:
                return InboundResult(200, "ignored")
            self._db.execute("update sessions set status = ? where id = ?", (answer, row["id"]))
        try:
            self._texts.send(phone, REPLIES[answer], idempotency_key=f"reply-{message_sid}")
        except (sms.SmsError, OptedOut) as exc:
            # The answer is recorded either way; a reply that may have gone is not repeated.
            log.error("automated reply not confirmed session=%s: %s", row["id"], exc)
        return InboundResult(200, answer)


def make_server(service: SessionService, service_token: str, public_url: str = "", port: int = 0) -> ThreadingHTTPServer:
    """POST /confirm-session, POST /sessions/<id>/cancel and GET /sessions/<id> need the bearer token; POST /twilio/inbound needs Twilio's signature."""
    if not service_token:
        raise ValueError("a service token is required")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _send(self, status: int, body, content_type: str = "application/json"):
            data = (body if isinstance(body, str) else json.dumps(body)).encode()
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _authorised(self) -> bool:
            given = self.headers.get("Authorization", "").encode("utf-8", "replace")
            return hmac.compare_digest(given, f"Bearer {service_token}".encode())

        def _body(self) -> bytes | None:
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                return None
            return self.rfile.read(length) if 0 <= length <= 65536 else None

        def do_GET(self):
            if not self._authorised():
                return self._send(401, {"error": "unauthorized"})
            record = service.get(self.path.removeprefix("/sessions/")) if self.path.startswith("/sessions/") else None
            if not record:
                return self._send(404, {"error": "not found"})
            try:
                record["email_replies"] = service.email_replies(record["id"])
            except gmail.GmailError as exc:
                record["email_replies_error"] = type(exc).__name__
            self._send(200, record)

        def do_POST(self):
            raw = self._body()
            if raw is None:
                return self._send(400, {"error": "bad length"})
            if self.path == INBOUND_PATH:
                form = dict(urllib.parse.parse_qsl(raw.decode("utf-8", "replace"), keep_blank_values=True))
                url = (public_url or f"http://{self.headers.get('Host', '')}") + INBOUND_PATH
                result = service.inbound_text(url, form, self.headers.get("X-Twilio-Signature"))
                message = f"<Message>{escape(result.reply)}</Message>" if result.reply else ""
                return self._send(result.status, f"<Response>{message}</Response>", "text/xml")
            cancel = re.fullmatch(r"/sessions/([A-Za-z0-9._-]{1,80})/cancel", self.path)
            if cancel:
                if not self._authorised():
                    return self._send(401, {"error": "unauthorized"})
                record = service.cancel(cancel.group(1))
                if not record:
                    return self._send(404, {"error": "not found"})
                return self._send(200 if record["status"] == "cancelled" else 409, record)
            if self.path != "/confirm-session":
                return self._send(404, {"error": "not found"})
            if not self._authorised():
                return self._send(401, {"error": "unauthorized"})
            try:
                data = json.loads(raw)
                record = service.request_confirmation(data["session_id"], data["phone"], data["email"], data["starts"])
            except (KeyError, TypeError):
                return self._send(400, {"error": "session_id, phone, email and starts are required"})
            except ValueError as exc:       # bad JSON, or a refusal from the service, sms or gmail validators
                return self._send(400, {"error": str(exc)})
            self._send(502 if record["status"] == "not_sent" else 200, record)

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def main() -> None:  # pragma: no cover - wiring only
    env = os.environ
    sender = sms.SmsSender.from_env(base_url=env.get("TWILIO_BASE_URL") or sms.DEFAULT_BASE_URL)
    service = SessionService(sender, gmail.GmailClient.from_env(), env["TWILIO_AUTH_TOKEN"], env.get("SESSION_DB", "sessions.db"))
    server = make_server(service, env["SESSION_SERVICE_TOKEN"], env.get("PUBLIC_URL", "").rstrip("/"), int(env.get("PORT", "8085")))
    log.warning("listening on 127.0.0.1:%d", server.server_address[1])
    server.serve_forever()


if __name__ == "__main__":  # pragma: no cover
    main()
