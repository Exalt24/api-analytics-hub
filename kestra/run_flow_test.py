# LIFESPAN: permanent (the check that runs kestra/msp_ticket_triage.yml in a real Kestra server against the ConnectWise stand-in)
"""Runs the Kestra flow end to end and fails unless the tickets ended up where the flow's rules say.

What it does, in order: starts the ConnectWise and NinjaOne stand-ins (tests/msp_standin_server.py) in a python container, seeds five tickets, starts a Kestra server that
shares that container's network (so `localhost` in the flow reaches the stand-in, which only listens on loopback), checks the flow with Kestra's own validator, saves it, runs it,
waits for the execution, reads the stand-in's write log and checks it, then runs the flow a second time and checks it wrote nothing (every ticket now has a priority).
Both containers are removed at the end, whatever happened.

Needs Docker. Usage: python kestra/run_flow_test.py [--keep] [--image kestra/kestra:latest]
"""
from __future__ import annotations

import argparse
import base64
import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FLOW = ROOT / "kestra" / "msp_ticket_triage.yml"
API_PATH = "/v4_6_release/apis/3.0"
USER, SECRET = "flowtest@example.com", "Flow-test-1234"  # a throwaway login for a container that lives for one run
# Words only, so it reads as the placeholder it is: the stand-in's own fixed credentials from app/connectors/connectwise_fake.py.
CW_BASIC = base64.b64encode(b"acme+pubkey:privkey").decode()
CW_CLIENT = "client-guid-1234"

TICKETS = [
    {"id": 101, "summary": "Server is down, all users cannot work", "company": "Acme Co"},
    {"id": 102, "summary": "Printer jams on the second floor", "company": "Birch Dental"},
    {"id": 103, "summary": "Outage on the VPN since 9", "company": "Acme Co"},
    {"id": 104, "summary": "How do I share a calendar", "company": "Corner Bakery"},
    {"id": 105, "summary": "Already prioritised ticket", "company": "Delta Freight", "priorityId": 3},
]


def run(*cmd: str, check: bool = True) -> str:
    done = subprocess.run(cmd, capture_output=True, text=True)
    if check and done.returncode != 0:
        raise SystemExit("command failed: %s\n%s%s" % (" ".join(cmd), done.stdout, done.stderr))
    return done.stdout.strip()


def call(method: str, url: str, body: bytes | None = None, headers: dict | None = None, auth: bool = True) -> tuple[int, str]:
    request = urllib.request.Request(url, data=body, method=method, headers=headers or {})
    if auth:
        request.add_header("Authorization", "Basic " + base64.b64encode(("%s:%s" % (USER, SECRET)).encode()).decode())
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode("utf-8", "replace")
    except (urllib.error.URLError, ConnectionError, TimeoutError):
        return 0, ""


