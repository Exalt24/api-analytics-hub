"""A stand-in Shopee Open Platform v2 on 127.0.0.1, for tests: the order list, the order detail, the shop info and the token refresh.

It speaks real HTTP to the connector and implements what the saved pages describe (docs/MARKETPLACE_SOURCES.md):
  * every call needs `partner_id`, `timestamp` and `sign` in the query; `sign` is the lowercase hex HMAC-SHA256 with the partner key of
    `partner_id + path + timestamp` (a public API) or `+ access_token + shop_id` (a shop API), and the timestamp must be within 5 minutes;
  * `GET /api/v2/order/get_order_list`: `time_range_field` create_time or update_time, `time_from`, `time_to` (at most 15 days apart, from before to),
    `page_size` 1 to 100, `cursor`, `order_status`; the answer is `{"response": {"more", "next_cursor", "order_list": [{"order_sn"}]}}`;
  * `GET /api/v2/order/get_order_detail`: `order_sn_list` of 1 to 50, `response_optional_fields`; `total_amount` and `item_list` come only when asked
    for, `order_sn`, `order_status`, `currency` and `create_time` always;
  * `GET /api/v2/shop/get_shop_info`;
  * `POST /api/v2/auth/access_token/get` with a JSON body: a refresh token is good once, and the answer holds a new pair and `expire_in` 14400.
An error is `{"error": "...", "message": "...", "request_id": "..."}`, empty `error` on success.

It is a stand-in written from documentation, not a recording of Shopee. Its own choices, marked UNVERIFIED in the sources page: the HTTP status of an
error (403 for a refused token, 400 for a bad parameter), the exact messages, how a cursor is spelled, that the list is ordered by creation time, and that
`time_to` is inclusive (the page does not say). It computes the signature itself, in its own code, so a wrong key, path, token or shop is refused.
"""
from __future__ import annotations

import hashlib
import hmac
import json
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Callable

from .fake_http import Answer, FakeHTTP, Seen

PAGE_MAX = 100
DETAIL_MAX = 50
RANGE_MAX_SECONDS = 15 * 86400
TIMESTAMP_WINDOW = 300
ACCESS_LIFETIME = 14400


def _error(error: str, message: str, status: int) -> Answer:
    return status, {}, {"error": error, "message": message, "request_id": "stand-in-request"}


def _dump(value: Any) -> str:
    """JSON with a Decimal written exactly as given, so 19.99 goes out as 19.99 and never as 19.989999999999998."""
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, dict):
        return "{" + ",".join("%s:%s" % (json.dumps(k), _dump(v)) for k, v in value.items()) + "}"
    if isinstance(value, list):
        return "[" + ",".join(_dump(v) for v in value) + "]"
    return json.dumps(value)


