"""A stand-in ConnectWise Manage API server on 127.0.0.1, for tests.

It speaks real HTTP to the connector and implements what the saved pages describe (docs/MSP_SOURCES.md, section ConnectWise), which are NOT ConnectWise's own pages (the
developer portal needs a login and refuses a free mailbox address at registration):

  * `Authorization: Basic base64(company+publicKey:privateKey)` and a `clientId` header on every request (the OpenAPI file marks `clientId` required, the blog post shows both).
  * `GET {api_path}/system/info`, `/service/tickets`, `/service/tickets/{id}` and `/time/entries`.
  * Forward-only paging when the request carries `pagination-type: forward-only`: records in id order, `pageSize`, a `pageId` that acts "like an additional condition of Id > pageId"
    (the blog's words), and a `Link: <url>; rel="next"` header while more remain. Without that header: navigable paging by `page`, with `rel="next"` and `rel="last"`.
  * 429 with a `Retry-After` header once `throttle_after` requests have been answered.
  * WRITES, added for the PowerShell module (msp-powershell/): `POST /service/tickets`, `PATCH /service/tickets/{id}` and `POST /service/tickets/{id}/notes`. The saved OpenAPI extract for these
    (docs/vendor-contract/connectwise/connectwise-manage-openapi-write-extract.txt) gives the three routes, the Ticket and ServiceNote fields, that a ticket needs `summary` and `company`,
    and that a PATCH body is a list of `{op, path, value}` objects whose `value` is typed `object`; its success statuses are 201, 200 and 201. It gives no error status or body and no path grammar.

Its own choices, UNVERIFIED against ConnectWise and written down in docs/MSP_SOURCES.md: the 401 for a wrong key or a missing `clientId` (third party sources say 401, no saved page does),
the `Retry-After` on a 429 (no saved page says ConnectWise sends one), the shape of `/system/info`, the page cap a test sets, and the `conditions` parameter, which it records and
IGNORES (the grammar is on no saved page, so it implements none). For the writes it invents: 415 unless the request is `application/json`, 400 with `{"code": "InvalidObject"}` for a body it cannot
use, the JSON Patch ops it accepts (`replace` and `add`, on `/priority`, `/status`, `/board`, `/type`, `/team` and `/owner`, each with an object value naming an `id`), that a priority id
must be one of `priorities`, and that `initialDescription` becomes the ticket's first note. Real ConnectWise may differ on every one of these.
"""
from __future__ import annotations

import base64
import json
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlencode

from .fake_http import Answer, FakeHTTP, Seen
from .harvest_fake import DecimalJSON


