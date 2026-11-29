# LIFESPAN: permanent (the process the PowerShell module's Pester tests talk to; it is the existing Python stand-ins behind one command line)
"""The NinjaOne and ConnectWise stand-ins as one process, for the Pester tests of msp-powershell/.

It starts `FakeNinjaOne`, `FakeConnectWise` (app/connectors/*_fake.py, the same servers the Python connector tests use) and `FakeGraphUsers` (tests/graph_users_fake.py) on 127.0.0.1 and a small CONTROL server beside them, then prints
one JSON line saying where each listens and what credentials they accept, and serves until stdin closes, a SIGTERM arrives or `POST /control/stop` is called.

The control server is how a test sets a world up and reads what the module did, because PowerShell cannot reach into this process:

    POST /control/seed             {"alerts": [...], "devices": [...], "tickets": [...], "patches": [...], "software": {...}, "applyModes": {...}, "configurations": [...], "graph": {...}}
                                                                                              replace the world
    POST /control/clear-alert      {"uid": "..."}                                             the alert stops being active (what a fix does)
    POST /control/fault            {"target": "ninja"|"cw"|"graph", "status": 429, "headers": {...}, "count": 2, "drop": false}
    POST /control/revoke-tokens    {}                                                         NinjaOne forgets every token it issued
    POST /control/config           {"cw_page_cap": 2, "cw_next_override": "...", "cw_loop_back": true, "ninja_expires_in": 3600, "ninja_scopes": ["monitoring", "management"], "graph_page": 2,
                                    "graph_next_override": "...", "graph_loop_back": true, "graph_permissions": [...]}
    GET  /control/state                                                                      tickets, notes, writes, patches, jobs, configurations, the Graph tenant and request counts, as JSON
    POST /control/stop

It is a test double written for these tests. It binds loopback only and has no authentication of its own.
"""
from __future__ import annotations

import json
import signal
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.connectors.connectwise_fake import FakeConnectWise  # noqa: E402
from app.connectors.fake_http import Answer, Fault, FakeHTTP, Seen  # noqa: E402
from app.connectors.ninjaone_fake import FakeNinjaOne  # noqa: E402
from tests.graph_users_fake import FakeGraphUsers  # noqa: E402

#: Not a credential: built from words so it is plainly a placeholder.
GRAPH_TOKEN = " ".join(("stand", "in", "graph", "access", "phrase")).replace(" ", "-")


def _when(value: str | None) -> datetime:
    if not value:
        return datetime.now(timezone.utc)
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


