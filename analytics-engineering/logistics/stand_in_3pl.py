"""A stand-in 3PL sender for tests. It is NOT a real provider.

It behaves the way webhook senders are documented to behave: it signs "<timestamp>.<body>" with HMAC-SHA256, puts a stable delivery id in a header,
retries a delivery that gets a 5xx or a timeout with the SAME delivery id, and may deliver the same event twice or out of order (at least once delivery).
It does not reproduce any one provider's header names, backoff schedule or payload shape.
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request

from webhook_receiver import sign


class StandIn3PL:
    def __init__(self, url: str, secret: str, retries: int = 3, backoff: float = 0.05):
        self.url, self.secret, self.retries, self.backoff = url, secret, retries, backoff
        self.log: list[tuple[str, int]] = []  # (delivery_id, http status) for every attempt
        self.last_body = ""

    def post_raw(self, delivery_id: str, body: bytes, timestamp: str | None = None, signature: str | None = None) -> int:
        ts = timestamp or str(int(time.time()))
        req = urllib.request.Request(self.url, data=body, method="POST", headers={
            "Content-Type": "application/json", "X-Delivery-Id": delivery_id, "X-Timestamp": ts,
            "X-Signature": signature if signature is not None else sign(self.secret, ts, body)})
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                code, self.last_body = r.status, r.read().decode()
        except urllib.error.HTTPError as e:
            code, self.last_body = e.code, e.read().decode()
        except (urllib.error.URLError, TimeoutError):
            code = 0
        self.log.append((delivery_id, code))
        return code

    def deliver(self, delivery_id: str, event: dict) -> int:
        body = json.dumps(event).encode()
        code = 0
        for attempt in range(self.retries + 1):
            code = self.post_raw(delivery_id, body)
            if 200 <= code < 300 or 400 <= code < 500:  # 4xx is final, as senders document it
                return code
            time.sleep(self.backoff * (2 ** attempt))
        return code
