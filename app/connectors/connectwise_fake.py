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

  * COMPANY CONFIGURATIONS, added for the PowerShell module's inventory drift function: `GET /company/configurations`, `GET /company/configurations/{id}`, `POST /company/configurations` and
    `PATCH /company/configurations/{id}`, from docs/vendor-contract/connectwise/connectwise-manage-openapi-configurations-extract.txt (the `Company.Configuration` schema requires `name`, `type` and
    `company`, caps `name`, `deviceIdentifier` and the other strings at the lengths it lists, and gives the success statuses 200, 201 and 200; it states no error status or body).

Its own choices, UNVERIFIED against ConnectWise and written down in docs/MSP_SOURCES.md: the 401 for a wrong key or a missing `clientId` (third party sources say 401, no saved page does),
the `Retry-After` on a 429 (no saved page says ConnectWise sends one), the shape of `/system/info`, the page cap a test sets, and the `conditions` parameter, which it records and
IGNORES (the grammar is on no saved page, so it implements none). For the writes it invents: 415 unless the request is `application/json`, 400 with `{"code": "InvalidObject"}` for a body it cannot
use, the JSON Patch ops it accepts (`replace` and `add`, on `/priority`, `/status`, `/board`, `/type`, `/team` and `/owner`, each with an object value naming an `id`), that a priority id
must be one of `priorities`, and that `initialDescription` becomes the ticket's first note. Real ConnectWise may differ on every one of these.
For the configurations it invents the same 415 and 400 rules, the patch paths it accepts (`replace` and `add` on /name, /deviceIdentifier, /serialNumber, /modelNumber, /tagNumber, /osType, /osInfo,
/ipAddress, /macAddress, /notes and /activeFlag with a plain value, and /status and /type with an object naming an id), the type and status id tables below, that a type or status id must be in them,
and that `conditions` is recorded and ignored (its grammar is on no saved page).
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
        #: Company configurations (the PSA's device records), and the id tables a write may name (the stand-in's own: a real tenant's ids are its own).
        self.configurations: list[dict[str, Any]] = []
        self.config_types: dict[int, str] = {1: "Server", 2: "Workstation", 3: "Network device"}
        self.config_statuses: dict[int, str] = {1: "Active", 2: "Inactive"}
        #: Configuration ids whose PATCH is answered 200 and then does not take effect: the knob that proves the inventory function trusts a read back, not an answer.
        self.lossy_config_patches: set[int] = set()
        #: A POST of a configuration is answered 201 but the stored record carries no deviceIdentifier: proves the inventory fix reads the uid back from the record.
        self.forget_identifier = False
        #: A POST of a configuration is answered 201 but the stored record carries no deviceIdentifier: proves the inventory fix reads the uid back from the record.
        self.forget_identifier = False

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

    def add_configuration(self, cid: int, name: str, company_id: int = 5, *, device_identifier: str | None = None, type_id: int = 1, status_id: int = 1, active: bool = True,
                          **fields: Any) -> dict[str, Any]:
        row: dict[str, Any] = {"id": cid, "name": name, "type": {"id": type_id, "name": self.config_types.get(type_id, "Type %d" % type_id)},
                               "status": {"id": status_id, "name": self.config_statuses.get(status_id, "Status %d" % status_id)},
                               "company": {"id": company_id, "identifier": "C%d" % company_id, "name": "Company %d" % company_id}, "activeFlag": active, "_info": {"lastUpdated": iso(datetime.now(timezone.utc))}}
        if device_identifier is not None:
            row["deviceIdentifier"] = device_identifier
        row.update(fields)
        self.configurations.append(row)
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
        if route == "/company/configurations":
            return self._list(route, self.configurations, seen)
        if route.startswith("/company/configurations/"):
            tail = route.rsplit("/", 1)[1]
            for row in self.configurations:
                if str(row["id"]) == tail:
                    return 200, {}, json.dumps(row, cls=DecimalJSON).encode("utf-8")
            return 404, {}, {"code": "NotFound", "message": "configuration not found"}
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
        if seen.method == "POST" and route == "/company/configurations":
            return self._create_configuration(body)
        cparts = route.strip("/").split("/")
        if seen.method == "PATCH" and len(cparts) == 3 and cparts[:2] == ["company", "configurations"] and cparts[2].isdigit():
            config = next((r for r in self.configurations if r["id"] == int(cparts[2])), None)
            if config is None:
                return 404, {}, {"code": "NotFound", "message": "configuration not found"}
            return self._patch_configuration(config, body)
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

    # ------------------------------------------------------------------ company configurations

    #: field -> the longest string the OpenAPI schema allows ("Max length: N" in the saved extract)
    CONFIG_TEXT = {"name": 100, "deviceIdentifier": 100, "serialNumber": 250, "modelNumber": 50, "tagNumber": 50, "osType": 250, "osInfo": 250, "ipAddress": 50, "macAddress": 25, "notes": 100000}

    def _ref(self, value: Any, table: dict[int, str]) -> dict[str, Any] | None:
        if not isinstance(value, dict) or not isinstance(value.get("id"), int) or isinstance(value.get("id"), bool) or value["id"] not in table:
            return None
        return {"id": value["id"], "name": table[value["id"]]}

    def _create_configuration(self, body: Any) -> Answer:
        if not isinstance(body, dict):
            return self._bad("a configuration is an object")
        name = body.get("name")
        if not isinstance(name, str) or not name.strip() or len(name) > self.CONFIG_TEXT["name"]:
            return self._bad("name is required, at most 100 characters")
        kind = self._ref(body.get("type"), self.config_types)
        if kind is None:
            return self._bad("type is required and names an id this tenant has")
        company = body.get("company")
        if not isinstance(company, dict) or not isinstance(company.get("id"), int) or isinstance(company.get("id"), bool):
            return self._bad("company is required and names an id")
        status = self._ref(body.get("status"), self.config_statuses) if body.get("status") is not None else {"id": 1, "name": self.config_statuses[1]}
        if status is None:
            return self._bad("status names an id this tenant does not have")
        extra: dict[str, Any] = {}
        for key, limit in self.CONFIG_TEXT.items():
            if key in ("name",) or key not in body:
                continue
            if not isinstance(body[key], str) or len(body[key]) > limit:
                return self._bad("%s is a string of at most %d characters" % (key, limit))
            extra[key] = body[key]
        active = body.get("activeFlag", True)
        if not isinstance(active, bool):
            return self._bad("activeFlag is true or false")
        new_id = max([r["id"] for r in self.configurations] + [2000]) + 1
        if self.forget_identifier:
            extra.pop("deviceIdentifier", None)
        if self.forget_identifier:
            extra.pop("deviceIdentifier", None)
        row = self.add_configuration(new_id, name.strip(), company["id"], type_id=kind["id"], status_id=status["id"], active=active, **extra)
        row["company"] = {"id": company["id"], "identifier": str(company.get("identifier") or "C%d" % company["id"]), "name": str(company.get("name") or "Company %d" % company["id"])}
        self.writes.append(("POST", "/company/configurations", body))
        return 201, {}, json.dumps(row, cls=DecimalJSON).encode("utf-8")

    def _patch_configuration(self, config: dict[str, Any], body: Any) -> Answer:
        if not isinstance(body, list) or not body:
            return self._bad("a patch is a non empty list of operations")
        staged: list[tuple[str, Any]] = []
        for op in body:
            if not isinstance(op, dict) or op.get("op") not in ("replace", "add") or not isinstance(op.get("path"), str) or not op["path"].startswith("/"):
                return self._bad("operation not supported by this stand-in")
            key, value = op["path"][1:], op.get("value")
            if key in self.CONFIG_TEXT:
                if not isinstance(value, str) or (key == "name" and not value.strip()) or len(value) > self.CONFIG_TEXT[key]:
                    return self._bad("%s is a string of at most %d characters" % (key, self.CONFIG_TEXT[key]))
                staged.append((key, value))
            elif key == "activeFlag":
                if not isinstance(value, bool):
                    return self._bad("activeFlag is true or false")
                staged.append((key, value))
            elif key in ("status", "type"):
                ref = self._ref(value, self.config_statuses if key == "status" else self.config_types)
                if ref is None:
                    return self._bad("%s names an id this tenant does not have" % key)
                staged.append((key, ref))
            else:
                return self._bad("path not supported by this stand-in")
        if config["id"] not in self.lossy_config_patches:
            for key, value in staged:
                config[key] = value
        config["_info"] = {**config.get("_info", {}), "lastUpdated": iso(datetime.now(timezone.utc))}
        self.writes.append(("PATCH", "/company/configurations/%d" % config["id"], body))
        return 200, {}, json.dumps(config, cls=DecimalJSON).encode("utf-8")
