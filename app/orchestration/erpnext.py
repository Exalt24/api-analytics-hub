"""A client for reading documents from ERPNext through the Frappe REST API.

Written from docs.frappe.io (framework REST API page) and tested only against the stand-in in app/connectors/fsm_erp_fake.py.
  * Token authentication: `Authorization: token <api_key>:<api_secret>`.
  * A list is `GET /api/resource/<DocType>` with `fields` and `filters` as JSON, paged by `limit_start` and `limit_page_length`; the rows are in `data`.
UNVERIFIED: the field names asked for on Sales Invoice and Sales Order are ERPNext's standard ones, not read from a running site, and custom fields differ per site.
"""
from __future__ import annotations

import json
import time
from typing import Any, Callable, Iterator, Sequence
from urllib.parse import quote

import httpx

from . import http
from .errors import ApiError

PAGE = 200
INVOICE_FIELDS = ("name", "customer", "status", "grand_total", "outstanding_amount", "total_advance", "docstatus")
ORDER_FIELDS = ("name", "customer", "status", "grand_total", "per_billed", "advance_paid", "docstatus")


class ERPNextClient:
    def __init__(self, *, base_url: str, api_key: str, api_secret: str, transport: httpx.BaseTransport | None = None,
                 sleep: Callable[[float], None] = time.sleep, max_retries: int = 4, timeout: float = 20.0):
        if not (base_url and api_key and api_secret):
            raise ValueError("base_url, api_key and api_secret are required")
        self._headers = {"Authorization": "token %s:%s" % (api_key, api_secret), "Accept": "application/json"}
        self._client = httpx.Client(base_url=base_url.rstrip("/"), transport=transport, timeout=timeout)
        self._sleep, self._max_retries = sleep, max_retries

    def close(self) -> None:
        self._client.close()

    def list(self, doctype: str, fields: Sequence[str], *, filters: Sequence[Sequence[Any]] = (), page: int = PAGE) -> Iterator[dict[str, Any]]:
        """Every document of `doctype`, in name order, until a page comes back short."""
        start = 0
        while True:
            params = {"fields": json.dumps(list(fields)), "limit_start": str(start), "limit_page_length": str(page), "order_by": "name asc"}
            if filters:
                params["filters"] = json.dumps([list(f) for f in filters])
            response = http.send(self._client, "GET", "/api/resource/" + quote(doctype), sleep=self._sleep, max_retries=self._max_retries,
                                 headers=self._headers, params=params)
            rows = response.json().get("data")
            if not isinstance(rows, list):
                raise ApiError(response.status_code, ["the answer holds no data list"])
            yield from rows
            if len(rows) < page:
                return
            start += page

    def submitted_invoices(self) -> Iterator[dict[str, Any]]:
        return self.list("Sales Invoice", INVOICE_FIELDS, filters=[["docstatus", "=", 1]])

    def submitted_orders(self) -> Iterator[dict[str, Any]]:
        return self.list("Sales Order", ORDER_FIELDS, filters=[["docstatus", "=", 1]])
