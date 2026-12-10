"""A stand-in Lazada Open Platform on 127.0.0.1, for tests: GetOrders, GetMultipleOrderItems, GetSeller and the token refresh.

It speaks real HTTP to the connector and implements what the saved pages describe (docs/MARKETPLACE_SOURCES.md):
  * every call needs `app_key`, `timestamp` (milliseconds, within 7200 seconds of now), `sign_method` and `sign`; an API call also needs `access_token`.
    `sign` is the UPPERCASE hex HMAC-SHA256, keyed with the app secret, of the API path followed by every other parameter sorted by name as name + value;
  * `GET /orders/get`: `created_after` (or `update_after`) and `created_before` as ISO 8601 with an offset, both inclusive, `sort_by`, `sort_direction`,
    `offset`, `limit` of 1 to 100; the answer is `{"code": "0", "data": {"count", "countTotal", "orders": [...]}}` with every number written as a string;
  * `GET /orders/items/get`: `order_ids` as `[1,2]`, no more than 50, answered `{"data": [{"order_id", "order_number", "order_items": [...]}]}`;
  * `GET /seller/get`;
  * `GET /auth/token/refresh` (the auth host's path): a refresh token for a new access token, a new refresh token and the lifetimes in seconds.
An error is HTTP 200 with `{"code": "IllegalAccessToken", "type": "ISV", "message": "...", "request_id": "..."}`.

It is a stand-in written from documentation, not a recording of Lazada. Its own choices, marked UNVERIFIED in the sources page: the codes `IncompleteSignature`,
`InvalidAppKey`, `InvalidTimestamp` and `ApiCallLimit`, that a refresh token is spent by a refresh, the lifetimes (7 days and 30 days), how the orders answer
orders ties, and that the item currency is the order's. It computes the signature itself, in its own code, so a wrong secret, path, parameter or token is refused.
"""
from __future__ import annotations

import hashlib
import hmac
import re
from datetime import datetime, timezone
from typing import Any, Callable

from .fake_http import Answer, FakeHTTP, Seen

PAGE_MAX = 100
ITEMS_MAX = 50
TIMESTAMP_WINDOW = 7200
ACCESS_LIFETIME = 604800
REFRESH_LIFETIME = 2592000
_ISO = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}[+-]\d{2}:\d{2}$")
_IDS = re.compile(r"^\[\s*\d+(\s*,\s*\d+)*\s*\]$")


def _err(code: str, message: str) -> Answer:
    return 200, {}, {"code": code, "type": "ISV", "message": message, "request_id": "stand-in-request"}


def _moment(text: str) -> datetime:
    return datetime.fromisoformat(text).astimezone(timezone.utc)


