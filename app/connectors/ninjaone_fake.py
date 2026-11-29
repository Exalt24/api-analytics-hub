"""A stand-in NinjaOne public API server on 127.0.0.1, for tests.

It speaks real HTTP to the connector and implements what the saved pages describe (docs/MSP_SOURCES.md, section NinjaOne, pages in docs/vendor-contract/ninjaone/):

  * `POST /ws/oauth/token` with `grant_type=client_credentials`, `client_id`, `client_secret` and `scope`, answering `access_token`, `expires_in`, `scope` and `token_type` ("Bearer"), as the client
    credentials flow page shows. A wrong client, a grant type that is not `client_credentials` and a scope the app was not given are refused with an OAuth `error` word.
  * `GET /v2/devices` with `pageSize` and `after` ("Last Node ID from previous page"): a bare array of devices in id order.
  * `GET /v2/alerts`: a bare array of the active alerts, each with its `device`; no paging, as the OpenAPI file gives none.
  * `GET /v2/organizations` with `pageSize`.
  * Every call but the token needs `Authorization: Bearer <a token it issued and has not revoked or expired>`; anything else is a 401.
  * 429 once `throttle_after` calls have been answered.

  * PATCHING AND INVENTORY, added for the PowerShell module (msp-powershell/), from docs/vendor-contract/ninjaone/ninjaone-openapi-patching-and-inventory-extract.txt: `GET /v2/device/{id}`,
    `GET /v2/device/{id}/os-patches` (filters status, type, severity), `/os-patch-installs`, `/software-patches`, `/software-patch-installs`, `/software`, `POST /v2/device/{id}/patch/os/scan`,
    `/patch/os/apply`, `/patch/software/scan`, `/patch/software/apply` (204, or 400 "Device is not applicable" for an offline device, the one error the file lists), and
    `PUT` and `DELETE /v2/device/{id}/maintenance` (the PUT body carries disabledFeatures, start, end and reasonMessage).

Its own choices, UNVERIFIED against NinjaOne and listed in docs/MSP_SOURCES.md: the status of a refused client (401), the status of a wrong grant or scope (400), the form encoding of the token
request, the page cap a test sets, whether a 429 carries `Retry-After`, the unit of every timestamp (seconds with a fraction, or milliseconds when `epoch_unit` says so), and the token's shape.
For the patch routes it also invents: that a route which changes something (apply, scan, maintenance) needs a token whose scope holds `management` and answers 403 otherwise (the file says only that
the three scopes exist); the patch `status` words (PENDING, APPROVED, REJECTED, FAILED for the pending list, and INSTALLED or FAILED for the history, which the file does name); that an apply job
installs only the patches whose status is APPROVED (NinjaOne's own policy decides what is approved, and the file has no route that approves one); 204 for the successes the file lists only as
`default`; the shape of the `maintenance` object; and the knobs a test sets to make an apply fail, do nothing, finish only after some reads, or install more than it should.
"""
from __future__ import annotations

import json
import secrets
from datetime import datetime, timezone
from typing import Any
from urllib.parse import parse_qs

from .fake_http import Answer, FakeHTTP, Seen
from .harvest_fake import DecimalJSON


#: Not a credential: the stand-in's default, built from words so it is plainly a placeholder and not a secret shaped value.
PLACEHOLDER = " ".join(("stand", "in", "client", "phrase"))


