"""Stand-in HaloPSA, Hudu and Yeastar P-Series servers on 127.0.0.1, for tests and the demo.

Written from the documentation pages named in `halopsa.py`, `hudu.py` and `yeastar.py`, not recordings of any vendor. Their own choices, which the
pages do not give: the error bodies, how small a page is (`page_size`, so paging is exercised), Halo's answer to a token request it refuses, and the
errcode a PBX gives for a wrong secret or a ninth live token. `demo_world()` fills the three with invented records.
"""
from __future__ import annotations

import json
import re
from contextlib import contextmanager
from datetime import datetime, timezone
from urllib.parse import parse_qs

from app.connectors.fake_http import Answer, FakeHTTP, Seen

_TICKET = re.compile(r"^/api/Tickets/([0-9]+)$")
_USER = re.compile(r"^/api/Users/([0-9]+)$")


class FakeHaloPSA(FakeHTTP):
    def __init__(self, *, client_id: str = "halo-client", client_secret: str = "halo-secret", tenant: str | None = None, page_size: int = 2):
        super().__init__()
        self.client_id, self.client_secret, self.tenant, self.page_size = client_id, client_secret, tenant, page_size
        self.issued: list[str] = []
        self.valid: set[str] = set()
        #: A ticket with `"closed": True` is left out of an `open_only` list.
        self.tickets: list[dict] = []
        self.users: dict[int, dict] = {}
        self.changes: list[dict] = []

    def answer(self, seen: Seen) -> Answer:
        if seen.path == "/auth/token" and seen.method == "POST":
            form = {k: v[0] for k, v in parse_qs(seen.body.decode()).items()}
            expected = {"grant_type": "client_credentials", "client_id": self.client_id, "client_secret": self.client_secret}
            if {k: v for k, v in form.items() if k != "scope"} != expected or not form.get("scope") or seen.query.get("tenant") != self.tenant:
                return 400, {}, {"error": "invalid_client"}
            token = "halo-token-%d" % (len(self.issued) + 1)
            self.issued.append(token)
            self.valid.add(token)
            return 200, {}, {"token_type": "Bearer", "access_token": token, "expires_in": 3600}
        if seen.headers.get("authorization", "")[len("Bearer "):] not in self.valid:
            return 401, {}, {}
        if seen.method == "GET" and seen.path == "/api/Tickets":
            return self._list(seen)
        match = _TICKET.match(seen.path)
        if seen.method == "GET" and match:
            row = self._find(int(match.group(1)))
            return (200, {}, row) if row else (404, {}, {})
        match = _USER.match(seen.path)
        if seen.method == "GET" and match and int(match.group(1)) in self.users:
            return 200, {}, self.users[int(match.group(1))]
        if seen.method == "POST" and seen.path == "/api/Tickets":
            return self._save(seen)
        return 404, {}, {}

    def _find(self, ticket_id: int) -> dict | None:
        return next((row for row in self.tickets if row["id"] == ticket_id), None)

    def _list(self, seen: Seen) -> Answer:
        rows = [r for r in self.tickets if not (seen.query.get("open_only") == "true" and r.get("closed"))]
        if "client_id" in seen.query:
            rows = [r for r in rows if r.get("client_id") == int(seen.query["client_id"])]
        total = len(rows)
        if seen.query.get("pageinate") == "true":
            size = min(int(seen.query.get("page_size", "100")), self.page_size)
            start = (int(seen.query.get("page_no", "1")) - 1) * size
            rows = rows[start:start + size]
        return 200, {}, {"record_count": total, "tickets": rows}

    def _save(self, seen: Seen) -> Answer:
        posted = json.loads(seen.body)
        # Halo creates a ticket when none has an id. The stand-in only takes updates, so a lost id fails loudly.
        if not isinstance(posted, list) or len(posted) != 1 or self._find(posted[0].get("id")) is None:
            return 400, {}, {}
        row = self._find(posted[0]["id"])
        row.update(posted[0])
        self.changes.append(posted[0])
        return 201, {}, row


class FakeHudu(FakeHTTP):
    def __init__(self, *, api_key: str = "hudu-key", page_size: int = 2):
        super().__init__()
        self.api_key, self.page_size = api_key, page_size
        self.records: dict[str, list[dict]] = {"companies": [], "assets": [], "articles": []}

    def answer(self, seen: Seen) -> Answer:
        if seen.headers.get("x-api-key") != self.api_key:
            return 401, {}, {"error": "unauthorized"}
        resource = seen.path[len("/api/v1/"):] if seen.path.startswith("/api/v1/") else ""
        if seen.method != "GET" or resource not in self.records:
            return 404, {}, {}
        rows = self.records[resource]
        if "company_id" in seen.query:
            rows = [r for r in rows if r.get("company_id") == int(seen.query["company_id"])]
        if "name" in seen.query:  # a partial match, so the client has to compare the whole name itself
            rows = [r for r in rows if seen.query["name"].casefold() in r.get("name", "").casefold()]
        size = min(int(seen.query.get("page_size", "25")), self.page_size)
        start = (int(seen.query.get("page", "1")) - 1) * size
        return 200, {}, {resource: rows[start:start + size]}


