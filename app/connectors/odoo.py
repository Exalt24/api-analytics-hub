"""Odoo connector: confirmed sales orders per day, by the order date, through the External JSON-2 API (Odoo 19).

A connector behind the contract in `base.py` for an ERP. It reads `sale.order` with `search_read` and writes two daily keys: `odoo_orders`
(how many confirmed sales orders carry that order date) and `odoo_order_amount` (the sum of their `amount_total`, in the order's own
currency). It has been run against the stand-in server in `odoo_fake.py` and against a real Odoo 19 Community server in Docker with demo data off
(`scripts/odoo_live_check.py`, record in docs/test-runs/). Every fact about the calls, with the page it came from and what is not confirmed, is in
docs/COMMERCE_ERP_SOURCES.md.

WHAT IT CALLS. `POST {base}/json/2/sale.order/search_read` with a JSON body: `domain`, `fields`, `order`, `limit` and `offset`, and the headers
`Authorization: bearer <API key>`, `Content-Type: application/json`, `X-Odoo-Database` (when the server hosts several databases) and `User-Agent`.
A success is a 200 with the method's return value, here a list of records. A failure is a 4xx or 5xx with a JSON error object whose `name` is the
Python exception: only `name` is ever read, because `debug` carries a traceback with server paths.

THE WINDOW. A confirmed order is `state` `sale` or `done`: a draft quotation and a cancelled order are not a sale. `date_order` is a UTC datetime
without a zone (`YYYY-MM-DD HH:MM:SS`), so the half open window `[start, end)` is the domain `date_order >= start 00:00:00` and `date_order < end 00:00:00`
and a day is the UTC date. Pages are `limit` 1000 at an `offset`, in the stable order `date_order, id`, and all pages are read before the points are
yielded once, because a day can span pages.

MONEY. `amount_total` is a JSON number, so the answer is parsed with `parse_float=Decimal`. The currency is the order's `currency_id`, a many2one that
arrives as `[id, "USD"]` (the display name of a currency is its ISO code); a window whose orders name two currencies is refused.

THE KEY. An API key made in the user's preferences (or for a dedicated bot user), held in a `Secret` and sent only in the `Authorization` header. A key
lasts at most three months, so a 401 is read as "reconnect with a new key", never as something a retry can fix. No URL, query or body is put in an error.
"""
from __future__ import annotations

import json
import os
import re
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, AsyncIterator, Callable, Mapping

import httpx

from app.crypto import Secret

from .base import AuthExpired, AuthRevoked, CanonicalPoint, Connector, FetchResult, UpstreamBroken
from .common import Retrier, Retry, minor_units, retry_after

SUPPORTED = frozenset({"odoo_orders", "odoo_order_amount"})
PAGE_SIZE = 1000
MAX_PAGES = 500
CONFIRMED = ["sale", "done"]
USER_AGENT = "api-analytics-hub/1.0 (python-httpx)"

#: Server errors that say the request itself was wrong, seen from a real Odoo 19 (docs/test-runs/2026-12-05-odoo-live.txt).
_REQUEST_BUGS = frozenset({"builtins.ValueError", "builtins.TypeError", "builtins.KeyError", "builtins.AttributeError"})
_DB_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$")
_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")
_DATETIME_RE = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")


def _decimal_json(text: str) -> Any:
    return json.loads(text, parse_float=Decimal)


def _error_name(response: httpx.Response) -> str:
    """The `name` of an Odoo error object (the exception class), else an empty string. The message and the traceback are never read."""
    try:
        body = _decimal_json(response.text)
    except ValueError:
        return ""
    return str(body.get("name") or "")[:80] if isinstance(body, dict) else ""


