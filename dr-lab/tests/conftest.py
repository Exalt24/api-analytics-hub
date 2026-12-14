import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

DRLAB = Path(os.environ.get("DRLAB_DIR", Path(__file__).resolve().parents[1]))
PWSH = "pwsh"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Zvm:
    def __init__(self, inventory_count=None):
        self.port = free_port()
        cmd = [sys.executable, "-I", str(DRLAB / "zvm_standin.py"), "--port", str(self.port)]
        if inventory_count:
            cmd += ["--inventory-count", str(inventory_count)]
        self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        self.url = f"http://127.0.0.1:{self.port}"
        for _ in range(100):
            try:
                urllib.request.urlopen(self.url + "/lab/none", timeout=0.2)
            except urllib.error.HTTPError:
                break  # any HTTP answer means the server is up
            except Exception:
                time.sleep(0.1)
        else:
            raise RuntimeError("stand-in did not start")

    def stop(self):
        self.proc.kill()
        self.proc.wait()

    def raw(self, method, path, body=None, headers=None):
        req = urllib.request.Request(self.url + path, method=method, headers=headers or {})
        if body is not None:
            req.data = json.dumps(body).encode()
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, r.read(), dict(r.headers)
        except urllib.error.HTTPError as e:
            return e.code, e.read(), dict(e.headers)

    def session(self):
        import base64
        auth = base64.b64encode(b"admin:lab-pass").decode()
        _, _, h = self.raw("POST", "/v1/session/add", {"AuthenticationMethod": "1"}, {"Authorization": f"Basic {auth}"})
        return h["x-zerto-session"]

    def get(self, path):
        _, body, _ = self.raw("GET", path, headers={"x-zerto-session": self.session()})
        return json.loads(body)

    def lab(self, path, body):
        self.raw("POST", path, body)

    def vpg_id(self, name):
        return next(v["VpgIdentifier"] for v in self.get("/v1/vpgs") if v["VpgName"] == name)


@pytest.fixture
def zvm():
    z = Zvm()
    yield z
    z.stop()


@pytest.fixture
def zvm_big():
    z = Zvm(inventory_count=400)
    yield z
    z.stop()


def run_factory(zvm, mode, csv=None, out=None, extra=None, user="admin", password="lab-pass"):
    cmd = [PWSH, "-NoProfile", "-File", str(DRLAB / "Invoke-VpgFactory.ps1"), "-Mode", mode,
           "-Server", zvm.url, "-User", user, "-Password", password]
    if csv:
        cmd += ["-PlanCsv", str(csv)]
    if out:
        cmd += ["-OutDir", str(out)]
    cmd += extra or []
    p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", timeout=180)
    data = None
    if p.stdout.strip():
        data = json.loads(p.stdout)
    return p.returncode, data, p.stderr


def write_csv(path, rows):
    head = "vpg,vms,rpoSeconds,journalHours,testIntervalMinutes,failoverNetwork"
    path.write_text("\n".join([head] + rows) + "\n", encoding="utf-8")
    return path
