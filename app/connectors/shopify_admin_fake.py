"""A stand-in for the Shopify Admin GraphQL API's customer, order-risk and Shopify Payments dispute reads, written from the pages saved in docs/vendor-contract/shopify (read 2026-12-10)
and from the answers one real development store gave to the same queries on 2026-12-10. It is not Shopify.

It serves `POST /admin/api/2026-07/graphql.json` with `X-Shopify-Access-Token`, and routes by the operation name of the query that `app/orchestration/shopify_risk.py` sends: `CustomerProfiles`
(`customers` with each customer's `orders`, their `totalRefundedSet` and `risk { recommendation }`), `Disputes` (the top level `disputes` connection, scope read_shopify_payments_disputes) and
`AccountDisputes` (`shopifyPaymentsAccount { disputes }`, scope read_shopify_payments or read_shopify_payments_accounts, null when the shop has no Payments account). A missing scope answers 200
with `errors[].extensions.code == "ACCESS_DENIED"`, a `documentation` link and the message wording the real store used; `throttle(n)` answers 200 with `THROTTLED`. Every answer carries
`extensions.cost.throttleStatus`. Cursors, money as decimal strings and `numberOfOrders` as a string follow the real answers seen.

INVENTED by this stand-in, because the saved pages do not say: the values of `DisputeStatus`, `DisputeType` and the order risk recommendation (it uses NEEDS_RESPONSE, UNDER_REVIEW, WON, LOST for a status,
CHARGEBACK and INQUIRY for a type, NONE, ACCEPT, INVESTIGATE and CANCEL for a recommendation), the cursor format, the bucket numbers (the real store showed 20000 and 1000 a second), and how a
`first` over 250 is refused (a GraphQL error).
"""
from __future__ import annotations

import json
from typing import Any

import httpx

from .fake_http import Answer, FakeHTTP, Seen
from .shopify import API_VERSION

TOKEN = "stand-in-shopify-token"
SHOP = "stand-in-shop.myshopify.com"
DISPUTES_SCOPE = "read_shopify_payments_disputes"
ALL_SCOPES = {"read_customers", "read_orders", DISPUTES_SCOPE}


class _Redirect(httpx.AsyncBaseTransport):
    """Sends the connector's https://<shop>/admin/... request to the stand-in on loopback."""

    def __init__(self, base: str):
        self._base = httpx.URL(base)
        self._inner = httpx.AsyncHTTPTransport()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        request.url = request.url.copy_with(scheme=self._base.scheme, host=self._base.host, port=self._base.port)
        return await self._inner.handle_async_request(request)

    async def aclose(self) -> None:
        await self._inner.aclose()


def admin_client(server: "FakeShopifyAdmin") -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=_Redirect(server.url), timeout=10.0)