class FakeLazada(FakeHTTP):
    def __init__(self, *, app_key: str, app_secret: str, access_token: str, refresh_token: str,
                 now: Callable[[], datetime] | None = None):
        super().__init__()
        self.app_key, self.app_secret = app_key, app_secret
        self._now = now or (lambda: datetime.now(timezone.utc))
        self.access: dict[str, int] = {access_token: int(self._now().timestamp()) + ACCESS_LIFETIME}
        self.refresh_tokens: set[str] = {refresh_token}
        self.orders: list[dict[str, Any]] = []
        self.page_cap = PAGE_MAX
        self.seller_status = "ACTIVE"
        self.refreshes = 0

    def add_order(self, order_id: str, created_at: str, items: list[tuple[str, str]] | None = None, currency: str = "PHP") -> dict:
        """`created_at` is ISO 8601 with an offset, such as 2026-10-01T08:00:00+08:00. `items` is (status, paid price) for each unit."""
        rows = [{"order_item_id": "%s-%d" % (order_id, i), "order_id": order_id, "status": s, "paid_price": p, "item_price": p, "currency": currency,
                 "created_at": created_at} for i, (s, p) in enumerate(items or [("shipped", "10.00")])]
        order = {"order_id": order_id, "order_number": order_id, "created_at": created_at, "updated_at": created_at, "price": "0.00",
                 "statuses": sorted({r["status"] for r in rows}), "items_count": str(len(rows)), "_items": rows}
        with self._lock:
            self.orders.append(order)
        return order

    # ------------------------------------------------------------------ serving

    def _sign_ok(self, path: str, q: dict[str, str]) -> bool:
        text = path + "".join(k + q[k] for k in sorted(q) if k != "sign")
        want = hmac.new(self.app_secret.encode(), text.encode(), hashlib.sha256).hexdigest().upper()
        return hmac.compare_digest(want, q.get("sign", ""))

    def answer(self, seen: Seen) -> Answer:
        q, path = seen.query, seen.path
        if path not in ("/orders/get", "/orders/items/get", "/seller/get", "/auth/token/refresh"):
            return _err("InvalidApi", "no such api")
        if q.get("app_key") != self.app_key:
            return _err("InvalidAppKey", "The specified app key is invalid")
        try:
            stamp = int(q.get("timestamp", "")) // 1000
        except ValueError:
            return _err("InvalidTimestamp", "timestamp must be in milliseconds")
        if abs(int(self._now().timestamp()) - stamp) > TIMESTAMP_WINDOW:
            return _err("InvalidTimestamp", "The timestamp differs from UTC by more than 7200 seconds")
        if q.get("sign_method") != "sha256":
            return _err("IncompleteSignature", "sign_method must be sha256")
        if not self._sign_ok(path, q):
            return _err("IncompleteSignature", "The request signature does not conform to Lazada standards")
        if path == "/auth/token/refresh":
            return self._refresh(q)
        expires = self.access.get(q.get("access_token", ""))
        if expires is None or expires <= int(self._now().timestamp()):
            return _err("IllegalAccessToken", "The specified access token is invalid or expired")
        if path == "/seller/get":
            return 200, {}, {"code": "0", "data": {"name": "stand-in shop", "seller_id": "10", "status": self.seller_status}, "request_id": "stand-in-request"}
        if path == "/orders/get":
            return self._orders(q)
        return self._items(q)

    def _refresh(self, q: dict[str, str]) -> Answer:
        token = q.get("refresh_token", "")
        if token not in self.refresh_tokens:
            return _err("IllegalRefreshToken", "The specified refresh token is invalid or expired")
        self.refresh_tokens.discard(token)
        self.refreshes += 1
        access, refresh = "access-%d" % (self.refreshes + 1), "refresh-%d" % (self.refreshes + 1)
        self.access[access] = int(self._now().timestamp()) + ACCESS_LIFETIME
        self.refresh_tokens.add(refresh)
        return 200, {}, {"code": "0", "access_token": access, "refresh_token": refresh, "expires_in": ACCESS_LIFETIME, "refresh_expires_in": REFRESH_LIFETIME,
                         "country": "ph", "account_platform": "seller_center", "request_id": "stand-in-request"}

    def _orders(self, q: dict[str, str]) -> Answer:
        if not q.get("created_after") and not q.get("update_after"):
            return _err("17", "E017: Either UpdatedAfter or CreatedAfter is mandatory")
        for name in ("created_after", "created_before"):
            if q.get(name) and not _ISO.match(q[name]):
                return _err("17", 'E017: "%s" Invalid Date Format' % name)
        try:
            offset, limit = int(q.get("offset", "0")), int(q.get("limit", "100"))
        except ValueError:
            return _err("14", "E014: Invalid Offset")
        if offset < 0:
            return _err("14", "E014: Invalid Offset")
        if not 1 <= limit <= PAGE_MAX:
            return _err("19", "E019: Invalid Limit")
        if q.get("sort_by", "created_at") not in ("created_at", "updated_at") or q.get("sort_direction", "ASC") not in ("ASC", "DESC"):
            return _err("75", "E075: Invalid sort filter.")
        lo = _moment(q["created_after"]) if q.get("created_after") else None
        hi = _moment(q["created_before"]) if q.get("created_before") else None
        rows = [o for o in self.orders if (lo is None or _moment(o["created_at"]) >= lo) and (hi is None or _moment(o["created_at"]) <= hi)]
        rows.sort(key=lambda o: (_moment(o["created_at"]), o["order_id"]), reverse=q.get("sort_direction") == "DESC")
        page = rows[offset: offset + min(limit, self.page_cap)]
        out = [{k: v for k, v in o.items() if not k.startswith("_")} for o in page]
        return 200, {}, {"code": "0", "data": {"count": str(len(out)), "countTotal": str(len(rows)), "orders": out}, "request_id": "stand-in-request"}

    def _items(self, q: dict[str, str]) -> Answer:
        raw = q.get("order_ids", "")
        if not _IDS.match(raw):
            return _err("56", "E056: Invalid OrdersIdList format. Must use array format [1,2]")
        ids = [s.strip() for s in raw.strip("[]").split(",")]
        if len(ids) > ITEMS_MAX:
            return _err("38", "E038: Too many orders were requested")
        by_id = {o["order_id"]: o for o in self.orders}
        if any(i not in by_id for i in ids):
            return _err("37", "E037: One or more order id in the list are incorrect")
        data = [{"order_number": by_id[i]["order_number"], "order_id": i, "order_items": by_id[i]["_items"]} for i in ids]
        return 200, {}, {"code": "0", "data": data, "request_id": "stand-in-request"}
