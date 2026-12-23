"""A stand-in Xero Accounting API server on 127.0.0.1, for tests. Written from Xero's public pages, not a recording of Xero.

It implements what the connector uses: `Organisation`, `Accounts?where=Type=="BANK"`, and the paged `Invoices`, `BankTransactions` and `Payments`
with a `where` filter of `Type=="..."` and `Date>=DateTime(y, m, d)` / `Date<DateTime(y, m, d)` joined by AND, `Statuses`, `order=Date`, `page`,
`pageSize` (clamped to 1 to 1000, as the page says) and the `pagination` object. Dates go out as `/Date(ms+0000)/` with `DateString` on invoices and
bank transactions and without it on payments, as the examples show. `BankTransactions` never returns a payment.

Its own choices, not taken from a page: the bodies and messages of its errors, a 403 for an unknown tenant, and a 400 for a filter it does not know.
"""
from __future__ import annotations

import json
import re
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any
from uuid import uuid4

from .fake_http import Answer, FakeHTTP, Seen

_CONDITION_RE = re.compile(r'^(?:Type=="(?P<type>[\w-]+)"|Date(?P<op>>=|<)DateTime\((?P<y>\d{4}), (?P<m>\d{1,2}), (?P<d>\d{1,2})\))$')
_PAGED = ("Invoices", "BankTransactions", "Payments")


def _dates(text: str, *, with_string: bool = True) -> dict:
    millis = int(datetime.fromisoformat(text).replace(tzinfo=timezone.utc).timestamp() * 1000)
    out = {"Date": "/Date(%d+0000)/" % millis}
    if with_string:
        out["DateString"] = text + "T00:00:00"
    return out


class FakeXero(FakeHTTP):
    def __init__(self, *, token: str = "test-token", tenant: str = "45e4708e-d862-4111-ab3a-dd8cd03913e1", max_page_size: int = 1000):
        super().__init__()
        self.token, self.tenant, self.max_page_size = token, tenant, max_page_size
        self.organisation = {"Name": "Demo Company (NZ)", "BaseCurrency": "NZD", "IsDemoCompany": True}
        self.accounts: list[dict] = []
        #: name of the list -> [(day, row)]
        self.records: dict[str, list[tuple[date, dict]]] = {name: [] for name in _PAGED}

    def add_account(self, name: str, *, code: str = "090", kind: str = "BANK", currency: str = "NZD") -> str:
        ident = str(uuid4())
        self.accounts.append({"AccountID": ident, "Code": code, "Name": name, "Type": "BANK", "BankAccountType": kind,
                              "CurrencyCode": currency, "BankAccountNumber": "0209087654321050"})
        return ident

    def add_invoice(self, day: str, total: str, *, due: str | None = None, status: str = "AUTHORISED", kind: str = "ACCREC",
                    currency: str = "NZD") -> dict:
        row = {"InvoiceID": str(uuid4()), "Type": kind, "Status": status, "CurrencyCode": currency, **_dates(day),
               "Total": Decimal(total), "AmountDue": Decimal(due if due is not None else total)}
        self.records["Invoices"].append((date.fromisoformat(day), row))
        return row

    def add_bank_transaction(self, account: str, day: str, total: str, *, kind: str = "SPEND", reconciled: Any = False,
                             attached: Any = True, status: str = "AUTHORISED", reference: str = "") -> dict:
        row = {"BankTransactionID": str(uuid4()), "Type": kind, "Status": status, "BankAccount": {"AccountID": account},
               "Total": Decimal(total), "IsReconciled": reconciled, "HasAttachments": attached, "Reference": reference, **_dates(day)}
        self.records["BankTransactions"].append((date.fromisoformat(day), row))
        return row

    def add_payment(self, account: str, day: str, amount: str, *, kind: str = "ACCRECPAYMENT", reconciled: Any = False,
                    status: str = "AUTHORISED", reference: str = "", invoice_amount: str | None = None) -> dict:
        row = {"PaymentID": str(uuid4()), "PaymentType": kind, "Status": status, "Account": {"AccountID": account},
               "BankAmount": Decimal(amount), "Amount": Decimal(invoice_amount or amount), "IsReconciled": reconciled,
               "Reference": reference, **_dates(day, with_string=False)}
        self.records["Payments"].append((date.fromisoformat(day), row))
        return row

    # ------------------------------------------------------------------ the request

    @staticmethod
    def _json(body: Any, status: int = 200) -> Answer:
        return status, {}, json.dumps(body, default=float).encode()

    def _error(self, status: int, message: str) -> Answer:
        return self._json({"ErrorNumber": 10, "Type": "ValidationException", "Message": message}, status)

    def answer(self, seen: Seen) -> Answer:
        prefix = "/api.xro/2.0/"
        if seen.method != "GET" or not seen.path.startswith(prefix):
            return self._error(404, "not found")
        if seen.headers.get("authorization") != "Bearer " + self.token:
            return self._error(401, "AuthenticationUnsuccessful")
        if seen.headers.get("xero-tenant-id") != self.tenant:
            return self._error(403, "AuthenticationUnsuccessful")
        if "application/json" not in seen.headers.get("accept", ""):
            return 200, {}, b"<Response><Status>OK</Status></Response>"
        name = seen.path[len(prefix):]
        if name == "Organisation":
            return self._json({"Organisations": [self.organisation]})
        if name == "Accounts":
            # An unfiltered call returns the whole chart of accounts.
            sales = {"AccountID": str(uuid4()), "Code": "200", "Name": "Sales", "Type": "REVENUE"}
            rows = self.accounts if seen.query.get("where") == 'Type=="BANK"' else self.accounts + [sales]
            return self._json({"Accounts": rows})
        if name in _PAGED:
            return self._list(name, seen.query)
        return self._error(404, "not found")

    def _list(self, name: str, query: dict[str, str]) -> Answer:
        rows = list(self.records[name])
        for part in filter(None, query.get("where", "").split(" AND ")):
            m = _CONDITION_RE.match(part)
            if not m:
                return self._error(400, "unsupported where clause")
            if m.group("type"):
                rows = [(d, r) for d, r in rows if r["Type"] == m.group("type")]
                continue
            bound = date(int(m.group("y")), int(m.group("m")), int(m.group("d")))
            rows = [(d, r) for d, r in rows if (d >= bound if m.group("op") == ">=" else d < bound)]
        if query.get("Statuses"):
            wanted = set(query["Statuses"].split(","))
            rows = [(d, r) for d, r in rows if r["Status"] in wanted]
        if query.get("order") == "Date":
            rows.sort(key=lambda pair: pair[0])
        page = max(1, int(query.get("page", "1")))
        size = min(self.max_page_size, max(1, int(query.get("pageSize", "100"))))
        return self._json({
            "pagination": {"page": page, "pageSize": size, "pageCount": -(-len(rows) // size), "itemCount": len(rows)},
            name: [r for _, r in rows[(page - 1) * size: page * size]],
        })
