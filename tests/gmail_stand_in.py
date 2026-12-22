# LIFESPAN: permanent (stand-in for the Gmail API and Google's token endpoint, used by the gmail and session tests and the demo)
"""A stand-in for the Gmail API routes app/gmail.py calls, on localhost, random port, no network.

    POST /token                                  refresh_token grant
    POST /gmail/v1/users/me/messages/send        {"raw": base64url RFC 2822}
    GET  /gmail/v1/users/me/messages             q, maxResults, pageToken
    GET  /gmail/v1/users/me/messages/{id}        format=full
    GET  /gmail/v1/users/me/threads/{id}         format=full

Error bodies follow the shape on Google's "Resolve errors" page. It was written from the documentation, not from observing the
real service, so it cannot catch a misreading of it.

`faults` is consumed one per Gmail call (not the token call): "401", "403rate", "403policy", "429", "503", "lost", "slow", "malformed".
"lost" on a send accepts the message and then drops the connection.
"""
from __future__ import annotations

import base64
import email
import email.policy
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

USER = "/gmail/v1/users/me"
ERRORS = {
    "401": (401, "authError", "Invalid Credentials"),
    "403rate": (403, "userRateLimitExceeded", "User Rate Limit Exceeded"),
    "403policy": (403, "domainPolicy", "The domain administrators have disabled Gmail apps."),
    "429": (429, "rateLimitExceeded", "Too many requests"),
    "503": (503, "backendError", "Backend Error"),
}


def _b64(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")


class GmailStandIn:
    client_id, client_secret, refresh_token = "client-1", "secret-1", "refresh-1"

    def __init__(self):
        self.faults: list[str] = []
        self.token_refused = False
        self.messages: list[dict] = []
        self.sent: list[email.message.EmailMessage] = []
        self.requests: list[str] = []
        self.tokens = 0
        self.slow_seconds = 0.6
        self._lock = threading.Lock()

    def add_reply(self, thread_id: str, sender: str, text: str, *, multipart: bool = False) -> str:
        return self._store(thread_id, sender, "Re: Confirm your session", text, ["INBOX"], multipart=multipart)

    def _store(self, thread_id, sender, subject, text, labels, *, multipart=False) -> str:
        message_id = "m%04d" % (len(self.messages) + 1)
        headers = [{"name": "From", "value": sender}, {"name": "Subject", "value": subject}]
        plain = {"mimeType": "text/plain", "filename": "", "body": {"data": _b64(text)}}
        payload = {**plain, "headers": headers}
        if multipart:
            html = {"mimeType": "text/html", "filename": "", "body": {"data": _b64("<p>x</p>")}}
            payload = {"mimeType": "multipart/alternative", "headers": headers, "parts": [html, plain]}
        self.messages.append({"id": message_id, "threadId": thread_id or "t" + message_id, "labelIds": labels,
                              "snippet": text[:100], "payload": payload})
        return message_id

    def start(self) -> "GmailStandIn":
        stand_in = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                stand_in._handle(self)

            def do_POST(self):
                stand_in._handle(self)

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()

    @property
    def base_url(self) -> str:
        return "http://127.0.0.1:%d" % self._server.server_address[1]

    def _reply(self, h, status: int, body, raw: bytes | None = None) -> None:
        data = raw if raw is not None else json.dumps(body).encode()
        h.send_response(status)
        h.send_header("Content-Type", "application/json")
        h.send_header("Content-Length", str(len(data)))
        h.end_headers()
        h.wfile.write(data)

    def _error(self, h, status: int, reason: str, text: str) -> None:
        self._reply(h, status, {"error": {"code": status, "message": text, "errors": [{"reason": reason, "message": text}]}})

    def _handle(self, h) -> None:
        url = urlsplit(h.path)
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        raw = h.rfile.read(int(h.headers.get("Content-Length") or 0))
        with self._lock:
            self.requests.append(f"{h.command} {url.path}")
        if url.path == "/token":
            form = {k: v[0] for k, v in parse_qs(raw.decode()).items()}
            good = {"client_id": self.client_id, "client_secret": self.client_secret, "refresh_token": self.refresh_token, "grant_type": "refresh_token"}
            if self.token_refused or form != good:
                return self._reply(h, 400, {"error": "invalid_grant"})
            self.tokens += 1
            return self._reply(h, 200, {"access_token": f"access-{self.tokens}", "expires_in": 3599, "token_type": "Bearer"})
        if h.headers.get("Authorization") != f"Bearer access-{self.tokens}":
            return self._error(h, *ERRORS["401"])
        fault = self.faults.pop(0) if self.faults else None
        if fault in ERRORS:
            return self._error(h, *ERRORS[fault])
        if fault == "malformed":
            return self._reply(h, 200, None, raw=b"{not json")
        if fault == "slow":
            time.sleep(self.slow_seconds)
        if h.command == "POST" and url.path == f"{USER}/messages/send":
            data = json.loads(raw)["raw"]
            message = email.message_from_bytes(base64.urlsafe_b64decode(data), policy=email.policy.default)
            self.sent.append(message)
            message_id = self._store("", "me@example.test", message["Subject"], message.get_content(), ["SENT"])
            if fault == "lost":
                h.close_connection = True
                return
            return self._reply(h, 200, {"id": message_id, "threadId": "t" + message_id, "labelIds": ["SENT"]})
        if fault == "lost":
            h.close_connection = True
            return
        if url.path == f"{USER}/messages":
            wanted = [m for m in self.messages if query.get("q", "") in m["snippet"]]
            start, size = int(query.get("pageToken", 0)), min(int(query.get("maxResults", 100)), 2)     # pages of 2, to exercise paging
            body = {"messages": [{"id": m["id"], "threadId": m["threadId"]} for m in wanted[start:start + size]]}
            if start + size < len(wanted):
                body["nextPageToken"] = str(start + size)
            return self._reply(h, 200, body)
        kind, _, item = url.path.removeprefix(USER + "/").partition("/")
        if kind == "messages":
            found = [m for m in self.messages if m["id"] == item]
            if found:
                return self._reply(h, 200, found[0])
        if kind == "threads":
            found = [m for m in self.messages if m["threadId"] == item]
            if found:
                return self._reply(h, 200, {"id": item, "messages": found})
        self._error(h, 404, "notFound", "Requested entity was not found.")
