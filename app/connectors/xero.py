"""Xero Accounting API connector: sales invoices per day, and a bank and credit card reconciliation check.

Written from Xero's public Accounting API pages and tested against the stand-in server in `xero_fake.py`. It has not called a Xero organisation,
the demo company included. The pages, all under https://developer.xero.com/documentation: api/accounting/invoices, /banktransactions, /payments,
/accounts, /organisation, /types, /requests-and-responses, /responsecodes and guides/oauth2/limits.

WHAT IT CALLS, all `GET {base}/api.xro/2.0/...` with `Authorization: Bearer`, `xero-tenant-id` and `Accept: application/json` (the default is XML):
`Invoices?where=Type=="ACCREC" AND Date>=DateTime(y, m, d) AND Date<DateTime(y, m, d)&Statuses=AUTHORISED,PAID`, `BankTransactions?where=<dates>`,
`Payments?where=<dates>`, `Accounts?where=Type=="BANK"` and `Organisation`. The first three are paged (`page`, `pageSize` up to 1000) until the
response's `pagination.pageCount`.

THE DAILY KEYS are the ones the QuickBooks connector writes: `invoices`, `invoiced_amount` (`Total`) and `invoice_open_balance` (`AmountDue`), by
invoice `Date`, for approved and paid sales invoices. Drafts, submitted, voided and deleted invoices are left out, and so are bills.

THE RECONCILIATION CHECK (`reconcile`). Every bank, credit card and PayPal account, with the money that moved on it in the window and that Xero
does not mark reconciled. Two endpoints are needed: `BankTransactions` (spend and receive money) does not return payments applied to invoices and
bills, so those come from `Payments`. Each unreconciled spend or receive with no attachment is also flagged as missing its document. It reads Xero's
own `IsReconciled` flag. It does not read the bank statement, so it cannot find a line the bank has and Xero does not, or compare closing balances.
The `BankTransfers` endpoint is not read, so transfers between accounts are not checked.

LIMITS. 60 calls a minute and 5 at once per organisation; a 429 carries `Retry-After` and `X-Rate-Limit-Problem`. A wait longer than `backoff_cap`
(the daily limit) is raised as `RateLimited` for the caller to own.

THE TOKEN is an OAuth 2.0 access token (30 minutes), held in a `Secret`. A connection made in the hub keeps a refresh token and renews it by itself
(app/connectors/renewal.py); the command line takes an issued one. No URL or response body is put in an error message.
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, AsyncIterator, Callable, Mapping

import httpx

from app.crypto import Secret

from .base import AuthExpired, AuthRevoked, CanonicalPoint, Connector, FetchResult, UpstreamBroken
from .common import Retrier, Retry, minor_units, retry_after

BASE_URL = "https://api.xero.com"
SUPPORTED = frozenset({"invoices", "invoiced_amount", "invoice_open_balance"})
#: "The default page size is 100, with a maximum of 1000".
PAGE_SIZE = 1000
MAX_PAGES = 200

#: Which way the money moves through the account, per the payment types on the Types page. A refund runs against its document's direction.
PAYMENT_DIRECTION = {
    "ACCRECPAYMENT": "in", "ACCPAYPAYMENT": "out", "ARCREDITPAYMENT": "out", "APCREDITPAYMENT": "in",
    "AROVERPAYMENTPAYMENT": "out", "ARPREPAYMENTPAYMENT": "out", "APPREPAYMENTPAYMENT": "in", "APOVERPAYMENTPAYMENT": "in",
}

_TENANT_RE = re.compile(r"^[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}$")
_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")
_MS_DATE_RE = re.compile(r"^/Date\((-?\d+)([+-]\d{4})?\)/$")


@dataclass(frozen=True)
class Unreconciled:
    source: str  # "bank transaction" or "payment"
    ident: str
    day: date
    direction: str  # "in" or "out"
    amount_minor: int
    reference: str
    #: True only for a spend or receive money with no attachment. A payment's document hangs off its invoice and is not judged here.
    missing_document: bool


@dataclass
class AccountReconciliation:
    account_id: str
    name: str
    code: str
    kind: str  # BANK, CREDITCARD or PAYPAL
    currency: str
    reconciled: int = 0
    unreconciled: list[Unreconciled] = field(default_factory=list)

    def total_minor(self, direction: str) -> int:
        return sum(i.amount_minor for i in self.unreconciled if i.direction == direction)

    @property
    def clean(self) -> bool:
        return not self.unreconciled


def _day(row: Mapping[str, Any], what: str) -> date:
    """The calendar day of a row: `DateString` when sent, else the .NET `/Date(ms+0000)/` form in `Date`."""
    text = row.get("DateString")
    try:
        if isinstance(text, str) and text:
            return date.fromisoformat(text[:10])
        match = _MS_DATE_RE.match(str(row.get("Date") or ""))
        if match:
            return (datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(milliseconds=int(match.group(1)))).date()
    except (ValueError, OverflowError):
        pass
    raise UpstreamBroken("%s has no readable date" % what)


def _flag(row: Mapping[str, Any], name: str, what: str) -> bool:
    """A boolean the pages show both as `true` and as `"true"`. Anything else is refused: a guessed flag would hide an unreconciled item."""
    value = row.get(name)
    if value is True or value == "true":
        return True
    if value is False or value == "false":
        return False
    raise UpstreamBroken("%s has no readable %s" % (what, name))


def _object(row: Mapping[str, Any], name: str) -> Mapping[str, Any]:
    value = row.get(name)
    return value if isinstance(value, dict) else {}


def _date_filter(start: date, end: date) -> str:
    return "Date>=DateTime(%d, %d, %d) AND Date<DateTime(%d, %d, %d)" % (start.year, start.month, start.day, end.year, end.month, end.day)


class XeroConnector(Connector):
    platform = "xero"
    supported_metrics = SUPPORTED

    def __init__(
        self,
        *,
        tenant_id: str,
        access_token: str | None = None,
        token_provider: Callable[[], str] | None = None,
        currency: str | None = None,
        base_url: str = BASE_URL,
        client: httpx.AsyncClient | None = None,
        retrier: Retrier | None = None,
        **retry_options: Any,
    ):
        if not _TENANT_RE.match(str(tenant_id).strip()):
            raise ValueError("tenant_id must be the organisation's GUID from the connections endpoint")
        if (access_token is None) == (token_provider is None):
            raise ValueError("give exactly one of access_token and token_provider")
        if currency is not None and not _CURRENCY_RE.match(str(currency)):
            raise ValueError("currency must be an ISO 4217 code such as NZD, or None")
        self.tenant_id = str(tenant_id).strip()
        self.currency = currency
        self._token = Secret(access_token) if access_token is not None else None
        self._token_provider = token_provider
        self._base = base_url.rstrip("/")
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(timeout=30.0)
        self._retrier = retrier or Retrier(**retry_options)
        self.degraded_metrics: set[str] = set()

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None, **kwargs: Any) -> "XeroConnector":
        """Build from XERO_TENANT_ID and XERO_ACCESS_TOKEN (and XERO_API_BASE_URL for a stand-in)."""
        env = os.environ if env is None else env
        missing = [n for n in ("XERO_TENANT_ID", "XERO_ACCESS_TOKEN") if not env.get(n)]
        if missing:
            raise ValueError("set %s in the environment" % " and ".join(missing))
        if env.get("XERO_API_BASE_URL"):
            kwargs.setdefault("base_url", env["XERO_API_BASE_URL"])
        if env.get("XERO_CURRENCY"):
            kwargs.setdefault("currency", env["XERO_CURRENCY"])
        return cls(tenant_id=env["XERO_TENANT_ID"], access_token=env["XERO_ACCESS_TOKEN"], **kwargs)

    def __repr__(self) -> str:
        return "XeroConnector(tenant_id=%r, base_url=%r)" % (self.tenant_id, self._base)

    @property
    def external_account(self) -> str:
        return self.tenant_id

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    # ------------------------------------------------------------------ transport

    def _bearer(self) -> str:
        token = self._token.reveal() if self._token is not None else self._token_provider()
        if not token or not isinstance(token, str):
            raise AuthExpired("no access token is available")
        return token

    def _classify(self, response: httpx.Response) -> Retry | None:
        http = response.status_code
        if http == 200:
            return None
        if http == 401:
            raise AuthExpired("the access token was rejected (HTTP 401)")
        if http == 403:
            raise AuthRevoked("no access to organisation %s (HTTP 403)" % self.tenant_id)
        if http == 429:
            problem = response.headers.get("X-Rate-Limit-Problem", "unnamed")[:20]
            return Retry(retry_after(response), "HTTP 429, %s limit" % problem)
        if http >= 500:
            return Retry(retry_after(response), "HTTP %d" % http)
        raise UpstreamBroken("Xero refused the request (HTTP %d)" % http)

    async def _get(self, path: str, params: Mapping[str, str]) -> tuple[dict, int, int]:
        url = "%s/api.xro/2.0/%s" % (self._base, path)

        async def send() -> httpx.Response:
            headers = {"Authorization": "Bearer " + self._bearer(), "xero-tenant-id": self.tenant_id, "Accept": "application/json"}
            return await self._client.get(url, params=dict(params), headers=headers)

        response, calls, waits = await self._retrier.run(send, self._classify)
        try:
            body = json.loads(response.text, parse_float=Decimal)
        except ValueError:
            raise UpstreamBroken("Xero answered 200 with a body that is not JSON") from None
        if not isinstance(body, dict):
            raise UpstreamBroken("Xero answered 200 with %s, not an object" % type(body).__name__)
        return body, calls, waits

    @staticmethod
    def _rows(body: Mapping[str, Any], name: str) -> list[dict]:
        rows = body.get(name)
        if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
            raise UpstreamBroken("%s is not a list of objects" % name)
        return rows

    async def _paged(self, name: str, id_field: str, params: Mapping[str, str]) -> AsyncIterator[tuple[list[dict], int, int]]:
        """(rows, calls, waits) for every page. A row seen twice means the list moved while it was read, so the whole read is refused."""
        seen: set[str] = set()
        for page in range(1, MAX_PAGES + 1):
            body, calls, waits = await self._get(name, {**params, "order": "Date", "page": str(page), "pageSize": str(PAGE_SIZE)})
            rows = self._rows(body, name)
            for row in rows:
                ident = row.get(id_field)
                if not isinstance(ident, str) or not ident:
                    raise UpstreamBroken("a row of %s has no %s" % (name, id_field))
                if ident in seen:
                    raise UpstreamBroken("%s %s appears twice" % (id_field, ident))
                seen.add(ident)
            count = _object(body, "pagination").get("pageCount")
            if type(count) is not int:
                raise UpstreamBroken("%s came back with no pagination.pageCount" % name)
            yield rows, calls, waits
            if page >= count:
                return
        raise UpstreamBroken("more than %d pages of %s in one window" % (MAX_PAGES, name))

    # ------------------------------------------------------------------ public

    async def verify(self) -> str:
        body, _, _ = await self._get("Organisation", {})
        rows = self._rows(body, "Organisations")
        if not rows or not isinstance(rows[0].get("Name"), str):
            raise UpstreamBroken("the organisation query returned no organisation")
        return "Xero organisation %s (%s)" % (rows[0]["Name"], self.tenant_id)

    async def fetch(self, *, window_start: date, window_end: date, cursor: str | None = None) -> AsyncIterator[FetchResult]:
        """Three rows per day for [window_start, window_end), written once the whole window is read. There is no resume cursor."""
        if window_end <= window_start:
            raise ValueError("the window must hold at least one day")
        if cursor:
            raise ValueError("the Xero connector issues no cursor, so none can be resumed")
        totals: dict[date, list[int]] = {}
        currencies: set[str] = {self.currency} if self.currency else set()
        calls = waits = 0
        params = {"where": 'Type=="ACCREC" AND ' + _date_filter(window_start, window_end), "Statuses": "AUTHORISED,PAID"}
        async for rows, c, w in self._paged("Invoices", "InvoiceID", params):
            calls, waits = calls + c, waits + w
            for invoice in rows:
                ident = "invoice %s" % invoice["InvoiceID"]
                day = _day(invoice, ident)
                if not window_start <= day < window_end:
                    raise UpstreamBroken("%s is dated %s, outside the window" % (ident, day))
                if invoice.get("Type") != "ACCREC" or invoice.get("Status") not in ("AUTHORISED", "PAID"):
                    raise UpstreamBroken("%s is not an approved sales invoice, so the filter was not applied" % ident)
                currency = invoice.get("CurrencyCode")
                if not isinstance(currency, str) or not _CURRENCY_RE.match(currency):
                    raise UpstreamBroken("%s has no CurrencyCode" % ident)
                currencies.add(currency)
                if len(currencies) > 1:
                    raise UpstreamBroken("invoices name two currencies: %s" % ", ".join(sorted(currencies)))
                row = totals.setdefault(day, [0, 0, 0])
                row[0] += 1
                row[1] += minor_units(invoice.get("Total"), currency, "Total of " + ident)
                row[2] += minor_units(invoice.get("AmountDue"), currency, "AmountDue of " + ident)
        currency = next(iter(currencies), None)
        raw = {"source": "Invoices", "tenant_id": self.tenant_id}
        points: list[CanonicalPoint] = []
        day = window_start
        while day < window_end:
            n, amount, due = totals.get(day, [0, 0, 0])
            points.append(CanonicalPoint("invoices", day, n, None, raw))
            if currency is not None:
                points += [CanonicalPoint("invoiced_amount", day, amount, currency, raw),
                           CanonicalPoint("invoice_open_balance", day, due, currency, raw)]
            day += timedelta(days=1)
        yield FetchResult(points=points, cursor=None, api_calls=calls, throttle_waits=waits)

    async def _bank_accounts(self) -> dict[str, AccountReconciliation]:
        body, _, _ = await self._get("Accounts", {"where": 'Type=="BANK"'})
        accounts: dict[str, AccountReconciliation] = {}
        for row in self._rows(body, "Accounts"):
            ident, currency = row.get("AccountID"), row.get("CurrencyCode")
            if not isinstance(ident, str) or not ident or not isinstance(currency, str) or not _CURRENCY_RE.match(currency):
                raise UpstreamBroken("a bank account has no AccountID or CurrencyCode")
            # BankAccountNumber is in the response and is deliberately not kept.
            accounts[ident] = AccountReconciliation(ident, str(row.get("Name") or ""), str(row.get("Code") or ""),
                                                    str(row.get("BankAccountType") or "BANK"), currency)
        return accounts

    async def reconcile(self, *, window_start: date, window_end: date) -> list[AccountReconciliation]:
        """Per bank and credit card account, what moved in [window_start, window_end) and is not marked reconciled."""
        if window_end <= window_start:
            raise ValueError("the window must hold at least one day")
        accounts = await self._bank_accounts()
        params = {"where": _date_filter(window_start, window_end)}

        def place(account: AccountReconciliation, row: Mapping[str, Any], source: str, ident: str, direction: str,
                  value: Any, missing_document: bool) -> None:
            what = "%s %s" % (source, ident)
            day = _day(row, what)
            if not window_start <= day < window_end:
                raise UpstreamBroken("%s is dated %s, outside the window" % (what, day))
            if _flag(row, "IsReconciled", what):
                account.reconciled += 1
                return
            amount = minor_units(value, account.currency, "amount of " + what)
            account.unreconciled.append(Unreconciled(source, ident, day, direction, amount, str(row.get("Reference") or ""), missing_document))

        async for rows, _, _ in self._paged("BankTransactions", "BankTransactionID", params):
            for row in rows:
                ident = row["BankTransactionID"]
                if row.get("Status") == "DELETED":
                    continue
                kind = str(row.get("Type") or "")
                if not kind.startswith(("SPEND", "RECEIVE")):
                    raise UpstreamBroken("bank transaction %s has the unknown type %r" % (ident, kind[:30]))
                account = accounts.get(_object(row, "BankAccount").get("AccountID"))
                if account is None:
                    # Every bank transaction sits on a bank account, so dropping one would report an account as clean when it is not.
                    raise UpstreamBroken("bank transaction %s is on an account the bank account list does not hold" % ident)
                missing = not _flag(row, "HasAttachments", "bank transaction " + ident)
                place(account, row, "bank transaction", ident, "out" if kind.startswith("SPEND") else "in", row.get("Total"), missing)

        async for rows, _, _ in self._paged("Payments", "PaymentID", params):
            for row in rows:
                ident = row["PaymentID"]
                if row.get("Status") == "DELETED":
                    continue
                # A payment may sit on a non-bank account with payments enabled; there is no statement to reconcile that against.
                account = accounts.get(_object(row, "Account").get("AccountID"))
                if account is None:
                    continue
                direction = PAYMENT_DIRECTION.get(row.get("PaymentType"))
                if direction is None:
                    raise UpstreamBroken("payment %s has an unknown PaymentType" % ident)
                place(account, row, "payment", ident, direction, row.get("BankAmount"), False)

        for account in accounts.values():
            account.unreconciled.sort(key=lambda i: (i.day, i.source, i.ident))
        return sorted(accounts.values(), key=lambda a: (a.name, a.account_id))