class FakeNinjaOne(FakeHTTP):
    def __init__(self, *, client_id: str = "client-abc", client_secret: str = PLACEHOLDER, scopes: tuple[str, ...] = ("monitoring",), expires_in: int = 3600,
                 epoch_unit: str = "seconds", page_cap: int = 1000, throttle_after: int | None = None, retry_after: int | None = None):
        super().__init__()
        self.client_id, self.client_secret, self.scopes, self.expires_in = client_id, client_secret, scopes, expires_in
        self.epoch_unit, self.page_cap = epoch_unit, page_cap
        self.throttle_after, self.retry_after = throttle_after, retry_after
        self.devices: list[dict[str, Any]] = []
        self.alerts: list[dict[str, Any]] = []
        self.access_tokens: set[str] = set()
        self.token_requests: list[dict[str, str]] = []
        self.answered = 0
        self.fail_on: set[int] = set()
        #: Set to make `/v2/devices` ignore `after` and answer the first page again (a changed cursor that loops), or to answer ids that go backwards.
        self.ignore_after = False
        #: The scopes each issued token holds (the stand-in's own rule: a route that changes something needs `management`).
        self.token_scopes: dict[str, set[str]] = {}
        #: Patch state by (device id, "os" | "software"). An OS row is {id, name, severity, status, type, kbNumber, installedAt}; a software row is {id, productIdentifier, title, impact, status, type, installedAt}.
        self.patches: dict[tuple[int, str], list[dict[str, Any]]] = {}
        self.installs: dict[tuple[int, str], list[dict[str, Any]]] = {}
        self.software: dict[int, list[dict[str, Any]]] = {}
        #: device id -> how an apply job behaves: "install" (installs the APPROVED rows, the default), "fail" (the APPROVED rows end FAILED), "noop" (nothing happens), "install-all" (installs every
        #: PENDING and APPROVED row, the knob for a job that installs more than the module expected), "vanish" (the APPROVED rows leave the pending list and the history never records them) or "delay:N" (installs
        #: the APPROVED rows once N more list reads have been answered).
        self.apply_mode: dict[int, str] = {}
        self._delayed: dict[tuple[int, str], int] = {}
        #: Every job submitted, as (device id, "os-apply" | "os-scan" | "software-apply" | "software-scan").
        self.jobs: list[tuple[int, str]] = []
        #: Every maintenance call answered, as (method, device id, body).
        self.maintenance_calls: list[tuple[str, int, Any]] = []

    def stamp(self, moment: datetime | None) -> float | None:
        if moment is None:
            return None
        seconds = moment.timestamp()
        return seconds * 1000 if self.epoch_unit == "milliseconds" else seconds

    # ------------------------------------------------------------------ data

    def add_device(self, did: int, name: str | None = "SRV-01", *, offline: bool = False, node_class: str = "WINDOWS_SERVER", org: int | None = 1,
                   last_contact: datetime | None = None) -> dict[str, Any]:
        row: dict[str, Any] = {"id": did, "uid": "00000000-0000-0000-0000-%012d" % did, "organizationId": org, "locationId": 1, "nodeClass": node_class, "approvalStatus": "APPROVED",
                               "offline": offline, "displayName": name, "systemName": (name or "x").lower(), "dnsName": "%s.local" % (name or "x").lower(), "created": self.stamp(last_contact),
                               "lastContact": self.stamp(last_contact), "tags": []}
        if name is None:
            del row["displayName"]
        self.devices.append(row)
        return row

    def add_alert(self, uid: str, device_id: int, created: datetime, *, source_type: str = "CONDITION_AGENT_DISK_FREE_SPACE", source_name: str | None = "Disk free space low",
                  subject: str | None = "Free space below 10 percent", severity: str | None = "MAJOR", device_name: str | None = "SRV-01", org: int | None = 1) -> dict[str, Any]:
        row: dict[str, Any] = {"uid": uid, "deviceId": device_id, "message": "msg", "createTime": self.stamp(created), "updateTime": self.stamp(created), "sourceType": source_type,
                               "sourceName": source_name, "subject": subject, "severity": severity, "priority": "NONE",
                               "device": {"id": device_id, "organizationId": org, "displayName": device_name, "offline": False}}
        self.alerts.append(row)
        return row

    def revoke_tokens(self) -> None:
        self.access_tokens.clear()
        self.token_scopes.clear()

    def add_patch(self, device_id: int, pid: str, *, kind: str = "os", name: str = "Cumulative Update", severity: str = "CRITICAL", status: str = "APPROVED", ptype: str = "SECURITY_UPDATES",
                  kb: str | None = "KB5000001") -> dict[str, Any]:
        """A pending, approved, rejected or failed patch of one device. `severity` is the impact of a software patch, and `name` its title."""
        if kind == "os":
            row = {"id": pid, "name": name, "severity": severity, "status": status, "type": ptype, "kbNumber": kb, "installedAt": None}
        else:
            row = {"id": pid, "productIdentifier": "11111111-1111-1111-1111-111111111111", "title": name, "impact": severity, "status": status, "type": ptype, "installedAt": None}
        self.patches.setdefault((device_id, kind), []).append(row)
        return row

    def _device(self, did: int) -> dict[str, Any] | None:
        return next((d for d in self.devices if d["id"] == did), None)

    def _run_apply(self, did: int, kind: str) -> None:
        mode = self.apply_mode.get(did, "install")
        rows = self.patches.setdefault((did, kind), [])
        now = self.stamp(datetime.now(timezone.utc))
        if mode == "noop":
            return
        if mode.startswith("delay:") and (did, kind) not in self._delayed:
            self._delayed[(did, kind)] = int(mode.split(":")[1])
            return
        wanted = ("PENDING", "APPROVED") if mode == "install-all" else ("APPROVED",)
        for row in list(rows):
            if row["status"] not in wanted:
                continue
            if mode == "vanish":
                rows.remove(row)
            elif mode == "fail":
                row["status"], row["installedAt"] = "FAILED", now
                self.installs.setdefault((did, kind), []).append({**row, "status": "FAILED"})
            else:
                rows.remove(row)
                self.installs.setdefault((did, kind), []).append({**row, "status": "INSTALLED", "installedAt": now})

    def _tick_delay(self, did: int, kind: str) -> None:
        left = self._delayed.get((did, kind))
        if left is None:
            return
        if left <= 0:
            del self._delayed[(did, kind)]
            self.apply_mode[did] = "install"
            self._run_apply(did, kind)
            return
        self._delayed[(did, kind)] = left - 1

    # ------------------------------------------------------------------ routing

    def answer(self, seen: Seen) -> Answer:
        if seen.path == "/ws/oauth/token":
            return self._token(seen)
        auth = seen.headers.get("authorization", "")
        if not auth.startswith("Bearer ") or auth[7:] not in self.access_tokens:
            return 401, {}, {"error": "unauthorized"}
        if seen.method not in ("GET", "POST", "PUT", "DELETE"):
            return 405, {}, {"error": "method not allowed"}
        self.answered += 1
        if self.answered in self.fail_on:
            return 503, {}, {"error": "unavailable"}
        if self.throttle_after is not None and self.answered > self.throttle_after:
            return 429, ({"Retry-After": str(self.retry_after)} if self.retry_after is not None else {}), {"error": "slow down"}
        if seen.method != "GET":
            if seen.path.startswith("/v2/device/"):
                return self._device_write(seen, self.token_scopes.get(auth[7:], set()))
            return 405, {}, {"error": "method not allowed"}
        if seen.path == "/v2/devices":
            return self._devices(seen)
        if seen.path == "/v2/alerts":
            return 200, {}, json.dumps(self.alerts, cls=DecimalJSON).encode("utf-8")
        if seen.path == "/v2/organizations":
            try:
                size = int(seen.query.get("pageSize", "10"))
            except ValueError:
                return 400, {}, {"error": "bad pageSize"}
            return 200, {}, [{"id": 1, "name": "Acme", "description": "", "nodeApprovalMode": "AUTOMATIC"}][:max(size, 0)]
        if seen.path.startswith("/v2/device/"):
            return self._device_read(seen)
        return 404, {}, {"error": "not found"}

    # ------------------------------------------------------------------ patching, software and maintenance (the stand-in's reading of the saved OpenAPI extract)

    @staticmethod
    def _split(path: str) -> tuple[int | None, list[str]]:
        parts = path.strip("/").split("/")          # v2 / device / {id} / ...
        if len(parts) < 3 or not parts[2].isdigit():
            return None, []
        return int(parts[2]), parts[3:]

    def _device_read(self, seen: Seen) -> Answer:
        did, rest = self._split(seen.path)
        device = None if did is None else self._device(did)
        if device is None:
            return 404, {}, {"error": "device not found"}
        if not rest:
            return 200, {}, json.dumps(device, cls=DecimalJSON).encode("utf-8")
        route = "/".join(rest)
        if route in ("os-patches", "software-patches"):
            kind = "os" if route == "os-patches" else "software"
            self._tick_delay(did, kind)
            fields = ("status", "type", "severity") if kind == "os" else ("status", "type", "impact", "productIdentifier")
            return 200, {}, self._filtered(self.patches.get((did, kind), []), seen.query, fields)
        if route in ("os-patch-installs", "software-patch-installs"):
            kind = "os" if route == "os-patch-installs" else "software"
            rows = self._filtered(self.installs.get((did, kind), []), seen.query, ("status", "type", "impact", "productIdentifier"))
            return 200, {}, self._by_date(rows, seen.query)
        if route == "software":
            return 200, {}, self.software.get(did, [])
        return 404, {}, {"error": "not found"}

    @staticmethod
    def _filtered(rows: list[dict[str, Any]], query: dict[str, str], fields: tuple[str, ...]) -> list[dict[str, Any]]:
        out = list(rows)
        for name in fields:
            if name in query:
                out = [r for r in out if str(r.get(name)) == query[name]]
        return out

    def _by_date(self, rows: list[dict[str, Any]], query: dict[str, str]) -> list[dict[str, Any]]:
        def seconds(text: str) -> float | None:
            try:
                value = float(text)
                return value / 1000 if value > 1e11 else value
            except ValueError:
                try:
                    return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
                except ValueError:
                    return None

        def at(row: dict[str, Any]) -> float | None:
            v = row.get("installedAt")
            return None if v is None else (v / 1000 if self.epoch_unit == "milliseconds" else v)

        for key, keep in (("installedBefore", lambda a, b: a < b), ("installedAfter", lambda a, b: a > b)):
            if key in query:
                limit = seconds(query[key])
                if limit is not None:
                    rows = [r for r in rows if at(r) is not None and keep(at(r), limit)]
        return rows

    def _device_write(self, seen: Seen, scopes: set[str]) -> Answer:
        did, rest = self._split(seen.path)
        device = None if did is None else self._device(did)
        if device is None:
            return 404, {}, {"error": "device not found"}
        if "management" not in scopes:
            return 403, {}, {"error": "insufficient_scope"}
        route = "/".join(rest)
        if seen.method == "POST" and route in ("patch/os/apply", "patch/os/scan", "patch/software/apply", "patch/software/scan"):
            _, kind, verb = route.split("/")
            self.jobs.append((did, "%s-%s" % (kind, verb)))
            if device.get("offline"):
                return 400, {}, {"error": "Device is not applicable for %s %s." % (kind, verb)}
            if verb == "apply":
                self._run_apply(did, kind)
            return 204, {}, b""
        if route == "maintenance" and seen.method == "PUT":
            try:
                body = json.loads(seen.body.decode("utf-8")) if seen.body else None
            except ValueError:
                body = None
            if not isinstance(body, dict) or not isinstance(body.get("end"), (int, float, str)) or isinstance(body.get("end"), bool):
                return 400, {}, {"error": "end is required"}
            if not isinstance(body.get("disabledFeatures", []), list):
                return 400, {}, {"error": "disabledFeatures is a list"}
            self.maintenance_calls.append(("PUT", did, body))
            device["maintenance"] = {"status": "PENDING", "start": body.get("start"), "end": body["end"], "disabledFeatures": list(body.get("disabledFeatures", [])), "reasonMessage": body.get("reasonMessage")}
            return 204, {}, b""
        if route == "maintenance" and seen.method == "DELETE":
            self.maintenance_calls.append(("DELETE", did, None))
            device.pop("maintenance", None)
            return 204, {}, b""
        return 404, {}, {"error": "not found"}

    def _token(self, seen: Seen) -> Answer:
        form = {k: v[0] for k, v in parse_qs(seen.body.decode("utf-8"), keep_blank_values=True).items()}
        self.token_requests.append(form)
        if form.get("grant_type") != "client_credentials":
            return 400, {}, {"error": "unsupported_grant_type"}
        if form.get("client_id") != self.client_id or form.get("client_secret") != self.client_secret:
            return 401, {}, {"error": "invalid_client"}
        asked = form.get("scope", " ".join(self.scopes)).split()
        if not set(asked) <= set(self.scopes):
            return 400, {}, {"error": "invalid_scope"}
        token = secrets.token_urlsafe(24)
        self.access_tokens.add(token)
        self.token_scopes[token] = set(asked)
        return 200, {}, {"access_token": token, "expires_in": self.expires_in, "scope": " ".join(asked), "token_type": "Bearer"}

    def _devices(self, seen: Seen) -> Answer:
        try:
            size = int(seen.query.get("pageSize", "100"))
        except ValueError:
            size = -1
        if size < 1:
            return 400, {}, {"error": "bad pageSize"}
        size = min(size, self.page_cap)
        rows = sorted(self.devices, key=lambda r: r["id"])
        after = 0 if self.ignore_after else int(seen.query.get("after", "0"))
        chunk = [r for r in rows if r["id"] > after][:size]
        return 200, {}, json.dumps(chunk, cls=DecimalJSON).encode("utf-8")