def in_standin(standin: str, control: str, method: str, path: str, body: dict | None = None) -> dict:
    code = ("import json,sys,urllib.request;b=sys.argv[3];r=urllib.request.Request(sys.argv[1]+sys.argv[2],data=b.encode() if b else None,method=sys.argv[4],"
            "headers={'Content-Type':'application/json'});print(urllib.request.urlopen(r,timeout=20).read().decode())")
    out = run("docker", "exec", standin, "python", "-c", code, control, path, json.dumps(body) if body is not None else "", method)
    return json.loads(out)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--keep", action="store_true", help="leave the containers running")
    parser.add_argument("--image", default="kestra/kestra:latest")
    args = parser.parse_args()

    tag = uuid.uuid4().hex[:8]
    standin, kestra = "mspflow-standin-" + tag, "mspflow-kestra-" + tag
    try:
        run("docker", "run", "-d", "-i", "--name", standin, "-p", "8080:8080", "-v", "%s:/repo:ro" % ROOT, "-w", "/repo", "python:3.12-slim", "python", "-u", "tests/msp_standin_server.py")
        info = {}
        for _ in range(60):
            lines = run("docker", "logs", standin, check=False).splitlines()
            if lines and lines[-1].startswith("{"):
                info = json.loads(lines[-1])
                break
            time.sleep(0.5)
        if not info:
            raise SystemExit("the stand-ins did not start:\n" + run("docker", "logs", standin, check=False))
        control = info["control"]
        cw_port = info["connectwise"].split(":")[-1].split("/")[0]
        print("stand-ins up, ConnectWise on loopback port", cw_port)
        in_standin(standin, control, "POST", "/control/seed", {"tickets": TICKETS})

        # The flow reaches the stand-in on whatever port it picked, so the container forwards 8080 inside its own namespace to that port.
        run("docker", "exec", "-d", standin, "python", "-c",
            "import socket,threading,sys\n"
            "def pipe(a,b):\n"
            "    try:\n"
            "        while (d:=a.recv(65536)):\n"
            "            b.sendall(d)\n"
            "    except OSError: pass\n"
            "    finally:\n"
            "        a.close(); b.close()\n"
            "s=socket.socket(); s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1); s.bind(('127.0.0.1',9080)); s.listen(20)\n"
            "while True:\n"
            "    c,_=s.accept(); u=socket.create_connection(('127.0.0.1',int(sys.argv[1])))\n"
            "    threading.Thread(target=pipe,args=(c,u),daemon=True).start(); threading.Thread(target=pipe,args=(u,c),daemon=True).start()\n", cw_port)
        base_url = "http://localhost:9080" + API_PATH

        config = "kestra:\n  server:\n    basicAuth:\n      username: %s\n      password: %s\n" % (USER, SECRET)
        run("docker", "run", "-d", "--name", kestra, "--network", "container:" + standin, "--user", "root",
            "-e", "KESTRA_CONFIGURATION=" + config,
            "-e", "SECRET_CW_BASIC=" + base64.b64encode(CW_BASIC.encode()).decode(),
            "-e", "SECRET_CW_CLIENT_ID=" + base64.b64encode(CW_CLIENT.encode()).decode(),
            args.image, "server", "local")
        prefix = None
        for _ in range(240):
            for candidate in ("/api/v1/main", "/api/v1"):
                code, _ = call("GET", "http://localhost:8080%s/flows/search?size=1" % candidate)
                if code == 200:
                    prefix = candidate
                    break
            if prefix:
                break
            time.sleep(1)
        if not prefix:
            raise SystemExit("Kestra did not answer:\n" + run("docker", "logs", "--tail", "40", kestra, check=False))
        print("Kestra up, API at", prefix)

        yaml_text = FLOW.read_text(encoding="utf-8")
        code, body = call("POST", "http://localhost:8080%s/flows/validate" % prefix, yaml_text.encode(), {"Content-Type": "application/x-yaml"})
        print("validate:", code, body[:300])
        if code != 200 or '"constraints"' in body and '"constraints":null' not in body.replace(" ", ""):
            raise SystemExit("Kestra's validator refused the flow")
        code, body = call("POST", "http://localhost:8080%s/flows" % prefix, yaml_text.encode(), {"Content-Type": "application/x-yaml"})
        if code != 200:
            raise SystemExit("could not save the flow: %s %s" % (code, body[:400]))

        def execute() -> str:
            boundary = "----flowtest"
            part = ("--%s\r\nContent-Disposition: form-data; name=\"base_url\"\r\n\r\n%s\r\n--%s--\r\n" % (boundary, base_url, boundary)).encode()
            status, text = call("POST", "http://localhost:8080%s/executions/msp.automation/msp_ticket_triage?wait=true" % prefix, part,
                                {"Content-Type": "multipart/form-data; boundary=" + boundary})
            if status != 200:
                raise SystemExit("could not start the flow: %s %s" % (status, text[:400]))
            data = json.loads(text)
            return data["id"], data["state"]["current"]

        for round_number in (1, 2):
            exec_id, state = execute()
            for _ in range(120):
                code, text = call("GET", "http://localhost:8080%s/executions/%s" % (prefix, exec_id))
                state = json.loads(text)["state"]["current"] if code == 200 else state
                if state in ("SUCCESS", "FAILED", "WARNING", "KILLED", "CANCELLED"):
                    break
                time.sleep(1)
            print("run %d: %s (%s)" % (round_number, state, exec_id))
            if state != "SUCCESS":
                code, text = call("GET", "http://localhost:8080%s/logs/%s?minLevel=WARN" % (prefix, exec_id))
                raise SystemExit("run %d ended %s\n%s" % (round_number, state, text[:1500]))
            world = in_standin(standin, control, "GET", "/control/state")
            writes = [w for w in world["writes"]]
            patched = sorted(int(w["route"].rsplit("/", 1)[1]) for w in writes if w["method"] == "PATCH")
            noted = sorted(int(w["route"].split("/")[3]) for w in writes if w["route"].endswith("/notes"))
            prio = {t["id"]: (t["priority"] or {}).get("id") for t in world["tickets"] if t["id"] in (101, 102, 103, 104, 105)}
            print("run %d writes: patched %s noted %s priorities %s" % (round_number, patched, noted, prio))
            expected = {101: 2, 102: 3, 103: 2, 104: 3, 105: 3}
            if prio != expected or patched != [101, 102, 103, 104] or noted != [101, 102, 103, 104]:
                raise SystemExit("the stand-in does not hold what the rules say: wanted %s, patched and noted [101, 102, 103, 104]" % expected)
        print("PASS: first run triaged four tickets and left the prioritised one alone; the second run wrote nothing more")
        return 0
    finally:
        if not args.keep:
            run("docker", "rm", "-f", kestra, standin, check=False)


if __name__ == "__main__":
    sys.exit(main())
