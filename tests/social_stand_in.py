"""Stand-in Bluesky and Pinterest over real HTTP on 127.0.0.1, written from the same public pages as the two clients.

Bluesky: createSession with a handle and app password, uploadBlob, createRecord. Pinterest: the token endpoint with HTTP Basic (handing back a new refresh token
each time, as a rotating one does) and creating a Pin. It is also an image host: /img/small.png, /img/big.png (over Bluesky's limit), and with
`images_down` no answer at all. Nothing else is served.
"""
from __future__ import annotations

import base64
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs


class SocialStandIn:
    def __init__(self, *, app_password: str = "app-pass", client_id: str = "id", client_secret: str = "secret"):
        self.app_password = app_password
        self.basic = "Basic " + base64.b64encode(("%s:%s" % (client_id, client_secret)).encode()).decode()
        self.bluesky_records: list[dict] = []
        self.pins: list[dict] = []
        self.refresh_tokens_seen: list[str] = []
        self.refuse_pins = False
        self.images_down = False
        #: A status to answer with AFTER the post has been made, as a gateway that fails on the way back does; `token_status` fails before anything is made.
        self.answer_after_post: int | None = None
        self.token_status: int | None = None
        #: Paths that get no answer at all: the connection is closed. A create call has made the post by then, any other call has done nothing.
        self.lost: set[str] = set()
        #: While set to an unset event, a token request waits for it: a network that takes the request and does not answer.
        self.token_gate: threading.Event | None = None
        self.token_asked = 0
        self._tokens = 1
        stand = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _say(self, status: int, body: dict) -> None:
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                sizes = {"/img/small.png": 100, "/img/big.png": 1_000_001}
                if stand.images_down:
                    self.close_connection = True
                    return None
                if self.path not in sizes:
                    return self._say(404, {"error": "not found"})
                self.send_response(200)
                self.send_header("Content-Type", "image/png")
                self.send_header("Content-Length", str(sizes[self.path]))
                self.end_headers()
                try:
                    self.wfile.write(bytes(sizes[self.path]))
                except ConnectionError:
                    pass  # the reader stops once it has read more than it takes
                return None

            def do_POST(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
                auth = self.headers.get("Authorization", "")
                if self.path in stand.lost and self.path not in ("/xrpc/com.atproto.repo.createRecord", "/v5/pins"):
                    self.close_connection = True
                    return None
                if self.path == "/xrpc/com.atproto.server.createSession":
                    asked = json.loads(raw)
                    if asked.get("password") != stand.app_password:
                        return self._say(401, {"error": "AuthenticationRequired"})
                    return self._say(200, {"accessJwt": "access", "refreshJwt": "refresh", "did": "did:plc:stand-in"})
                if self.path == "/xrpc/com.atproto.repo.uploadBlob":
                    if auth != "Bearer access":
                        return self._say(401, {"error": "InvalidToken"})
                    return self._say(200, {"blob": {"$type": "blob", "mimeType": self.headers.get("Content-Type"), "size": len(raw)}})
                if self.path == "/xrpc/com.atproto.repo.createRecord":
                    if auth != "Bearer access":
                        return self._say(401, {"error": "InvalidToken"})
                    stand.bluesky_records.append(json.loads(raw)["record"])
                    if self.path in stand.lost:
                        self.close_connection = True
                        return None
                    if stand.answer_after_post:
                        return self._say(stand.answer_after_post, {"error": "UpstreamFailure"})
                    return self._say(200, {"uri": "at://did:plc:stand-in/app.bsky.feed.post/%d" % len(stand.bluesky_records)})
                if self.path == "/v5/oauth/token":
                    stand.token_asked += 1
                    if stand.token_gate is not None:
                        stand.token_gate.wait(30)
                    if auth != stand.basic:
                        return self._say(401, {"code": 2, "message": "Authentication failed"})
                    if stand.token_status:
                        return self._say(stand.token_status, {"code": 1, "message": "Something went wrong"})
                    stand.refresh_tokens_seen.append(parse_qs(raw.decode()).get("refresh_token", [""])[0])
                    stand._tokens += 1
                    return self._say(200, {"access_token": "pina", "refresh_token": "r-%d" % stand._tokens})
                if self.path == "/v5/pins":
                    if auth != "Bearer pina" or stand.refuse_pins:
                        return self._say(403, {"code": 3, "message": "Not authorized to access the board"})
                    stand.pins.append(json.loads(raw))
                    if self.path in stand.lost:
                        self.close_connection = True
                        return None
                    if stand.answer_after_post:
                        return self._say(stand.answer_after_post, {"code": 1, "message": "Something went wrong"})
                    return self._say(201, {"id": str(900 + len(stand.pins))})
                return self._say(404, {"error": "not found"})

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = "http://127.0.0.1:%d" % self._server.server_address[1]
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()

    def __enter__(self) -> "SocialStandIn":
        return self

    def __exit__(self, *exc) -> None:
        self.close()
