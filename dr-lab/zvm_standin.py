"""A stand-in for a Zerto Virtual Manager REST API, for testing Invoke-VpgFactory.ps1.

It is not Zerto. The paths and header names follow what the public ZertoApiWrapper
PowerShell module calls (session/add with an x-zerto-session response header, the
vpgsettings create, PUT and commit flow, vpgs/{id}/FailoverTest); the limits it enforces
(RPO from 60 to 86400 seconds, journal history from 1 to 720 hours, one failover test at
a time per group, a virtual machine in one group only) are this file's own rules and are
not read from vendor documentation. Everything lives in memory.

Run: python zvm_standin.py --port 9669 [--inventory-count 400]
Lab-only controls sit under /lab/ and exist so a test can age a failover test or push a
group's measured RPO over its target.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import re
import secrets
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SITE_LOCAL = "site-local"
SITE_PEER = "site-peer"
USER = "admin"
PASSWORD = "lab-pass"
RPO_MIN, RPO_MAX = 60, 86400
JOURNAL_MIN, JOURNAL_MAX = 1, 720

DEFAULT_NAMES = [
    "web-01", "web-02", "web-03", "app-01", "app-02", "app-03",
    "db-01", "db-02", "file-01", "dc-01", "dc-02", "mail-01",
]


def now() -> datetime:
    return datetime.now(timezone.utc)


class State:
    def __init__(self, inventory_count: int | None = None):
        self.lock = threading.Lock()
        self.sessions: set[str] = set()
        if inventory_count:
            names = [f"vm-{i:04d}" for i in range(1, inventory_count + 1)]
        else:
            names = list(DEFAULT_NAMES)
        self.inventory = [{"VmIdentifier": f"id-{n}", "VmName": n} for n in names]
        self.settings: dict[str, dict] = {}
        self.vpgs: dict[str, dict] = {}
        self.rpo_override: dict[str, int] = {}

    def vm_by_id(self, vm_id: str):
        return next((v for v in self.inventory if v["VmIdentifier"] == vm_id), None)

    def vpg_of_vm(self, vm_id: str):
        for v in self.vpgs.values():
            if vm_id in v["VmIds"]:
                return v
        return None

    def actual_rpo(self, vpg: dict) -> int:
        if vpg["VpgIdentifier"] in self.rpo_override:
            return self.rpo_override[vpg["VpgIdentifier"]]
        digest = hashlib.md5(vpg["Name"].encode()).hexdigest()
        return 5 + int(digest[:4], 16) % 40

    def public_vpg(self, vpg: dict) -> dict:
        last = vpg["LastTest"]
        return {
            "VpgIdentifier": vpg["VpgIdentifier"],
            "VpgName": vpg["Name"],
            "VmsCount": len(vpg["VmIds"]),
            "ConfiguredRpoSeconds": vpg["RpoInSeconds"],
            "ActualRPO": self.actual_rpo(vpg),
            "JournalHistoryInHours": vpg["JournalHistoryInHours"],
            "TestIntervalInMinutes": vpg["TestIntervalInMinutes"],
            "FailoverNetwork": vpg["FailoverNetwork"],
            "Status": "FailoverTesting" if vpg["Testing"] else "MeetingSLA",
            "LastTest": None if last is None else {"Time": last["Time"].isoformat(), "Success": last["Success"]},
        }


class Handler(BaseHTTPRequestHandler):
    state: State
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):  # keep test output quiet
        pass

    # ---- plumbing -------------------------------------------------------------
    def _send(self, code: int, body=None, headers: dict | None = None):
        raw = b"" if body is None else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(raw)

    def _error(self, code: int, message: str, errors: list[str] | None = None):
        self._send(code, {"Message": message, "Errors": errors or []})

    def _json(self):
        length = int(self.headers.get("Content-Length") or 0)
        if not length:
            return {}
        try:
            return json.loads(self.rfile.read(length))
        except json.JSONDecodeError:
            return None

    def _authed(self) -> bool:
        token = self.headers.get("x-zerto-session")
        if token and token in self.state.sessions:
            return True
        self._error(401, "Missing or unknown x-zerto-session header")
        return False

    # ---- routes ---------------------------------------------------------------
    def do_POST(self):
        self._route("POST")

    def do_GET(self):
        self._route("GET")

    def do_PUT(self):
        self._route("PUT")

    def do_DELETE(self):
        self._route("DELETE")

    def _route(self, method: str):
        path = self.path.split("?")[0].rstrip("/")
        st = self.state
        if path == "/v1/session/add" and method == "POST":
            return self._session_add()
        if path.startswith("/lab/") and method == "POST":
            return self._lab(path)
        if not self._authed():
            return
        body = self._json() if method in ("POST", "PUT", "DELETE") else None
        if body is None and method in ("POST", "PUT", "DELETE"):
            return self._error(400, "Body is not valid JSON")
        with st.lock:
            return self._dispatch(method, path, body)

    def _session_add(self):
        header = self.headers.get("Authorization", "")
        ok = False
        if header.startswith("Basic "):
            try:
                user, _, password = base64.b64decode(header[6:]).decode().partition(":")
                ok = user == USER and password == PASSWORD
            except Exception:
                ok = False
        if not ok:
            return self._error(401, "Invalid credentials")
        token = secrets.token_hex(16)
        with self.state.lock:
            self.state.sessions.add(token)
        self._send(200, None, {"x-zerto-session": token})

    def _lab(self, path: str):
        body = self._json() or {}
        with self.state.lock:
            vpg = self.state.vpgs.get(body.get("vpg", ""))
            if vpg is None:
                return self._error(404, "unknown vpg")
            if path == "/lab/rpo":
                self.state.rpo_override[vpg["VpgIdentifier"]] = int(body["seconds"])
            elif path == "/lab/age":
                if vpg["LastTest"] is not None:
                    vpg["LastTest"]["Time"] -= timedelta(days=int(body["days"]))
            else:
                return self._error(404, "unknown lab control")
        self._send(200, {"ok": True})

    def _dispatch(self, method: str, path: str, body):
        st = self.state
        parts = path.split("/")  # ['', 'v1', ...]
        if len(parts) < 3 or parts[1] != "v1":
            return self._error(404, "not found")
        route = "/".join(parts[2:])

        if route == "localsite" and method == "GET":
            return self._send(200, {"SiteIdentifier": SITE_LOCAL, "SiteName": "lab-primary"})
        if route == "peersites" and method == "GET":
            return self._send(200, [{"SiteIdentifier": SITE_PEER, "SiteName": "lab-recovery"}])
        m = re.fullmatch(r"virtualizationsites/([^/]+)/vms", route)
        if m and method == "GET":
            if m.group(1) != SITE_LOCAL:
                return self._error(404, "unknown site")
            return self._send(200, st.inventory)
        if route == "vms" and method == "GET":
            out = []
            for v in st.vpgs.values():
                for vm_id in v["VmIds"]:
                    out.append({"VmIdentifier": vm_id, "VmName": st.vm_by_id(vm_id)["VmName"], "VpgName": v["Name"]})
            return self._send(200, out)

        if route == "vpgsettings" and method == "POST":
            sid = secrets.token_hex(8)
            st.settings[sid] = {}
            return self._send(200, sid)
        m = re.fullmatch(r"vpgsettings/([^/]+)", route)
        if m and method == "PUT":
            if m.group(1) not in st.settings:
                return self._error(404, "unknown vpgsettings identifier")
            st.settings[m.group(1)] = body
            return self._send(200, m.group(1))
        m = re.fullmatch(r"vpgsettings/([^/]+)/commit", route)
        if m and method == "POST":
            return self._commit(m.group(1))

        if route == "vpgs" and method == "GET":
            return self._send(200, [st.public_vpg(v) for v in st.vpgs.values()])
        m = re.fullmatch(r"vpgs/([^/]+)", route)
        if m:
            vpg = st.vpgs.get(m.group(1))
            if vpg is None:
                return self._error(404, "unknown vpg")
            if method == "GET":
                return self._send(200, st.public_vpg(vpg))
            if method == "DELETE":
                del st.vpgs[m.group(1)]
                return self._send(200, {"TaskIdentifier": secrets.token_hex(6)})
        m = re.fullmatch(r"vpgs/([^/]+)/FailoverTest", route)
        if m and method == "POST":
            vpg = st.vpgs.get(m.group(1))
            if vpg is None:
                return self._error(404, "unknown vpg")
            if vpg["Testing"]:
                return self._error(409, "A failover test is already running for this VPG")
            vpg["Testing"] = True
            return self._send(200, {"TaskIdentifier": secrets.token_hex(6)})
        m = re.fullmatch(r"vpgs/([^/]+)/FailoverTestStop", route)
        if m and method == "POST":
            vpg = st.vpgs.get(m.group(1))
            if vpg is None:
                return self._error(404, "unknown vpg")
            if not vpg["Testing"]:
                return self._error(409, "No failover test is running for this VPG")
            vpg["Testing"] = False
            vpg["LastTest"] = {"Time": now(), "Success": bool((body or {}).get("FailoverTestSuccess", False))}
            return self._send(200, {"TaskIdentifier": secrets.token_hex(6)})
        return self._error(404, "not found")

    def _commit(self, sid: str):
        st = self.state
        cfg = st.settings.get(sid)
        if cfg is None:
            return self._error(404, "unknown vpgsettings identifier")
        basic = cfg.get("Basic") or {}
        errors: list[str] = []
        name = basic.get("Name")
        if not name:
            errors.append("Basic.Name is required")
        elif any(v["Name"] == name for v in st.vpgs.values()):
            errors.append(f"A VPG named {name} already exists")
        rpo = basic.get("RpoInSeconds")
        if not isinstance(rpo, int) or not RPO_MIN <= rpo <= RPO_MAX:
            errors.append(f"Basic.RpoInSeconds must be an integer from {RPO_MIN} to {RPO_MAX}")
        jh = basic.get("JournalHistoryInHours")
        if not isinstance(jh, int) or not JOURNAL_MIN <= jh <= JOURNAL_MAX:
            errors.append(f"Basic.JournalHistoryInHours must be an integer from {JOURNAL_MIN} to {JOURNAL_MAX}")
        if basic.get("RecoverySiteIdentifier") != SITE_PEER:
            errors.append("Basic.RecoverySiteIdentifier is not a known peer site")
        vm_ids = [v.get("VmIdentifier") for v in cfg.get("Vms") or []]
        if not vm_ids:
            errors.append("Vms must list at least one virtual machine")
        for vm_id in vm_ids:
            vm = st.vm_by_id(vm_id)
            if vm is None:
                errors.append(f"Unknown VmIdentifier {vm_id}")
                continue
            other = st.vpg_of_vm(vm_id)
            if other is not None:
                errors.append(f"{vm['VmName']} is already protected by VPG {other['Name']}")
        if len(set(vm_ids)) != len(vm_ids):
            errors.append("Vms lists the same virtual machine twice")
        if errors:
            return self._error(400, "VPG settings are not valid", errors)
        if name.startswith("drift-"):
            rpo += 1  # lab-only: a group named drift-* is stored one second off, so a read back can disagree with the plan
        vpg_id = secrets.token_hex(8)
        failover_network = (((cfg.get("Networks") or {}).get("Failover") or {}).get("Hypervisor") or {}).get("DefaultNetworkIdentifier", "")
        st.vpgs[vpg_id] = {
            "VpgIdentifier": vpg_id,
            "Name": name,
            "RpoInSeconds": rpo,
            "JournalHistoryInHours": jh,
            "TestIntervalInMinutes": basic.get("TestIntervalInMinutes", 0),
            "FailoverNetwork": failover_network,
            "VmIds": vm_ids,
            "Testing": False,
            "LastTest": None,
        }
        del st.settings[sid]
        self._send(200, secrets.token_hex(6))


def make_server(port: int, inventory_count: int | None = None) -> ThreadingHTTPServer:
    handler = type("BoundHandler", (Handler,), {"state": State(inventory_count)})
    return ThreadingHTTPServer(("127.0.0.1", port), handler)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=9669)
    ap.add_argument("--inventory-count", type=int, default=None)
    args = ap.parse_args()
    server = make_server(args.port, args.inventory_count)
    print(f"stand-in ZVM on http://127.0.0.1:{server.server_address[1]}/v1/", flush=True)
    server.serve_forever()