def iso(moment: datetime | None) -> str | None:
    return None if moment is None else moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class FakeConnectWise(FakeHTTP):
    def __init__(self, *, company: str = "acme", public_key: str = "pubkey", private_key: str = "privkey", client_id: str = "client-guid-1234",
                 api_path: str = "/v4_6_release/apis/3.0", throttle_after: int | None = None, retry_after: int = 7, page_cap: int = 1000):
        super().__init__()
        self.company, self.public_key, self.private_key, self.client_id = company, public_key, private_key, client_id
        self.api_path = api_path
        self.throttle_after, self.retry_after, self.page_cap = throttle_after, retry_after, page_cap
        self.tickets: list[dict[str, Any]] = []
        self.entries: list[dict[str, Any]] = []
        #: What `GET /service/tickets/{id}` answers over the list's values: the current SLA times of an active ticket.
        self.fresh: dict[int, dict[str, Any]] = {}
        self.answered = 0
        self.fail_on: set[int] = set()
        #: A URL for `Link rel="next"` to name instead of the real one, for the test that checks the keys never leave.
        self.next_override: str | None = None
        #: Set to send `Link` on the last page too, naming the first page again (a changed cursor that loops).
        self.loop_back = False
        #: The priority ids a write may name: id -> name (the stand-in's own table; a real tenant's ids are its own).
        self.priorities: dict[int, str] = {1: "Priority 1 - Critical", 2: "Priority 2 - High", 3: "Priority 3 - Normal", 4: "Priority 4 - Low"}
        #: Notes by ticket id, in the order written.
        self.notes: dict[int, list[dict[str, Any]]] = {}
        #: Every write the stand-in accepted, as (method, route, body), for a test to read.
        self.writes: list[tuple[str, str, Any]] = []

    @property
    def api_url(self) -> str:
        return self.url + self.api_path

    @property
    def basic(self) -> str:
        return base64.b64encode(("%s+%s:%s" % (self.company, self.public_key, self.private_key)).encode()).decode()

    # ------------------------------------------------------------------ data

    def add_ticket(self, tid: int, opened: datetime, *, summary: str = "Printer is offline", board: str = "Service Board", ttype: str | None = "Incident",
                   priority: str | None = "Priority 3 - Normal", status: str = "New", company: str | None = "Acme Co", closed_at: datetime | None = None,
                   resolved_at: datetime | None = None, responded_at: datetime | None = None, respond_goal: datetime | None = None,
                   resolution_goal: datetime | None = None) -> dict[str, Any]:
        row: dict[str, Any] = {
            "id": tid, "summary": summary, "recordType": "ServiceTicket", "board": {"id": 1, "name": board}, "status": {"id": 2, "name": status},
            "company": None if company is None else {"id": 5, "identifier": "ACME", "name": company},
            "type": None if ttype is None else {"id": 3, "name": ttype},
            "priority": None if priority is None else {"id": 4, "name": priority, "sort": 3},
            "closedFlag": closed_at is not None, "actualHours": 0.0,
            "_info": {"lastUpdated": iso(opened), "updatedBy": "kim", "dateEntered": iso(opened), "enteredBy": "kim"}}
        if closed_at is not None:
            row["closedDate"] = iso(closed_at)
        for key, value in (("dateResolved", resolved_at), ("dateResponded", responded_at), ("respondByGoalUTC", respond_goal), ("resolutionGoalUTC", resolution_goal)):
            if value is not None:
                row[key] = iso(value)
        self.tickets.append(row)
        return row

    def add_time(self, eid: int, start: datetime, hours: Any, *, ticket: int | None = None, member: str = "Kim Allen") -> dict[str, Any]:
        row: dict[str, Any] = {"id": eid, "member": {"id": 9, "identifier": "KAllen", "name": member}, "timeStart": iso(start), "actualHours": hours,
                               "billableOption": "Billable", "_info": {"lastUpdated": iso(start)}}
        if ticket is not None:
            row["ticket"] = {"id": ticket, "summary": "x"}
            row["chargeToId"], row["chargeToType"] = ticket, "ServiceTicket"
        self.entries.append(row)
        return row

    # ------------------------------------------------------------------ routing

    def answer(self, seen: Seen) -> Answer:
        if seen.method not in ("GET", "POST", "PATCH"):
            return 405, {}, {"code": "MethodNotAllowed", "message": "method not allowed"}
        if seen.headers.get("authorization") != "Basic " + self.basic or seen.headers.get("clientid") != self.client_id:
            return 401, {}, {"code": "Unauthorized", "message": "Unauthorized"}
        self.answered += 1
        if self.answered in self.fail_on:
            return 503, {}, {"code": "ServiceUnavailable", "message": "unavailable"}
        if self.throttle_after is not None and self.answered > self.throttle_after:
            return 429, {"Retry-After": str(self.retry_after)}, {"code": "TooManyRequests", "message": "slow down"}
        path = seen.path
        if not path.startswith(self.api_path + "/"):
            return 404, {}, {"code": "NotFound", "message": "not found"}
        route = path[len(self.api_path):]
        if seen.method != "GET":
            return self._write(route, seen)
        if route == "/system/info":
            return 200, {}, {"version": "v2026.1.1", "isCloud": True, "serverTimeZone": "Eastern Standard Time"}
        if route == "/service/tickets":
            return self._list(route, self.tickets, seen)
        if route == "/time/entries":
            return self._list(route, self.entries, seen)
        if route.startswith("/service/tickets/"):
            tail = route.rsplit("/", 1)[1]
            for row in self.tickets:
                if str(row["id"]) == tail:
                    return 200, {}, json.dumps({**row, **self.fresh.get(row["id"], {})}, cls=DecimalJSON).encode("utf-8")
            return 404, {}, {"code": "NotFound", "message": "ticket not found"}
        return 404, {}, {"code": "NotFound", "message": "not found"}

    def _list(self, route: str, rows: list[dict], seen: Seen) -> Answer:
        try:
            size = int(seen.query.get("pageSize", "25"))
        except ValueError:
            size = -1
        if not 1 <= size <= 1000:
            return 400, {}, {"code": "InvalidParameter", "message": "pageSize must be 1 to 1000"}
        size = min(size, self.page_cap)
        rows = sorted(rows, key=lambda r: r["id"])
        forward = seen.headers.get("pagination-type") == "forward-only"
        base = self.api_url + route
        if forward:
            after = int(seen.query.get("pageId", "0"))
            chunk = [r for r in rows if r["id"] > after][:size]
            more = bool(chunk) and chunk[-1]["id"] < rows[-1]["id"]
            links = []
            if more or self.loop_back:
                nxt = self.next_override or "%s?%s" % (base, urlencode({"pageSize": size, "page": 1, "pageId": chunk[-1]["id"] if more else 0}))
                links.append('<%s>; rel="next"' % nxt)
        else:
            page = int(seen.query.get("page", "1"))
            chunk = rows[(page - 1) * size: page * size]
            last = max(1, -(-len(rows) // size))
            links = []
            if page < last:
                links.append('<%s?%s>; rel="next"' % (base, urlencode({"pageSize": size, "page": page + 1})))
            links.append('<%s?%s>; rel="last"' % (base, urlencode({"pageSize": size, "page": last})))
        headers = {"Link": ", ".join(links)} if links else {}
        return 200, headers, json.dumps(chunk, cls=DecimalJSON).encode("utf-8")

    # ------------------------------------------------------------------ writes

    def _bad(self, message: str) -> Answer:
        return 400, {}, {"code": "InvalidObject", "message": message}

    def _write(self, route: str, seen: Seen) -> Answer:
        if not seen.headers.get("content-type", "").lower().startswith("application/json"):
            return 415, {}, {"code": "UnsupportedMediaType", "message": "send application/json"}
        try:
            body = json.loads(seen.body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return self._bad("body is not JSON")
        if seen.method == "POST" and route == "/service/tickets":
            return self._create(body)
        parts = route.strip("/").split("/")
        if len(parts) >= 3 and parts[:2] == ["service", "tickets"] and parts[2].isdigit():
            ticket = next((r for r in self.tickets if r["id"] == int(parts[2])), None)
            if ticket is None:
                return 404, {}, {"code": "NotFound", "message": "ticket not found"}
            if seen.method == "PATCH" and len(parts) == 3:
                return self._patch(ticket, body)
            if seen.method == "POST" and len(parts) == 4 and parts[3] == "notes":
                return self._note(ticket, body)
        return 404, {}, {"code": "NotFound", "message": "not found"}

    def _next_id(self) -> int:
        ids = [r["id"] for r in self.tickets] + [n["id"] for notes in self.notes.values() for n in notes]
        return max(ids + [1000]) + 1

    def _create(self, body: Any) -> Answer:
        if not isinstance(body, dict):
            return self._bad("a ticket is an object")
        summary, company = body.get("summary"), body.get("company")
        if not isinstance(summary, str) or not summary.strip() or len(summary) > 100:
            return self._bad("summary is required, at most 100 characters")
        if not isinstance(company, dict) or not isinstance(company.get("id"), int) or isinstance(company.get("id"), bool):
            return self._bad("company is required and names an id")
        priority = body.get("priority")
        if priority is not None and (not isinstance(priority, dict) or priority.get("id") not in self.priorities):
            return self._bad("priority names an id this tenant does not have")
        board = body.get("board")
        row = self.add_ticket(self._next_id(), datetime.now(timezone.utc), summary=summary.strip(), board=board.get("name", "Service Board") if isinstance(board, dict) else "Service Board",
                              ttype=None, priority=None, company=str(company.get("name") or "Acme Co"))
        row["priority"] = None if priority is None else {"id": priority["id"], "name": self.priorities[priority["id"]], "sort": priority["id"]}
        row["company"] = {"id": company["id"], "identifier": str(company.get("identifier") or "ACME"), "name": str(company.get("name") or "Acme Co")}
        initial = body.get("initialDescription")
        if isinstance(initial, str) and initial.strip():
            self._add_note(row["id"], initial, detail=True, internal=False)
        self.writes.append(("POST", "/service/tickets", body))
        return 201, {}, json.dumps(row, cls=DecimalJSON).encode("utf-8")

    def _patch(self, ticket: dict[str, Any], body: Any) -> Answer:
        if not isinstance(body, list) or not body:
            return self._bad("a patch is a non empty list of operations")
        refs = {"/priority": "priority", "/status": "status", "/board": "board", "/type": "type", "/team": "team", "/owner": "owner"}
        staged: list[tuple[str, dict[str, Any]]] = []
        for op in body:
            if not isinstance(op, dict) or op.get("op") not in ("replace", "add") or op.get("path") not in refs:
                return self._bad("operation not supported by this stand-in")
            value = op.get("value")
            if not isinstance(value, dict) or not isinstance(value.get("id"), int) or isinstance(value.get("id"), bool):
                return self._bad("value must be an object naming an id")
            if op["path"] == "/priority":
                if value["id"] not in self.priorities:
                    return self._bad("priority names an id this tenant does not have")
                value = {"id": value["id"], "name": self.priorities[value["id"]], "sort": value["id"]}
            staged.append((refs[op["path"]], value))
        for key, value in staged:
            ticket[key] = value
        ticket["_info"] = {**ticket.get("_info", {}), "lastUpdated": iso(datetime.now(timezone.utc))}
        self.writes.append(("PATCH", "/service/tickets/%d" % ticket["id"], body))
        return 200, {}, json.dumps(ticket, cls=DecimalJSON).encode("utf-8")

    def _add_note(self, tid: int, text: str, *, detail: bool, internal: bool) -> dict[str, Any]:
        note = {"id": self._next_id(), "ticketId": tid, "text": text, "detailDescriptionFlag": detail, "internalAnalysisFlag": internal, "resolutionFlag": False,
                "_info": {"dateEntered": iso(datetime.now(timezone.utc))}}
        self.notes.setdefault(tid, []).append(note)
        return note

    def _note(self, ticket: dict[str, Any], body: Any) -> Answer:
        if not isinstance(body, dict) or not isinstance(body.get("text"), str) or not body["text"].strip():
            return self._bad("text is required")
        note = self._add_note(ticket["id"], body["text"], detail=bool(body.get("detailDescriptionFlag")), internal=bool(body.get("internalAnalysisFlag")))
        self.writes.append(("POST", "/service/tickets/%d/notes" % ticket["id"], body))
        return 201, {}, note
