"""A stand-in Odoo External JSON-2 API on 127.0.0.1, for tests.

It speaks real HTTP to the connector and implements what the saved page describes (docs/COMMERCE_ERP_SOURCES.md): `POST /json/2/<model>/<method>`
with a JSON body, `Authorization: bearer <key>`, `Content-Type: application/json`, the optional `X-Odoo-Database`, a 200 carrying the method's
return value and a 4xx or 5xx carrying an error object with `name`, `message`, `arguments`, `context` and `debug`. Of the methods it knows
`sale.order` `search_read` (domain, fields, order, limit, offset) and `search_count`, for the domain terms the connector sends (`state in`, and
`date_order` `>=` and `<`). A many2one reads as `[id, display name]`, a datetime as `YYYY-MM-DD HH:MM:SS`, a float as a JSON number.

Where the page is silent it follows what a real Odoo 19 Community server answered when the two were compared (docs/test-runs/2026-12-05-odoo-live.txt): an
unknown model or method is a 404 JSON error (`werkzeug.exceptions.NotFound`), a bad domain is a 500 `builtins.ValueError`, an unknown database is a 404 HTML page,
a request without a JSON content type is a 415 HTML page, and a wrong or missing key is a 401 `werkzeug.exceptions.Unauthorized`.
"""
from __future__ import annotations

import json
from datetime import datetime
from decimal import Decimal
from typing import Any

from .fake_http import Answer, FakeHTTP, Seen

HTML_404 = b"<!DOCTYPE html>\n<title>404 Not Found</title>\n<p>No database is selected and the requested URL was not found in the server-wide controllers.</p>"
HTML_415 = b"<!doctype html>\n<title>415 Unsupported Media Type</title>"


def error_body(name: str, message: str) -> dict:
    return {"name": name, "message": message, "arguments": [message], "context": {},
            "debug": "Traceback (most recent call last):\n  File \"/usr/lib/python3/dist-packages/odoo/http.py\", line 1\nstand-in"}


class FakeOdoo(FakeHTTP):
    def __init__(self, *, api_key: str = "odoo-api-key-secret-0001", database: str | None = "proof", max_limit: int = 10_000):
        super().__init__()
        self.api_key = api_key
        self.database = database
        self.max_limit = max_limit
        self.orders: list[dict[str, Any]] = []
        self._next_id = 1
        self.can_read_orders = True
        self.sale_installed = True

    def add_order(self, date_order: str, amount: Decimal | str, *, state: str = "sale", currency: str = "USD") -> dict:
        order = {"id": self._next_id, "name": "S%05d" % self._next_id, "date_order": date_order, "state": state,
                 "amount_total": Decimal(str(amount)), "currency_id": [1 if currency == "USD" else 2, currency]}
        with self._lock:
            self.orders.append(order)
            self._next_id += 1
        return order

    @staticmethod
    def _json(body: Any, status: int = 200) -> Answer:
        return status, {}, json.dumps(body, default=float).encode()

    def answer(self, seen: Seen) -> Answer:
        parts = seen.path.strip("/").split("/")
        if seen.method != "POST" or len(parts) != 4 or parts[:2] != ["json", "2"]:
            return self._json(error_body("werkzeug.exceptions.NotFound", "404 Not Found"), 404)
        model, method = parts[2], parts[3]
        db = seen.headers.get("x-odoo-database")
        if self.database is not None and db not in (None, self.database):
            return 404, {}, HTML_404
        auth = seen.headers.get("authorization", "")
        if auth != "bearer " + self.api_key:
            message = "Invalid apikey" if auth else "User not authenticated, use an API Key with a Bearer Authorization header."
            return self._json(error_body("werkzeug.exceptions.Unauthorized", message), 401)
        if "application/json" not in seen.headers.get("content-type", ""):
            return 415, {}, HTML_415
        if model != "sale.order" or not self.sale_installed:
            return self._json(error_body("werkzeug.exceptions.NotFound", "the model '%s' does not exist" % model), 404)
        if method not in ("search_read", "search_count"):
            return self._json(error_body("werkzeug.exceptions.NotFound", "The method 'sale.order.%s' does not exist" % method), 404)
        if not self.can_read_orders:
            return self._json(error_body("odoo.exceptions.AccessError", "You are not allowed to access 'Sales Order' (sale.order) records."), 403)
        try:
            body = json.loads(seen.body.decode("utf-8") or "{}", parse_float=Decimal)
            rows = self._search(body.get("domain") or [])
        except ValueError as exc:
            return self._json(error_body("builtins.ValueError", str(exc)), 500)
        if method == "search_count":
            return self._json(len(rows))
        if body.get("order") != "date_order, id":
            return self._json(error_body("builtins.ValueError", "this stand-in sorts by 'date_order, id' only"), 500)
        limit, offset = body.get("limit", self.max_limit), body.get("offset", 0)
        if not (isinstance(limit, int) and isinstance(offset, int) and 0 < limit <= self.max_limit and offset >= 0):
            return self._json(error_body("builtins.ValueError", "limit and offset must be integers"), 500)
        rows.sort(key=lambda o: (o["date_order"], o["id"]))
        fields = body.get("fields") or []
        return self._json([{"id": o["id"], **{f: o[f] for f in fields if f in o}} for o in rows[offset: offset + limit]])

    def _search(self, domain: list) -> list[dict[str, Any]]:
        rows = list(self.orders)
        for term in domain:
            if not (isinstance(term, list) and len(term) == 3):
                raise ValueError("Invalid leaf %r" % (term,))
            field, op, value = term
            if field == "state" and op == "in" and isinstance(value, list):
                rows = [o for o in rows if o["state"] in value]
            elif field == "date_order" and op in (">=", "<") and isinstance(value, str):
                try:
                    cut = datetime.strptime(value, "%Y-%m-%d %H:%M:%S")
                except ValueError:
                    raise ValueError("Invalid term %r in expression date: %r" % (value, value)) from None
                at = [datetime.strptime(o["date_order"], "%Y-%m-%d %H:%M:%S") for o in rows]
                rows = [o for o, t in zip(rows, at) if (t >= cut if op == ">=" else t < cut)]
            else:
                raise ValueError("Invalid field sale.order.%s in condition %r" % (field, tuple(term)))
        return rows
