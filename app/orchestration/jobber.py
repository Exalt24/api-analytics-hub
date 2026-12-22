"""A client for reading jobs and invoices from Jobber's GraphQL API.

Written from developer.getjobber.com (the queries, rate limit and versioning pages) and tested only against the stand-in in app/connectors/fsm_erp_fake.py.
  * Every call is a POST to https://api.getjobber.com/api/graphql with `Authorization: Bearer <token>` and the `X-JOBBER-GRAPHQL-VERSION` header.
  * A list is a connection: `nodes` plus `pageInfo { hasNextPage endCursor }`, and the next page is asked for with `after`. Every connection carries `first`, the nested one too, because the rate limit page says one without it is costed at 100 nodes.
  * A wrong or expired token answers 401. A throttled query answers 200 with an error whose `extensions.code` is THROTTLED.
UNVERIFIED (the field names are not all on the public pages; Jobber shows the full schema inside its developer tools, which need an app account): the job and invoice field names in the two
queries below. The pages read are saved in docs/vendor-contract/jobber/.
"""
from __future__ import annotations

import time
from typing import Any, Callable, Iterator

import httpx

from . import http
from .errors import ApiError, AuthError, RateLimitedError

DEFAULT_URL = "https://api.getjobber.com/api/graphql"
API_VERSION = "2025-04-16"

JOBS_QUERY = """query Jobs($after: String) { jobs(first: 50, after: $after) {
  nodes { id jobNumber jobStatus completedAt total invoices(first: 10) { nodes { id } } }
  pageInfo { hasNextPage endCursor } } }"""

INVOICES_QUERY = """query Invoices($after: String) { invoices(first: 50, after: $after) {
  nodes { id invoiceNumber invoiceStatus amounts { total depositAmount paymentsTotal invoiceBalance } }
  pageInfo { hasNextPage endCursor } } }"""


class JobberClient:
    def __init__(self, *, access_token: str, url: str = DEFAULT_URL, api_version: str = API_VERSION, transport: httpx.BaseTransport | None = None,
                 sleep: Callable[[float], None] = time.sleep, max_retries: int = 4, timeout: float = 20.0):
        if not access_token:
            raise ValueError("access_token is required")
        self._url = url
        self._headers = {"Authorization": "Bearer " + access_token, "X-JOBBER-GRAPHQL-VERSION": api_version}
        self._client = httpx.Client(transport=transport, timeout=timeout)
        self._sleep, self._max_retries = sleep, max_retries

    def close(self) -> None:
        self._client.close()

    def _query(self, query: str, variables: dict[str, Any]) -> dict[str, Any]:
        for attempt in range(self._max_retries + 1):
            response = http.send(self._client, "POST", self._url, sleep=self._sleep, max_retries=self._max_retries, idempotent=True,
                                 headers=self._headers, json={"query": query, "variables": variables})
            body = response.json()
            errors = body.get("errors") or []
            if not errors:
                return body["data"]
            if any((e.get("extensions") or {}).get("code") == "THROTTLED" for e in errors):
                self._sleep(2.0 ** attempt)
                continue
            messages = [str(e.get("message")) for e in errors]
            if any("unauthor" in m.lower() for m in messages):
                raise AuthError(response.status_code, messages)
            raise ApiError(response.status_code, messages)
        raise RateLimitedError(None, ["Jobber kept answering THROTTLED"])

    def _connection(self, query: str, key: str) -> Iterator[dict[str, Any]]:
        after: str | None = None
        seen: set[str] = set()
        while True:
            page = self._query(query, {"after": after})[key]
            yield from page["nodes"]
            if not page["pageInfo"]["hasNextPage"]:
                return
            after = page["pageInfo"]["endCursor"]
            if not after or after in seen:
                raise ApiError(200, ["the cursor did not advance: a repeated cursor would loop for ever"])
            seen.add(after)

    def jobs(self) -> Iterator[dict[str, Any]]:
        return self._connection(JOBS_QUERY, "jobs")

    def invoices(self) -> Iterator[dict[str, Any]]:
        return self._connection(INVOICES_QUERY, "invoices")
