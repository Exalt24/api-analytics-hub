"""A stand-in Sumsub server on 127.0.0.1, written from the saved vendor pages in docs/vendor-contract/sumsub/.

It checks the request signature and the one minute timestamp window, creates applicants, finds them by
externalUserId, reports a review status and can send signed webhooks. Where the saved pages are silent
(the answer to a repeated externalUserId, the 429 body) the stand-in picks the common choice and says so
in kyc/README.md. It can also misbehave on purpose: fail the next N calls, or create an applicant and then
drop the connection before answering.
"""
from __future__ import annotations

import json
import re
import secrets
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from sumsubkit.signing import payload_digest, request_signature


class StandIn:
    def __init__(self, app_token="tok", secret="shh", clock=None):
        self.app_token = app_token
        self.secret = secret
        import time
        self.clock = clock or time.time
        self.applicants: dict[str, dict] = {}
        self.by_external: dict[str, str] = {}
        self.faults: list = []           # items: ("status", 500) | ("drop_after_create",)
        self.seen_ts: list[int] = []
        self.requests = 0
        self.lock = threading.Lock()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def start(self):
        self.thread.start()
        return self

    def stop(self):
        self.server.shutdown()
        self.server.server_close()

    def set_review(self, applicant_id, status, answer=None, reject_type=None, labels=()):
        review = self.applicants[applicant_id]["review"]
        review["reviewStatus"] = status
        review["reviewResult"] = {"reviewAnswer": answer, "reviewRejectType": reject_type,
                                  "rejectLabels": list(labels)} if answer else None

    def _handler(self):
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):  # quiet
                pass

            def _reply(self, status, doc):
                raw = json.dumps(doc).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _auth(self, method, body):
                tok = self.headers.get("X-App-Token")
                ts = self.headers.get("X-App-Access-Ts", "")
                sig = self.headers.get("X-App-Access-Sig", "")
                if tok != outer.app_token or not ts.isdigit():
                    return False
                if abs(int(ts) - int(outer.clock())) > 60:
                    return False
                want = request_signature(outer.secret, int(ts), method, self.path, body)
                outer.seen_ts.append(int(ts))
                return secrets.compare_digest(want, sig)

            def _serve(self, method):
                n = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(n) if n else b""
                with outer.lock:
                    outer.requests += 1
                    fault = outer.faults.pop(0) if outer.faults and outer.faults[0][0] == "status" else None
                if fault:
                    return self._reply(fault[1], {"description": "injected fault"})
                if not self._auth(method, body):
                    return self._reply(401, {"description": "bad signature or timestamp"})
                path = self.path.split("?")[0]
                if method == "POST" and path == "/resources/applicants":
                    return self._create(body)
                m = re.fullmatch(r"/resources/applicants/-;externalUserId=([^/]+)/one", path)
                if method == "GET" and m:
                    aid = outer.by_external.get(m.group(1))
                    return self._reply(200, outer.applicants[aid]) if aid else self._reply(404, {"description": "not found"})
                m = re.fullmatch(r"/resources/applicants/([0-9a-z]+)/status", path)
                if method == "GET" and m:
                    app = outer.applicants.get(m.group(1))
                    return self._reply(200, app["review"]) if app else self._reply(404, {"description": "not found"})
                return self._reply(404, {"description": "no such route"})

            def _create(self, body):
                level = re.search(r"levelName=([^&]+)", self.path)
                doc = json.loads(body or b"{}")
                ext = doc.get("externalUserId")
                if not level or not ext:
                    return self._reply(400, {"description": "levelName and externalUserId are required"})
                with outer.lock:
                    if ext in outer.by_external:
                        return self._reply(409, {"description": "applicant already exists"})
                    aid = secrets.token_hex(12)
                    outer.by_external[ext] = aid
                    outer.applicants[aid] = {"id": aid, "externalUserId": ext, "email": doc.get("email"),
                                             "review": {"reviewStatus": "init", "levelName": level.group(1)}}
                    drop = bool(outer.faults and outer.faults[0] == ("drop_after_create",))
                    if drop:
                        outer.faults.pop(0)
                if drop:
                    self.close_connection = True
                    self.connection.close()
                    return
                self._reply(201, outer.applicants[aid])

            def do_GET(self):
                self._serve("GET")

            def do_POST(self):
                self._serve("POST")

        return H


def webhook_request(payload: dict, secret: str, alg: str = "HMAC_SHA256_HEX"):
    """Headers and raw body of a signed webhook, as the vendor sends it."""
    raw = json.dumps(payload, separators=(",", ":")).encode()
    return {"Content-Type": "application/json", "X-Payload-Digest": payload_digest(secret, raw, alg),
            "X-Payload-Digest-Alg": alg}, raw


def deliver(url: str, headers: dict, raw: bytes, timeout: float = 5.0) -> int:
    req = urllib.request.Request(url, data=raw, method="POST", headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status
    except urllib.error.HTTPError as exc:
        return exc.code


def deliver_with_resends(url: str, headers: dict, raw: bytes, delays=(0, 0, 0, 0, 0), sleep=lambda s: None):
    """The vendor's rule: 401, 403 and 404 are permanent, anything else non-2xx is resent up to five times."""
    codes = []
    for attempt in range(1 + len(delays)):
        code = deliver(url, headers, raw)
        codes.append(code)
        if 200 <= code < 300 or code in (401, 403, 404) or attempt == len(delays):
            return codes
        sleep(delays[attempt])
    return codes
