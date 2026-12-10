"""A stand-in TikTok Shop Partner API on 127.0.0.1, for tests: Get Order List, Search Products, Get Authorized Shops and the token refresh.

It speaks real HTTP to the connector and implements what the saved pages describe (docs/MARKETPLACE_SOURCES.md):
  * every API call needs `app_key`, `timestamp` (seconds, from 5 minutes before to 30 seconds after now) and `sign` in the query and the access token in
    the `x-tts-access-token` header; `sign` is the lowercase hex HMAC-SHA256, keyed with the app secret, of: secret + path + the query parameters except
    `sign` and `access_token` sorted by name as name + value + the exact body bytes + secret;
  * `POST /order/202309/orders/search`: `shop_cipher`, `page_size` 1 to 100 and `page_token` in the query, `create_time_ge` and `create_time_lt` (Unix seconds,
    on or after, before) in the JSON body; the answer is `{"code": 0, "message": "Success", "data": {"orders", "next_page_token", "total_count"}}`;
  * `POST /product/202502/products/search` with a `page_size` of at least 1 and a `shop_cipher`;
  * `GET /authorization/202309/shops` (no `shop_cipher`);
  * `GET /api/v2/token/refresh` on the auth host with `app_key`, `app_secret`, `refresh_token` and `grant_type=refresh_token`.
An error is `{"code": 105002, "message": "...", "request_id": "..."}`; 105002 is an expired access token, 106001 a bad signature, 36009004 the reused
validation code, 36009002 a rate limit.

It is a stand-in written from documentation, not a recording of TikTok Shop. Its own choices, marked UNVERIFIED in the sources page: the HTTP status of an
error (401 for an expired token, 200 for the others), that a refresh token is spent by a refresh, the lifetimes (7 days, 1 year), the page token's spelling, the
ordering of the list and the numbers of a rate limit. It computes the signature itself, in its own code, so a wrong secret, path, parameter, body byte or
timestamp is refused.
"""
from __future__ import annotations

import hashlib
import hmac
import json
from datetime import datetime, timezone
from typing import Any, Callable

from .fake_http import Answer, FakeHTTP, Seen

PAGE_MAX = 100
ACCESS_LIFETIME = 7 * 86400
REFRESH_LIFETIME = 365 * 86400
PATHS = ("/order/202309/orders/search", "/product/202502/products/search", "/authorization/202309/shops", "/api/v2/token/refresh")


def _err(code: int, message: str, status: int = 200) -> Answer:
    return status, {}, {"code": code, "message": message, "request_id": "stand-in-request"}


def _ok(data: dict) -> Answer:
    return 200, {}, {"code": 0, "message": "Success", "request_id": "stand-in-request", "data": data}