class FakeShopee(FakeHTTP):
    def __init__(self, *, partner_id: str, partner_key: str, shop_id: str,
                 access_token: str, refresh_token: str, now: Callable[[], datetime] | None = None):
        super().__init__()
        self.partner_id, self.partner_key, self.shop_id = partner_id, partner_key, shop_id
        self._now = now or (lambda: datetime.now(timezone.utc))
        #: token -> epoch second it stops working
        self.access: dict[str, int] = {access_token: int(self._now().timestamp()) + ACCESS_LIFETIME}
        self.refresh_tokens: set[str] = {refresh_token}
        self.orders: list[dict[str, Any]] = []
        self.page_cap = PAGE_MAX
        self.shop_status = "NORMAL"
        self.refreshes = 0

    def add_order(self, sn: str, created: int, *, status: str = "READY_TO_SHIP", total: str | None = "10.00", currency: str = "PHP",
                  items: list[tuple[int, str, int]] | None = None) -> dict:
        """`items` is (quantity, discounted price, returned quantity) for each model; the default is one unit."""
        rows = [{"item_id": 1000 + i, "model_id": i, "model_quantity_purchased": q, "model_discounted_price": Decimal(p), "model_original_price": Decimal(p),
                 "returned_qty": r} for i, (q, p, r) in enumerate(items or [(1, "10.00", 0)])]
        order = {"order_sn": sn, "create_time": created, "update_time": created, "order_status": status, "currency": currency, "region": "PH",
                 "total": None if total is None else Decimal(total), "item_list": rows}
        with self._lock:
            self.orders.append(order)
        return order

    # ------------------------------------------------------------------ serving

    def _sign_ok(self, seen: Seen, shop_api: bool) -> bool:
        q = seen.query
        base = "%s%s%s" % (q.get("partner_id", ""), seen.path, q.get("timestamp", ""))
        if shop_api:
            base += "%s%s" % (q.get("access_token", ""), q.get("shop_id", ""))
        want = hmac.new(self.partner_key.encode(), base.encode(), hashlib.sha256).hexdigest()
        return hmac.compare_digest(want, q.get("sign", ""))

    def answer(self, seen: Seen) -> Answer:
        q = seen.query
        if seen.path not in ("/api/v2/order/get_order_list", "/api/v2/order/get_order_detail", "/api/v2/shop/get_shop_info", "/api/v2/auth/access_token/get"):
            return _error("error_not_found", "no such api", 404)
        if q.get("partner_id") != self.partner_id:
            return _error("error_auth", "Wrong partner_id.", 403)
        try:
            stamp = int(q.get("timestamp", ""))
        except ValueError:
            return _error("error_param", "timestamp is required", 400)
        if abs(int(self._now().timestamp()) - stamp) > TIMESTAMP_WINDOW:
            return _error("error_auth", "Invalid timestamp.", 403)
        public = seen.path == "/api/v2/auth/access_token/get"
        if not self._sign_ok(seen, shop_api=not public):
            return _error("error_auth", "Invalid sign.", 403)
        if public:
            return self._refresh(seen)
        if q.get("shop_id") != self.shop_id:
            return _error("error_shop", "shopid is invalid", 403)
        expires = self.access.get(q.get("access_token", ""))
        if expires is None or expires <= int(self._now().timestamp()):
            return _error("error_auth", "Invalid access_token.", 403)
        if seen.path == "/api/v2/shop/get_shop_info":
            return 200, {}, {"error": "", "message": "", "request_id": "stand-in-request", "shop_name": "stand-in shop", "region": "PH", "status": self.shop_status}
        if seen.path == "/api/v2/order/get_order_list":
            return self._list(q)
        return self._detail(q)

    def _refresh(self, seen: Seen) -> Answer:
        try:
            body = json.loads(seen.body or b"{}")
        except ValueError:
            return _error("error_param", "body is not JSON", 400)
        token = body.get("refresh_token")
        if token not in self.refresh_tokens or str(body.get("shop_id")) != self.shop_id or str(body.get("partner_id")) != self.partner_id:
            return _error("error_auth", "Invalid refresh_token.", 403)
        self.refresh_tokens.discard(token)                          # "Refresh_token can be used once only"
        self.refreshes += 1
        access, refresh = "access-%d" % (self.refreshes + 1), "refresh-%d" % (self.refreshes + 1)
        self.access[access] = int(self._now().timestamp()) + ACCESS_LIFETIME
        self.refresh_tokens.add(refresh)
        return 200, {}, {"error": "", "message": "", "request_id": "stand-in-request", "partner_id": int(self.partner_id), "shop_id": int(self.shop_id),
                         "access_token": access, "refresh_token": refresh, "expire_in": ACCESS_LIFETIME}

    def _list(self, q: dict[str, str]) -> Answer:
        try:
            lo, hi, size = int(q["time_from"]), int(q["time_to"]), int(q["page_size"])
        except (KeyError, ValueError):
            return _error("error_param", "time_from, time_to and page_size are required integers", 400)
        field = q.get("time_range_field")
        if field not in ("create_time", "update_time"):
            return _error("error_param", "time_range_field must be create_time or update_time", 400)
        if not 1 <= size <= PAGE_MAX:
            return _error("error_param", "page_size must be 1 to 100", 400)
        if hi <= lo or hi - lo > RANGE_MAX_SECONDS:
            return _error("order.order_list_invalid_time", "Start time must be earlier than end time and diff in 15days.", 400)
        rows = sorted((o for o in self.orders if lo <= o[field] <= hi and (not q.get("order_status") or o["order_status"] == q["order_status"])),
                      key=lambda o: (o[field], o["order_sn"]))
        offset = 0
        if q.get("cursor"):
            try:
                offset = int(q["cursor"])
            except ValueError:
                return _error("error_param", "cursor is not valid", 400)
        size = min(size, self.page_cap)
        page = rows[offset: offset + size]
        more = offset + size < len(rows)
        return 200, {}, {"error": "", "message": "", "request_id": "stand-in-request",
                         "response": {"more": more, "next_cursor": str(offset + size) if more else "", "order_list": [{"order_sn": o["order_sn"]} for o in page]}}

    def _detail(self, q: dict[str, str]) -> Answer:
        sns = [s for s in q.get("order_sn_list", "").split(",") if s]
        if not 1 <= len(sns) <= DETAIL_MAX:
            return _error("error_param", "order_sn_list must hold 1 to 50 order numbers", 400)
        wanted = set(q.get("response_optional_fields", "").split(","))
        by_sn = {o["order_sn"]: o for o in self.orders}
        if any(s not in by_sn for s in sns):
            return _error("error_param", "Wrong parameters, detail: the order is not found.", 400)
        out = []
        for sn in sns:
            o = by_sn[sn]
            row: dict[str, Any] = {"order_sn": sn, "region": o["region"], "currency": o["currency"], "order_status": o["order_status"], "create_time": o["create_time"],
                                   "update_time": o["update_time"]}
            if "total_amount" in wanted and o["total"] is not None and o["order_status"] != "UNPAID":
                row["total_amount"] = o["total"]
            if "item_list" in wanted:
                row["item_list"] = o["item_list"]
            out.append(row)
        return 200, {}, {"error": "", "message": "", "request_id": "stand-in-request", "response": {"order_list": out}}

    # The shared server json.dumps its payload; amounts must go out as exact JSON numbers, so a dict payload is rendered here first.
    def _handle(self, seen: Seen):
        status, headers, payload, drop = super()._handle(seen)
        if not drop and isinstance(payload, (dict, list)):
            payload = _dump(payload).encode("utf-8")
        return status, headers, payload, drop