class OdooConnector(Connector):
    platform = "odoo"
    supported_metrics = SUPPORTED

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        database: str | None = None,
        client: httpx.AsyncClient | None = None,
        retrier: Retrier | None = None,
        **retry_options: Any,
    ):
        if not isinstance(base_url, str) or not re.match(r"^https?://[^/\s]+(:\d+)?(/[^\s]*)?$", base_url.strip()):
            raise ValueError("base_url must be the server's address such as https://mycompany.example.com")
        if not isinstance(api_key, str) or not api_key.strip():
            raise ValueError("api_key is required")
        if database is not None and not _DB_RE.match(database):
            raise ValueError("database must be a database name, or None when the server hosts one")
        self._base = base_url.strip().rstrip("/")
        self.database = database
        self._key = Secret(api_key.strip())
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(timeout=60.0)
        self._retrier = retrier or Retrier(**retry_options)
        self.degraded_metrics: set[str] = set()

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None, **kwargs: Any) -> "OdooConnector":
        """Build from ODOO_BASE_URL and ODOO_API_KEY (and ODOO_DATABASE when the server hosts several)."""
        env = os.environ if env is None else env
        missing = [n for n in ("ODOO_BASE_URL", "ODOO_API_KEY") if not env.get(n)]
        if missing:
            raise ValueError("set %s in the environment" % " and ".join(missing))
        if env.get("ODOO_DATABASE"):
            kwargs.setdefault("database", env["ODOO_DATABASE"])
        return cls(base_url=env["ODOO_BASE_URL"], api_key=env["ODOO_API_KEY"], **kwargs)

    def __repr__(self) -> str:
        return "OdooConnector(base_url=%r, database=%r)" % (self._base, self.database)

    @property
    def external_account(self) -> str:
        return "%s/%s" % (self._base, self.database or "")

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    # ------------------------------------------------------------------ transport

    def _classify(self, response: httpx.Response) -> Retry | None:
        http = response.status_code
        if http == 200:
            return None
        name = _error_name(response)
        if http == 401:
            raise AuthExpired("the API key was refused (HTTP 401); keys last at most three months, so make a new one")
        if http == 403:
            raise AuthRevoked("the API user has no access to sales orders (%s)" % (name or "HTTP 403"))
        if http >= 500 and name in _REQUEST_BUGS:
            # A real Odoo 19 answers a bad domain (an unknown field, an unreadable date) with a 500 whose name is builtins.ValueError. That is
            # this connector's own mistake, and the same request will fail the same way, so it is not retried.
            raise UpstreamBroken("Odoo could not run the query (%s)" % name)
        if http == 429 or http >= 500:
            return Retry(retry_after(response), "HTTP %d %s" % (http, name))
        raise UpstreamBroken("Odoo refused the request (HTTP %d %s)" % (http, name))

    async def _call(self, model: str, method: str, body: Mapping[str, Any]) -> tuple[Any, int, int]:
        headers = {"Authorization": "bearer " + self._key.reveal(), "Content-Type": "application/json; charset=utf-8", "User-Agent": USER_AGENT}
        if self.database:
            headers["X-Odoo-Database"] = self.database
        payload = json.dumps(body)

        async def send() -> httpx.Response:
            return await self._client.post("%s/json/2/%s/%s" % (self._base, model, method), content=payload.encode("utf-8"), headers=headers)

        response, calls, waits = await self._retrier.run(send, self._classify)
        try:
            return _decimal_json(response.text), calls, waits
        except ValueError:
            raise UpstreamBroken("Odoo answered 200 with a body that is not JSON") from None

    # ------------------------------------------------------------------ public

    async def verify(self) -> str:
        """The number of confirmed sales orders: it needs the same access right the sync needs, so a user who cannot read them fails here."""
        count, _, _ = await self._call("sale.order", "search_count", {"domain": [["state", "in", CONFIRMED]]})
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            raise UpstreamBroken("search_count did not return a count")
        return "Odoo %s: %d confirmed sales orders" % (self.database or self._base, count)

    def _add(self, rows: Any, start: datetime, end: datetime, ids: set[int], totals: dict[date, list[int]], currencies: set[str]) -> None:
        if not isinstance(rows, list):
            raise UpstreamBroken("search_read did not return a list")
        for row in rows:
            if not isinstance(row, dict):
                raise UpstreamBroken("a sales order is %s, not an object" % type(row).__name__)
            ident = row.get("id")
            if isinstance(ident, bool) or not isinstance(ident, int):
                raise UpstreamBroken("a sales order has no integer id")
            if ident in ids:
                raise UpstreamBroken("sales order %d appears twice" % ident)
            ids.add(ident)
            text = row.get("date_order")
            if not isinstance(text, str) or not _DATETIME_RE.match(text):
                raise UpstreamBroken("sales order %d has a date_order that is not 'YYYY-MM-DD HH:MM:SS'" % ident)
            try:
                placed = datetime.strptime(text, "%Y-%m-%d %H:%M:%S")
            except ValueError:
                raise UpstreamBroken("sales order %d has a date_order that is not a real time" % ident) from None
            if not start <= placed < end:
                raise UpstreamBroken("sales order %d is dated %s, outside the window" % (ident, text))
            if row.get("state") not in CONFIRMED:
                raise UpstreamBroken("sales order %d is in state %r, but only confirmed orders were asked for" % (ident, row.get("state")))
            ref = row.get("currency_id")
            currency = ref[1] if isinstance(ref, list) and len(ref) == 2 else None
            if not isinstance(currency, str) or not _CURRENCY_RE.match(currency):
                raise UpstreamBroken("sales order %d has no currency_id of the form [id, 'USD']" % ident)
            currencies.add(currency)
            if len(currencies) > 1:
                raise UpstreamBroken("sales orders name two currencies: %s" % ", ".join(sorted(currencies)))
            total = row.get("amount_total")
            if isinstance(total, str):
                raise UpstreamBroken("amount_total of sales order %d is text, a Monetary field is a JSON number" % ident)
            amount = minor_units(total, currency, "amount_total of sales order %d" % ident)
            entry = totals.setdefault(placed.date(), [0, 0])
            entry[0] += 1
            entry[1] += amount

    async def fetch(self, *, window_start: date, window_end: date, cursor: str | None = None) -> AsyncIterator[FetchResult]:
        """Two canonical rows per day for [window_start, window_end), written once the whole window is read.

        There is no resume cursor (see the module note), so a cursor passed in is refused rather than ignored.
        """
        if window_end <= window_start:
            raise ValueError("the window must hold at least one day")
        if cursor:
            raise ValueError("the Odoo connector issues no cursor, so none can be resumed")
        start = datetime(window_start.year, window_start.month, window_start.day)
        end = datetime(window_end.year, window_end.month, window_end.day)
        domain = [["state", "in", CONFIRMED], ["date_order", ">=", start.strftime("%Y-%m-%d %H:%M:%S")],
                  ["date_order", "<", end.strftime("%Y-%m-%d %H:%M:%S")]]
        ids: set[int] = set()
        totals: dict[date, list[int]] = {}
        currencies: set[str] = set()
        offset = calls = waits = 0
        for _ in range(MAX_PAGES):
            rows, c, w = await self._call("sale.order", "search_read", {
                "domain": domain, "fields": ["date_order", "state", "amount_total", "currency_id"],
                "order": "date_order, id", "limit": PAGE_SIZE, "offset": offset})
            calls, waits = calls + c, waits + w
            self._add(rows, start, end, ids, totals, currencies)
            if len(rows) < PAGE_SIZE:
                break
            offset += PAGE_SIZE
        else:
            raise UpstreamBroken("more than %d pages in one window" % MAX_PAGES)
        currency = next(iter(currencies), None)
        raw = {"source": "json/2 sale.order search_read", "database": self.database}
        points: list[CanonicalPoint] = []
        day = window_start
        while day < window_end:
            n, amount = totals.get(day, [0, 0])
            points.append(CanonicalPoint("odoo_orders", day, n, None, raw))
            if currency is not None:
                points.append(CanonicalPoint("odoo_order_amount", day, amount, currency, raw))
            day += timedelta(days=1)
        yield FetchResult(points=points, cursor=None, api_calls=calls, throttle_waits=waits)