class Control(FakeHTTP):
    def __init__(self, ninja: FakeNinjaOne, cw: FakeConnectWise, graph: FakeGraphUsers, stop: threading.Event):
        super().__init__()
        self.ninja, self.cw, self.graph, self.stop = ninja, cw, graph, stop

    def answer(self, seen: Seen) -> Answer:
        body = json.loads(seen.body.decode("utf-8")) if seen.body else {}
        route = seen.path
        if seen.method == "GET" and route == "/control/state":
            return 200, {}, self.state()
        if seen.method != "POST":
            return 405, {}, {"error": "method"}
        if route == "/control/seed":
            self.seed(body)
            return 200, {}, {"ok": True, "alerts": len(self.ninja.alerts), "tickets": len(self.cw.tickets)}
        if route == "/control/clear-alert":
            before = len(self.ninja.alerts)
            self.ninja.alerts[:] = [a for a in self.ninja.alerts if a["uid"] != body.get("uid")]
            return 200, {}, {"ok": True, "removed": before - len(self.ninja.alerts)}
        if route == "/control/fault":
            target = {"ninja": self.ninja, "cw": self.cw, "graph": self.graph}.get(body.get("target"))
            if target is None:
                return 400, {}, {"error": "target must be ninja, cw or graph"}
            for _ in range(int(body.get("count", 1))):
                target.faults.append(Fault(int(body.get("status", 500)), body.get("body"), dict(body.get("headers", {})), bool(body.get("drop", False))))
            return 200, {}, {"ok": True}
        if route == "/control/revoke-tokens":
            self.ninja.revoke_tokens()
            return 200, {}, {"ok": True}
        if route == "/control/config":
            if "cw_page_cap" in body:
                self.cw.page_cap = int(body["cw_page_cap"])
            if "cw_next_override" in body:
                self.cw.next_override = body["cw_next_override"]
            if "cw_loop_back" in body:
                self.cw.loop_back = bool(body["cw_loop_back"])
            if "ninja_expires_in" in body:
                self.ninja.expires_in = int(body["ninja_expires_in"])
            if "ninja_scopes" in body:
                self.ninja.scopes = tuple(body["ninja_scopes"])
            if "graph_page" in body:
                self.graph.default_page = int(body["graph_page"])
            if "graph_next_override" in body:
                self.graph.next_override = body["graph_next_override"]
            if "graph_loop_back" in body:
                self.graph.loop_back = bool(body["graph_loop_back"])
            if "cw_lossy_config_patches" in body:
                self.cw.lossy_config_patches = set(body["cw_lossy_config_patches"])
            if "cw_forget_identifier" in body:
                self.cw.forget_identifier = bool(body["cw_forget_identifier"])
            if "cw_lossy_config_patches" in body:
                self.cw.lossy_config_patches = set(body["cw_lossy_config_patches"])
            if "cw_forget_identifier" in body:
                self.cw.forget_identifier = bool(body["cw_forget_identifier"])
            if "graph_permissions" in body:
                for tenant in self.graph.tenants.values():
                    tenant.permissions = set(body["graph_permissions"])
            return 200, {}, {"ok": True}
        if route == "/control/stop":
            self.stop.set()
            return 200, {}, {"ok": True}
        return 404, {}, {"error": "not found"}

    def seed(self, body: dict) -> None:
        self.ninja.devices.clear()
        self.ninja.alerts.clear()
        self.cw.tickets.clear()
        self.cw.notes.clear()
        self.cw.writes.clear()
        self.cw.page_cap, self.cw.next_override, self.cw.loop_back = 1000, None, False
        self.ninja.expires_in = 3600
        self.ninja.faults.clear()
        self.cw.faults.clear()
        self.ninja.requests.clear()
        self.cw.requests.clear()
        self.ninja.token_requests.clear()
        self.ninja.access_tokens.clear()
        self.ninja.answered = self.cw.answered = 0
        self.ninja.scopes = ("monitoring",)
        self.ninja.patches.clear()
        self.ninja.installs.clear()
        self.ninja.software.clear()
        self.ninja.apply_mode.clear()
        self.ninja._delayed.clear()
        self.ninja.jobs.clear()
        self.ninja.maintenance_calls.clear()
        self.ninja.token_scopes.clear()
        self.cw.configurations.clear()
        self.cw.lossy_config_patches.clear()
        self.cw.forget_identifier = False
        self.cw.forget_identifier = False
        self.graph.tenants.clear()
        self.graph.faults.clear()
        self.graph.requests.clear()
        self.graph.default_page, self.graph.next_override, self.graph.loop_back = 100, None, False
        for d in body.get("devices", []):
            row = self.ninja.add_device(d["id"], d.get("name", "SRV-01"), offline=bool(d.get("offline", False)), node_class=d.get("nodeClass", "WINDOWS_SERVER"), org=d.get("org", 1),
                                        last_contact=_when(d.get("lastContact")))
            if "approvalStatus" in d:
                row["approvalStatus"] = d["approvalStatus"]
            if "uid" in d:
                row["uid"] = d["uid"]
        for a in body.get("alerts", []):
            self.ninja.add_alert(a["uid"], a["deviceId"], _when(a.get("created")), source_type=a.get("sourceType", "CONDITION_AGENT_DISK_FREE_SPACE"),
                                 source_name=a.get("sourceName", "Disk free space low"), subject=a.get("subject", "Free space below 10 percent"), severity=a.get("severity", "MAJOR"),
                                 device_name=a.get("deviceName", "SRV-01"), org=a.get("org", 1))
            if "nodeClass" in a:
                self.ninja.alerts[-1]["device"]["nodeClass"] = a["nodeClass"]
            if "offline" in a:
                self.ninja.alerts[-1]["device"]["offline"] = bool(a["offline"])
        for t in body.get("tickets", []):
            row = self.cw.add_ticket(t["id"], _when(t.get("opened")), summary=t.get("summary", "Printer is offline"), board=t.get("board", "Service Board"), priority=None,
                                     status=t.get("status", "New"), company=t.get("company", "Acme Co"), closed_at=(_when(t["closed"]) if isinstance(t["closed"], str) else _when(None)) if t.get("closed") else None)
            pid = t.get("priorityId")
            row["priority"] = None if pid is None else {"id": pid, "name": self.cw.priorities.get(pid, "Priority %s" % pid), "sort": pid}
        for p in body.get("patches", []):
            self.ninja.add_patch(p["deviceId"], p["id"], kind=p.get("kind", "os"), name=p.get("name", "Cumulative Update"), severity=p.get("severity", "CRITICAL"), status=p.get("status", "APPROVED"),
                                 ptype=p.get("type", "SECURITY_UPDATES"), kb=p.get("kb", "KB5000001"))
        for did, rows in body.get("software", {}).items():
            self.ninja.software[int(did)] = list(rows)
        for did, mode in body.get("applyModes", {}).items():
            self.ninja.apply_mode[int(did)] = mode
        self.cw.lossy_config_patches |= set(body.get("lossyConfigPatches", []))
        for c in body.get("configurations", []):
            self.cw.add_configuration(c["id"], c["name"], c.get("company", 5), device_identifier=c.get("deviceIdentifier"), type_id=c.get("typeId", 1), status_id=c.get("statusId", 1),
                                      active=c.get("active", True), **c.get("fields", {}))
        spec = body.get("graph")
        if spec is not None:
            tenant = self.graph.add_tenant(GRAPH_TOKEN, domains=spec.get("domains", ["acme.example"]), permissions=set(spec["permissions"]) if "permissions" in spec else None,
                                           mailbox_delay=int(spec.get("mailboxDelay", 0)))
            tenant.seed(spec)

    def state(self) -> dict:
        return {
            "tickets": self.cw.tickets,
            "notes": {str(k): v for k, v in self.cw.notes.items()},
            "writes": [{"method": m, "route": r, "body": b} for m, r, b in self.cw.writes],
            "alerts": [a["uid"] for a in self.ninja.alerts],
            "ninja_requests": [{"method": s.method, "path": s.path} for s in self.ninja.requests],
            "cw_requests": [{"method": s.method, "path": s.path, "pagination": s.headers.get("pagination-type")} for s in self.cw.requests],
            "token_requests": len(self.ninja.token_requests),
            "cw_headers_seen": [{"authorization": s.headers.get("authorization"), "clientid": s.headers.get("clientid")} for s in self.cw.requests[:1]],
            "configurations": self.cw.configurations,
            "patches": {"%d:%s" % k: v for k, v in self.ninja.patches.items()},
            "installs": {"%d:%s" % k: v for k, v in self.ninja.installs.items()},
            "jobs": [{"device": d, "job": j} for d, j in self.ninja.jobs],
            "maintenance_calls": [{"method": m, "device": d, "body": b} for m, d, b in self.ninja.maintenance_calls],
            "maintenance": {str(d["id"]): d.get("maintenance") for d in self.ninja.devices},
            "graph": next(iter(self.graph.tenants.values())).state() if self.graph.tenants else None,
            "graph_requests": [{"method": s.method, "path": s.path, "query": s.query} for s in self.graph.requests],
        }


def main() -> int:
    stop = threading.Event()
    ninja, cw, graph = FakeNinjaOne(), FakeConnectWise(), FakeGraphUsers()
    with ninja, cw, graph:
        control = Control(ninja, cw, graph, stop)
        with control:
            print(json.dumps({
                "control": control.url, "ninja": ninja.url, "connectwise": cw.api_url, "graph": graph.url, "graph_token": GRAPH_TOKEN,
                "ninja_client_id": ninja.client_id, "ninja_client_secret": ninja.client_secret,
                "cw_company": cw.company, "cw_public_key": cw.public_key, "cw_private_key": cw.private_key, "cw_client_id": cw.client_id,
                "priorities": {str(k): v for k, v in cw.priorities.items()},
            }), flush=True)
            try:
                signal.signal(signal.SIGTERM, lambda *_: stop.set())
            except ValueError:
                pass

            def watch_stdin() -> None:
                sys.stdin.read()
                stop.set()

            threading.Thread(target=watch_stdin, daemon=True).start()
            stop.wait()
    return 0


if __name__ == "__main__":
    sys.exit(main())