class FakeYeastar(FakeHTTP):
    def __init__(self, *, client_id: str = "pbx-client", client_secret: str = "pbx-secret", page_size: int = 2):
        super().__init__()
        self.client_id, self.client_secret, self.page_size = client_id, client_secret, page_size
        self.issued: list[str] = []
        self.valid: set[str] = set()
        self.extensions: list[dict] = []
        self.calls: list[dict] = []

    def answer(self, seen: Seen) -> Answer:
        def error(code: int) -> Answer:  # the PBX reports a failure as HTTP 200 with a non-zero errcode
            return 200, {}, {"errcode": code, "errmsg": "FAILURE"}

        if not seen.headers.get("user-agent", "").startswith("OpenAPI"):
            return error(-1)
        if seen.method == "POST" and seen.path == "/openapi/v1.0/get_token":
            if json.loads(seen.body) != {"username": self.client_id, "password": self.client_secret}:
                return error(40002)
            if len(self.valid) >= 8:
                return error(60002)
            token = "pbx-token-%d" % (len(self.issued) + 1)
            self.issued.append(token)
            self.valid.add(token)
            return 200, {}, {"errcode": 0, "errmsg": "SUCCESS", "access_token": token, "access_token_expire_time": 1800}
        if seen.query.get("access_token") not in self.valid:
            return error(10004)
        if seen.method == "GET" and seen.path == "/openapi/v1.0/extension/list":
            return self._page(seen, sorted(self.extensions, key=lambda r: r["number"]))
        if seen.method == "GET" and seen.path == "/openapi/v1.0/cdr/list":
            newest_first = seen.query.get("sort_by") == "time" and seen.query.get("order_by") == "desc"
            return self._page(seen, sorted(self.calls, key=lambda r: r["timestamp"], reverse=newest_first))
        return error(10001)

    def _page(self, seen: Seen, rows: list[dict]) -> Answer:
        size = min(int(seen.query.get("page_size", "10000")), self.page_size)
        start = (int(seen.query.get("page", "1")) - 1) * size
        body = {"errcode": 0, "errmsg": "SUCCESS", "total_number": len(rows)}
        if rows:
            body["data"] = rows[start:start + size]
        return 200, {}, body


def _at(day: int, hour: int, minute: int) -> int:
    return int(datetime(2026, 12, day, hour, minute, tzinfo=timezone.utc).timestamp())


def seed(halo: FakeHaloPSA, hudu: FakeHudu, pbx: FakeYeastar) -> None:
    """Invented records: two client companies, three open tickets, one closed one, and a few calls."""
    halo.users = {
        7: {"id": 7, "name": "Dana Reyes", "emailaddress": "dana@dental.example", "phonenumber": "555-0107"},
        8: {"id": 8, "name": "Sam Ortiz", "emailaddress": "Sam@marine.example", "phonenumber": "555-0108"},
        9: {"id": 9, "name": "Kit Morales", "emailaddress": "kit@dental.example", "phonenumber": ""},
    }

    def ticket(ident: int, summary: str, client_id: int, client_name: str, user_id: int, priority: int, **more) -> dict:
        return dict(id=ident, summary=summary, status_id=1, priority_id=priority, client_id=client_id, client_name=client_name,
                    user_id=user_id, **more)

    halo.tickets = [
        ticket(4001, "Front desk calls drop after two minutes", 11, "Example Dental Studio", 7, 3),
        ticket(4002, "New starter needs a mailbox", 12, "Sample Marine Supply", 8, 4),
        ticket(4003, "Label printer shows offline", 11, "Example Dental Studio", 9, 4),
        ticket(3990, "Monitor flicker", 12, "Sample Marine Supply", 8, 4, closed=True),
    ]
    hudu.records = {
        "companies": [{"id": 101, "name": "Example Dental Studio", "phone_number": "555-0100"},
                      {"id": 102, "name": "Sample Marine Supply", "phone_number": "555-0200"},
                      {"id": 103, "name": "Example Dental Studio East", "phone_number": "555-0300"}],
        "assets": [{"id": 1, "company_id": 101, "name": "DENTAL-FW01", "primary_serial": "SN-0001"},
                   {"id": 2, "company_id": 101, "name": "DENTAL-SW01", "primary_serial": "SN-0002"},
                   {"id": 3, "company_id": 101, "name": "Front desk handset", "primary_serial": "SN-0003"},
                   {"id": 4, "company_id": 102, "name": "MARINE-DC01", "primary_serial": "SN-0004"}],
        "articles": [{"id": 1, "company_id": 101, "name": "Phones: VLAN and firewall rules for the PBX"},
                     {"id": 2, "company_id": 102, "name": "New starter checklist"}],
    }
    pbx.extensions = [
        {"id": 1, "number": "1001", "caller_id_name": "Dana Reyes", "email_addr": "dana@dental.example"},
        {"id": 2, "number": "1002", "caller_id_name": "Sam Ortiz", "email_addr": "sam@marine.example", "mobile_number": "5550142"},
        {"id": 3, "number": "1003", "caller_id_name": "Reception", "email_addr": ""},
    ]

    def call(ident: str, when: int, from_number: str, to_number: str, disposition: str, call_type: str, talk: int) -> dict:
        return {"new_id": ident, "uid": "uid-" + ident, "timestamp": when, "call_from_number": from_number, "call_to_number": to_number,
                "disposition": disposition, "call_type": call_type, "talk_duration": talk}

    pbx.calls = [
        call("c1", _at(22, 9, 5), "1001", "5550150", "ANSWERED", "Outbound", 118),
        call("c2", _at(23, 14, 30), "1002", "1003", "ANSWERED", "Internal", 40),
        call("c3", _at(24, 8, 12), "5550151", "1001", "ANSWERED", "Inbound", 121),
        call("c4", _at(24, 8, 40), "1001", "5550160", "NO ANSWER", "Outbound", 0),
    ]


@contextmanager
def demo_world():
    """The three stand-ins, running and filled. Yields (halo, hudu, pbx)."""
    with FakeHaloPSA() as halo, FakeHudu() as hudu, FakeYeastar() as pbx:
        seed(halo, hudu, pbx)
        yield halo, hudu, pbx
