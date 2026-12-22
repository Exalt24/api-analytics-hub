"""A client for reading NetSuite records with SuiteQL through SuiteTalk REST web services.

Written from Oracle's NetSuite help (Executing SuiteQL Queries Through REST Web Services) and tested only against the stand-in in app/connectors/fsm_erp_fake.py.
  * `POST https://<account>.suitetalk.api.netsuite.com/services/rest/query/v1/suiteql?limit=&offset=` with the body `{"q": "..."}`.
  * The header `Prefer: transient` is required. The token is an OAuth 2.0 bearer token; obtaining it is the caller's job.
  * The answer holds `items`, `hasMore`, `offset`, `count` and `totalResults`; `limit` is at most 1000 (this client's bound, from the collection paging rules); the page puts a ceiling of 100,000 results on one query.
  * In the host name an account id is written in lower case with a hyphen for the underscore (123456_SB1 is 123456-sb1).
UNVERIFIED: the table and column names in the two queries are the standard transaction table's, not read from a live account.
"""
from __future__ import annotations

import time
from typing import Any, Callable, Iterator

import httpx

from . import http
from .errors import ApiError

MAX_LIMIT = 1000
INVOICES_Q = ("SELECT id, tranid, status, foreigntotal AS total, foreignamountunpaid AS balance FROM transaction WHERE type = 'CustInvc' ORDER BY id")
ORDERS_Q = ("SELECT id, tranid, status, foreigntotal AS total FROM transaction WHERE type = 'SalesOrd' ORDER BY id")


def account_host(account_id: str) -> str:
    if not account_id or not account_id.replace("_", "").replace("-", "").isalnum():
        raise ValueError("an account id holds letters, digits and an underscore")
    return "%s.suitetalk.api.netsuite.com" % account_id.strip().lower().replace("_", "-")


class NetSuiteClient:
    def __init__(self, *, account_id: str, access_token: str, base_url: str | None = None, transport: httpx.BaseTransport | None = None,
                 sleep: Callable[[float], None] = time.sleep, max_retries: int = 4, timeout: float = 30.0):
        if not access_token:
            raise ValueError("access_token is required")
        self._client = httpx.Client(base_url=base_url or "https://" + account_host(account_id), transport=transport, timeout=timeout)
        self._headers = {"Authorization": "Bearer " + access_token, "Prefer": "transient", "Accept": "application/json"}
        self._sleep, self._max_retries = sleep, max_retries

    def close(self) -> None:
        self._client.close()

    def suiteql(self, q: str, *, limit: int = MAX_LIMIT) -> Iterator[dict[str, Any]]:
        if not 1 <= limit <= MAX_LIMIT:
            raise ValueError("limit is 1 to %d" % MAX_LIMIT)
        offset = 0
        while True:
            # a SuiteQL POST only reads, so it is safe to send again
            response = http.send(self._client, "POST", "/services/rest/query/v1/suiteql", sleep=self._sleep, max_retries=self._max_retries, idempotent=True,
                                 headers=self._headers, params={"limit": limit, "offset": offset}, json={"q": q})
            body = response.json()
            items = body.get("items")
            if not isinstance(items, list) or not isinstance(body.get("hasMore"), bool):
                raise ApiError(response.status_code, ["the SuiteQL answer holds no items and hasMore"])
            yield from items
            if not body["hasMore"]:
                return
            if not items:
                raise ApiError(response.status_code, ["an empty page says there is more"])
            offset += len(items)

    def invoices(self) -> Iterator[dict[str, Any]]:
        return self.suiteql(INVOICES_Q)

    def sales_orders(self) -> Iterator[dict[str, Any]]:
        return self.suiteql(ORDERS_Q)
