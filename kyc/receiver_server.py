"""Run the webhook receiver as a small HTTP server (standard library only).

    SUMSUB_WEBHOOK_SECRET=<webhook secret> python receiver_server.py --port 8099 --db kyc.sqlite

POST /webhooks/sumsub takes the vendor's call; the answer code comes from Receiver.handle.
"""
from __future__ import annotations

import argparse
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from sumsubkit import Receiver, Store


def make_server(receiver: Receiver, port: int = 0) -> ThreadingHTTPServer:
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            n = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(n) if n else b""
            if self.path != "/webhooks/sumsub":
                code, text = 404, "no such route"
            else:
                code, text = receiver.handle(dict(self.headers), raw)
            out = text.encode()
            self.send_response(code)
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

    return ThreadingHTTPServer(("127.0.0.1", port), H)


def serve_in_thread(receiver: Receiver):
    server = make_server(receiver)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}/webhooks/sumsub"


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8099)
    ap.add_argument("--db", default="kyc.sqlite")
    a = ap.parse_args()
    # The secret comes from the environment so it never shows in a process list or a shell history.
    secret = os.environ.get("SUMSUB_WEBHOOK_SECRET")
    if not secret:
        raise SystemExit("set SUMSUB_WEBHOOK_SECRET to the webhook secret key")
    make_server(Receiver(Store(a.db), secret), a.port).serve_forever()
