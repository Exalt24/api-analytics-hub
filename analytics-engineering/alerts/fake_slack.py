#!/usr/bin/env python
"""A stand-in for a Slack incoming webhook, for tests. It is NOT Slack.

It accepts POST /services/<anything> with a JSON body, applies the two rules of Slack's webhook that matter here (the body must be a JSON object with a non empty `text`
or a non empty `blocks` list; anything else is answered 400 `invalid_payload`), answers 200 `ok`, and appends every accepted message to a JSON lines file so a test can read
what was posted. It was written from Slack's public documentation for incoming webhooks; the real service has more rules (rate limits, block validation, a 403 for a revoked
URL) that are not reproduced here.

    python analytics-engineering/alerts/fake_slack.py --port 9099 --log /tmp/slack_posts.jsonl
"""
from __future__ import annotations

import argparse
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


def make_server(port: int, log: Path, fail_with: int | None = None) -> ThreadingHTTPServer:
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            if fail_with:
                return self._reply(fail_with, "server_error")
            if not self.path.startswith("/services/"):
                return self._reply(404, "no_service")
            try:
                data = json.loads(body)
            except ValueError:
                return self._reply(400, "invalid_payload")
            if not isinstance(data, dict) or not (str(data.get("text") or "").strip() or data.get("blocks")):
                return self._reply(400, "invalid_payload")
            with lock, log.open("a", encoding="utf-8") as f:
                f.write(json.dumps({"path": self.path, "payload": data}) + "\n")
            self._reply(200, "ok")

        def _reply(self, code: int, text: str):
            self.send_response(code)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(text.encode())

        def log_message(self, *args):  # keep test output quiet
            pass

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--port", type=int, default=9099)
    ap.add_argument("--log", default="slack_posts.jsonl")
    args = ap.parse_args()
    srv = make_server(args.port, Path(args.log))
    print(f"stand-in Slack webhook on http://127.0.0.1:{args.port}/services/T000/B000/XXXX, posts go to {args.log}")
    srv.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