class FakeTikTokShop(FakeHTTP):
    def __init__(self, *, app_key: str, app_secret: str, shop_cipher: str, access_token: str,
                 refresh_token: str, now: Callable[[], datetime] | None = None):
        super().__init__()
        self.app_key, self.app_secret, self.shop_cipher = app_key, app_secret, shop_cipher
        self._now = now or (lambda: datetime.now(timezone.utc))
        #: token -> epoch second it stops working
        self.access: dict[str, int] = {access_token: int(self._now().timestamp()) + ACCESS_LIFETIME}
        self.refresh_tokens: set[str] = {refresh_token}
        self.orders: list[dict[str, Any]] = []
        self.page_cap = PAGE_MAX
        self.refreshes = 0
        self.total_count_lies_by = 0

    def add_order(self, order_id: str, created: int, *, status: str = "AWAITING_SHIPMENT", total: str = "10.00", currency: str = "PHP",
                  units: int = 1, cancelled_units: int = 0) -> dict:
        """One line item per unit, as the Order API overview's example shows; `cancelled_units` of them carry display_status CANCELLED."""
        lines = [{"id": "%s-%d" % (order_id, i), "sku_id": "sku-1", "product_id": "p-1", "display_status": "CANCELLED" if i < cancelled_units else status,
                  "currency": currency, "sale_price": total} for i in range(units)]
        order = {"id": order_id, "status": status, "create_time": created, "update_time": created, "payment": {"currency": currency, "total_amount": total,
                 "sub_total": total}, "line_items": lines}
        with self._lock:
            self.orders.append(order)
        return order

    # ------------------------------------------------------------------ serving

    def _sign_ok(self, seen: Seen) -> bool:
        keys = sorted(k for k in seen.query if k not in ("sign", "access_token"))
        text = self.app_secret.encode() + seen.path.encode() + "".join(k + seen.query[k] for k in keys).encode() + seen.body + self.app_secret.encode()
        want = hmac.new(self.app_secret.encode(), text, hashlib.sha256).hexdigest()
        return hmac.compare_digest(want, seen.query.get("sign", ""))

    def answer(self, seen: Seen) -> Answer:
        q = seen.query
        if seen.path not in PATHS:
            return _err(36009004, "Invalid API path", 404)
        if seen.path == "/api/v2/token/refresh":
            return self._refresh(q)
        if q.get("app_key") != self.app_key:
            return _err(36009004, "Invalid credentials. Invalid app_key query parameter.")
        try:
            stamp = int(q.get("timestamp", ""))
        except ValueError:
            return _err(36009004, "Invalid timestamp. The value of the timestamp query parameter must not be lesser than 0.")
        drift = stamp - int(self._now().timestamp())
        if drift < -300 or drift > 30:
            return _err(36009004, "Invalid timestamp. The value of the timestamp query parameter must not be earlier than 5 minutes before the current time.")
        if "sign" not in q:
            return _err(36009004, "Invalid credentials. Missing credentials, signature")
        if not self._sign_ok(seen):
            return _err(106001, "Invalid credentials. The sign query parameter is invalid.")
        token = seen.headers.get("x-tts-access-token", "")
        expires = self.access.get(token)
        if expires is None:
            return _err(36009004, "Invalid credentials. The x-tts-access-token header is invalid.")
        if expires <= int(self._now().timestamp()):
            return _err(105002, "Expired credentials. The access_token or x-tts-access-token header has expired.", 401)
        if seen.path == "/authorization/202309/shops":
            if "shop_cipher" in q:
                return _err(36009004, "Unexpected identifier. The shop_cipher query parameter is not required for this request.")
            return _ok({"shops": [{"id": "7000", "name": "stand-in shop", "region": "PH", "seller_type": "LOCAL", "cipher": self.shop_cipher, "code": "PHLOCAL"}]})
        if "shop_cipher" not in q:
            return _err(106013, "Missing identifier. The shop_cipher query parameter is required to identify the target shop.")
        if q["shop_cipher"] != self.shop_cipher:
            return _err(36009004, "Invalid identifier. The shop_cipher query parameter is invalid.")
        if seen.path == "/product/202502/products/search":
            return self._products(q)
        return self._orders(q, seen.body)

    def _refresh(self, q: dict[str, str]) -> Answer:
        if q.get("app_key") != self.app_key or q.get("app_secret") != self.app_secret or q.get("grant_type") != "refresh_token":
            return _err(36009004, "Invalid credentials. Invalid app_key query parameter.")
        token = q.get("refresh_token", "")
        if token not in self.refresh_tokens:
            return _err(105002, "Expired credentials. The refresh token is invalid or has expired.")
        self.refresh_tokens.discard(token)
        self.refreshes += 1
        access, refresh = "access-%d" % (self.refreshes + 1), "refresh-%d" % (self.refreshes + 1)
        now = int(self._now().timestamp())
        self.access[access] = now + ACCESS_LIFETIME
        self.refresh_tokens.add(refresh)
        return _ok({"access_token": access, "access_token_expire_in": now + ACCESS_LIFETIME, "refresh_token": refresh,
                    "refresh_token_expire_in": now + REFRESH_LIFETIME, "open_id": "7010736057180325637", "seller_name": "stand-in shop",
                    "seller_base_region": "PH", "user_type": 0, "granted_scopes": ["seller.order.info", "seller.product.basic"]})

    def _products(self, q: dict[str, str]) -> Answer:
        try:
            size = int(q.get("page_size", ""))
        except ValueError:
            return _err(36009004, "page_size is required")
        if not 1 <= size <= PAGE_MAX:
            return _err(36009004, "page_size must be 1 to 100")
        return _ok({"products": [], "total_count": 0, "next_page_token": ""})

    def _orders(self, q: dict[str, str], raw: bytes) -> Answer:
        try:
            size = int(q.get("page_size", ""))
        except ValueError:
            return _err(36009004, "page_size is required")
        if not 1 <= size <= PAGE_MAX:
            return _err(36009004, "page_size must be 1 to 100")
        try:
            body = json.loads(raw or b"{}")
        except ValueError:
            return _err(36009004, "The request body is not JSON")
        lo, hi = body.get("create_time_ge"), body.get("create_time_lt")
        if (lo is not None and not isinstance(lo, int)) or (hi is not None and not isinstance(hi, int)):
            return _err(36009004, "create_time_ge and create_time_lt must be Unix seconds")
        if q.get("sort_field", "create_time") != "create_time" or q.get("sort_order", "ASC") not in ("ASC", "DESC"):
            return _err(36009004, "unsupported sort")
        rows = [o for o in self.orders if (lo is None or o["create_time"] >= lo) and (hi is None or o["create_time"] < hi)
                and (not body.get("order_status") or o["status"] == body["order_status"])]
        rows.sort(key=lambda o: (o["create_time"], o["id"]), reverse=q.get("sort_order") == "DESC")
        offset = 0
        if q.get("page_token"):
            token = q["page_token"]
            if not token.startswith("tok-") or not token[4:].isdigit():
                return _err(36009004, "page_token is not valid")
            offset = int(token[4:])
        size = min(size, self.page_cap)
        page = rows[offset: offset + size]
        more = offset + size < len(rows)
        return _ok({"orders": page, "next_page_token": "tok-%d" % (offset + size) if more else "", "total_count": len(rows) + self.total_count_lies_by})
