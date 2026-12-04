"""A stand-in Amazon Selling Partner API on 127.0.0.1, for tests: the Login with Amazon token server and the Orders API getOrders operation.

It speaks real HTTP to the connector and implements what the saved pages describe (docs/COMMERCE_ERP_SOURCES.md):
`POST /auth/o2/token` with `grant_type=refresh_token`, `refresh_token`, `client_id` and `client_secret`, answered with `access_token`,
`token_type` "bearer", `expires_in` 3600 and the refresh token; and `GET /orders/v0/orders` with `MarketplaceIds` (required), `CreatedAfter`
(required here, the other filter is not built), `CreatedBefore` (inclusive, at least two minutes before now, not before `CreatedAfter`),
`MaxResultsPerPage` 1 to 100 and `NextToken`, answered `{"payload": {"Orders": [...], "NextToken": ...}}` with the `x-amzn-RateLimit-Limit`
header. A call without the `x-amz-access-token` of a live token or without a `user-agent` is refused, and errors are `{"errors": [...]}`.

It is a stand-in written from documentation, not a recording of Amazon. Its own choices, marked UNVERIFIED in the sources page: the exact
error codes (`Unauthorized`, `InvalidInput`, `QuotaExceeded`), that an expired token is a 403, how a NextToken is spelled, and that the
filters are required again on a later page.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from .fake_http import Answer, FakeHTTP, Seen

PAGE_MAX = 100


def error_body(code: str, message: str) -> dict:
    return {"errors": [{"code": code, "message": message, "details": "stand-in"}]}


def _moment(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(timezone.utc)


class FakeSpApi(FakeHTTP):
    def __init__(self, *, client_id: str = "amzn1.application-oa2-client.test", client_secret: str = "lwa-secret-value",
                 refresh_token: str = "Atzr|refresh-secret-value", now: Callable[[], datetime] | None = None):
        super().__init__()
        self.client_id, self.client_secret, self.refresh_token = client_id, client_secret, refresh_token
        self._now = now or (lambda: datetime.now(timezone.utc))
        self.token_lifetime = 3600
        self.issued: dict[str, datetime] = {}
        self.orders: list[dict[str, Any]] = []
        self.rate_limit = "0.0167"
        #: A page holds at most this many orders, whatever MaxResultsPerPage asks, so a test can make a small window span many pages.
        self.page_cap = PAGE_MAX
        #: Where a scripted fault lands: the orders call by default, ("/auth/o2/token",) for the token call or both for a mixed world.
        self.fault_paths: tuple[str, ...] = ("/orders/v0/orders",)

    def add_order(self, order_id: str, purchased: str, *, status: str = "Shipped", total: str | None = "10.00", currency: str = "USD",
                  marketplace: str = "ATVPDKIKX0DER") -> dict:
        order: dict[str, Any] = {"AmazonOrderId": order_id, "PurchaseDate": purchased, "LastUpdateDate": purchased, "OrderStatus": status,
                                 "MarketplaceId": marketplace, "FulfillmentChannel": "MFN", "SalesChannel": "Amazon.com"}
        if total is not None:
            order["OrderTotal"] = {"CurrencyCode": currency, "Amount": total}
        with self._lock:
            self.orders.append(order)
        return order

    def _handle(self, seen: Seen):
        """A scripted fault is spent only on a request to one of `fault_paths`, so a test can aim it at the token call or the orders call."""
        if seen.path not in self.fault_paths:
            with self._lock:
                self.requests.append(seen)
                status, headers, payload = self.answer(seen)
            return status, headers, payload, False
        return super()._handle(seen)

    @staticmethod
    def _json(body: Any, status: int = 200, headers: dict | None = None) -> Answer:
        return status, {"x-amzn-RequestId": "FAKE-REQUEST", **(headers or {})}, json.dumps(body).encode()

    def answer(self, seen: Seen) -> Answer:
        if seen.path == "/auth/o2/token":
            return self._token(seen)
        if seen.path == "/orders/v0/orders" and seen.method == "GET":
            return self._orders(seen)
        return self._json(error_body("NotFound", "no such operation"), 404)

    # ------------------------------------------------------------------ Login with Amazon

    def _token(self, seen: Seen) -> Answer:
        from urllib.parse import parse_qs
        form = {k: v[0] for k, v in parse_qs(seen.body.decode()).items()}
        if seen.method != "POST" or "application/x-www-form-urlencoded" not in seen.headers.get("content-type", ""):
            return self._json({"error": "invalid_request", "error_description": "form body required"}, 400)
        if form.get("client_id") != self.client_id or form.get("client_secret") != self.client_secret:
            return self._json({"error": "invalid_client", "error_description": "Client authentication failed"}, 401)
        if form.get("grant_type") != "refresh_token" or form.get("refresh_token") != self.refresh_token:
            return self._json({"error": "invalid_grant", "error_description": "The request has an invalid grant parameter"}, 400)
        token = "Atza|stand-in-%d" % (len(self.issued) + 1)
        self.issued[token] = self._now() + timedelta(seconds=self.token_lifetime)
        return self._json({"access_token": token, "token_type": "bearer", "expires_in": self.token_lifetime, "refresh_token": self.refresh_token})

    # ------------------------------------------------------------------ getOrders

    def _orders(self, seen: Seen) -> Answer:
        token = seen.headers.get("x-amz-access-token", "")
        if token not in self.issued or self.issued[token] <= self._now():
            return self._json(error_body("Unauthorized", "Access to requested resource is denied."), 403)
        if not seen.headers.get("user-agent"):
            return self._json(error_body("InvalidInput", "a user-agent header is required"), 400)
        q = seen.query
        if not q.get("MarketplaceIds"):
            return self._json(error_body("InvalidInput", "MarketplaceIds is required"), 400)
        if not q.get("CreatedAfter"):
            return self._json(error_body("InvalidInput", "CreatedAfter or LastUpdatedAfter is required"), 400)
        try:
            after = _moment(q["CreatedAfter"])
            before = _moment(q["CreatedBefore"]) if q.get("CreatedBefore") else None
            size = int(q.get("MaxResultsPerPage", PAGE_MAX))
        except ValueError:
            return self._json(error_body("InvalidInput", "a date or number could not be read"), 400)
        if not 1 <= size <= PAGE_MAX:
            return self._json(error_body("InvalidInput", "MaxResultsPerPage must be 1 to 100"), 400)
        if before is not None and (before < after or before > self._now() - timedelta(minutes=2)):
            return self._json(error_body("InvalidInput", "CreatedBefore must be at or after CreatedAfter and two minutes before now"), 400)
        markets = set(q["MarketplaceIds"].split(","))
        rows = [o for o in self.orders if o["MarketplaceId"] in markets and _moment(o["PurchaseDate"]) >= after
                and (before is None or _moment(o["PurchaseDate"]) <= before)]
        rows.sort(key=lambda o: (o["PurchaseDate"], o["AmazonOrderId"]))
        offset = 0
        if q.get("NextToken"):
            try:
                offset = int(q["NextToken"].split(":")[1])
            except (IndexError, ValueError):
                return self._json(error_body("InvalidInput", "NextToken is not valid"), 400)
        size = min(size, self.page_cap)
        page = rows[offset: offset + size]
        payload: dict[str, Any] = {"Orders": page, "CreatedBefore": q.get("CreatedBefore")}
        if offset + size < len(rows):
            payload["NextToken"] = "tok:%d" % (offset + size)
        return self._json({"payload": payload}, headers={"x-amzn-RateLimit-Limit": self.rate_limit})