class FakeShopifyAdmin(FakeHTTP):
    def __init__(self, token: str = TOKEN, currency: str = "USD"):
        super().__init__()
        self.token, self.currency = token, currency
        self.scopes: set[str] = set(ALL_SCOPES)
        self.has_payments_account = True
        self.customers: list[dict[str, Any]] = []
        self.disputes: list[dict[str, Any]] = []
        self._throttle = 0
        self.queries: list[tuple[str, dict[str, Any]]] = []
        self._n = 0

    # -- world
    def _id(self, kind: str) -> str:
        self._n += 1
        return "gid://shopify/%s/%d" % (kind, 9000000000000 + self._n)

    def add_customer(self, lifetime_orders: int | None = None, spent: str = "0.00") -> dict[str, Any]:
        c = {"id": self._id("Customer"), "orders": [], "lifetime_orders": lifetime_orders, "spent": spent}
        self.customers.append(c)
        return c

    def add_order(self, customer: dict[str, Any], total: str = "50.00", refunded: str = "0.00", recommendation: str = "NONE", created: str | None = None) -> dict[str, Any]:
        o = {"id": self._id("Order"), "createdAt": created or "2026-11-%02dT00:00:00Z" % (1 + len(customer["orders"]) % 28), "status": "PAID" if refunded == "0.00" else "PARTIALLY_REFUNDED",
             "total": total, "refunded": refunded, "recommendation": recommendation, "name": "#%d" % (1000 + sum(len(c["orders"]) for c in self.customers) + 1)}
        customer["orders"].insert(0, o)  # newest first, as `sortKey: CREATED_AT, reverse: true` returns them
        return o

    def add_dispute(self, order: dict[str, Any] | None, *, type: str = "CHARGEBACK", status: str = "NEEDS_RESPONSE", amount: str = "50.00", finalized: str | None = None,
                    reason: str = "FRAUDULENT", evidence_due_by: str | None = "2026-12-05T00:00:00Z") -> dict[str, Any]:
        d = {"id": self._id("ShopifyPaymentsDispute"), "order_id": order["id"] if order else None, "type": type, "status": status, "amount": amount, "finalizedOn": finalized,
             "reason": reason, "evidenceDueBy": evidence_due_by}
        self.disputes.append(d)
        return d

    def throttle(self, times: int = 1) -> None:
        self._throttle += times

    # -- plumbing
    def _money(self, amount: str) -> dict[str, str]:
        return {"amount": amount, "currencyCode": self.currency}

    def _envelope(self, data: Any = None, errors: list[dict[str, Any]] | None = None) -> Answer:
        body: dict[str, Any] = {"extensions": {"cost": {"requestedQueryCost": 10, "actualQueryCost": 8, "throttleStatus": {"maximumAvailable": 20000.0, "currentlyAvailable": 19990.0, "restoreRate": 1000.0}}}}
        if errors:
            body["errors"] = errors
        if data is not None or not errors:
            body["data"] = data
        return 200, {}, body

    def _denied(self, field: str, needs: str) -> Answer:
        return self._envelope(None, [{"message": "Access denied for %s field. Required access: %s." % (field, needs), "locations": [{"line": 1, "column": 3}],
                                      "extensions": {"code": "ACCESS_DENIED", "documentation": "https://shopify.dev/api/usage/access-scopes", "requiredAccess": needs}}])

    def answer(self, seen: Seen) -> Answer:
        if seen.method != "POST" or seen.path != "/admin/api/%s/graphql.json" % API_VERSION:
            return 404, {}, {"errors": "Not Found"}
        if seen.headers.get("x-shopify-access-token") != self.token:
            return 401, {}, {"errors": "[API] Invalid API key or access token (unrecognized login or wrong password)"}
        try:
            payload = json.loads(seen.body.decode("utf-8"))
            query, variables = payload["query"], payload.get("variables") or {}
        except (ValueError, KeyError):
            return 400, {}, {"errors": "Bad request"}
        op = (query.split("query", 1)[1].split("(")[0].split("{")[0].strip() if "query" in query else "")
        self.queries.append((op, variables))
        if self._throttle:
            self._throttle -= 1
            return self._envelope(None, [{"message": "Throttled", "extensions": {"code": "THROTTLED"}}])
        first = variables.get("first", 10)
        if not isinstance(first, int) or not 1 <= first <= 250:
            return self._envelope(None, [{"message": "Invalid first: must be between 1 and 250", "extensions": {"code": "INVALID_FIELD_ARGUMENTS"}}])
        if op == "CustomerProfiles":
            if not {"read_customers", "read_orders"} <= self.scopes:
                return self._denied("customers", "the `read_customers` access scope")
            return self._envelope({"customers": self._page(self.customers, first, variables.get("after"), self._customer)})
        if op == "Disputes":
            if DISPUTES_SCOPE not in self.scopes:
                return self._denied("disputes", "the `read_shopify_payments_disputes` access scope")
            return self._envelope({"disputes": self._page(self.disputes, first, variables.get("after"), self._dispute)})
        if op == "AccountDisputes":
            if not ({"read_shopify_payments", "read_shopify_payments_accounts"} & self.scopes):
                return self._denied("shopifyPaymentsAccount", "the `read_shopify_payments` or the `read_shopify_payments_accounts` access scope")
            if not self.has_payments_account:
                return self._envelope({"shopifyPaymentsAccount": None})
            return self._envelope({"shopifyPaymentsAccount": {"id": "gid://shopify/ShopifyPaymentsAccount/1", "disputes": self._page(self.disputes, first, variables.get("after"), self._dispute)}})
        return self._envelope(None, [{"message": "this stand-in does not serve the operation %r" % op, "extensions": {"code": "INTERNAL_SERVER_ERROR"}}])

    @staticmethod
    def _page(rows: list[dict[str, Any]], first: int, after: str | None, shape) -> dict[str, Any]:
        start = int(after.split(":")[1]) if after else 0
        page = rows[start:start + first]
        end = start + len(page)
        return {"pageInfo": {"hasNextPage": end < len(rows), "endCursor": ("cur:%d" % end) if page else None}, "nodes": [shape(r) for r in page]}

    def _customer(self, c: dict[str, Any]) -> dict[str, Any]:
        orders = c["orders"]
        return {"id": c["id"], "numberOfOrders": str(c["lifetime_orders"] if c["lifetime_orders"] is not None else len(orders)), "amountSpent": self._money(c["spent"]),
                "orders": {"pageInfo": {"hasNextPage": len(orders) > 50}, "nodes": [
                    {"id": o["id"], "createdAt": o["createdAt"], "displayFinancialStatus": o["status"], "totalPriceSet": {"shopMoney": self._money(o["total"])},
                     "totalRefundedSet": {"shopMoney": self._money(o["refunded"])}, "risk": {"recommendation": o["recommendation"]}} for o in orders[:50]]}}

    def _order_name(self, order_id: str) -> str | None:
        return next((o["name"] for c in self.customers for o in c["orders"] if o["id"] == order_id), None)

    def _dispute(self, d: dict[str, Any]) -> dict[str, Any]:
        return {"id": d["id"], "status": d["status"], "type": d["type"], "initiatedAt": "2026-11-20T00:00:00Z", "evidenceDueBy": d.get("evidenceDueBy"), "finalizedOn": d["finalizedOn"],
                "amount": self._money(d["amount"]), "reasonDetails": {"reason": d.get("reason", "FRAUDULENT"), "networkReasonCode": "10.4"}, "order": self._disputed(d["order_id"]) if d["order_id"] else None}

    def _disputed(self, order_id: str) -> dict[str, Any]:
        found = next((o for c in self.customers for o in c["orders"] if o["id"] == order_id), None)
        return {"id": order_id, "name": found and found["name"], "totalPriceSet": {"shopMoney": self._money(found["total"])} if found else None}
