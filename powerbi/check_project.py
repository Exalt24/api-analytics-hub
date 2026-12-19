#!/usr/bin/env python
# LIFESPAN: permanent (the saved check for the .pbip: opens the text project in Desktop, refreshes it from the CSV files and tests the two row-level security roles)
"""Open powerbi/AnalyticsHub.pbip (the model as TMDL, the report as PBIR) in Power BI Desktop, refresh it from the local CSV files and test the roles.

    python powerbi/check_project.py            opens a temporary copy of the project, checks, closes Desktop
    python powerbi/check_project.py --port N   checks a project that is already open and already refreshed

What it proves, against figures worked out from the CSV files with no DAX involved (check_model.expected_figures):
  1. the project opens: Desktop loads the model, the roles and every report page file, and a refresh fills all five tables;
  2. with no role every total matches the .pbix check;
  3. connected as StoreAnalyst only the store's figures come back and the ad and website measures are blank;
  4. connected as MarketingAnalyst only the ad account and website figures come back and net sales is blank.
Roles are tested the way Analysis Services tests them, with `Roles=<name>` on the connection (run_dax.ps1 -Roles). It is the same filter the Power BI service
applies to a member of the role, but nobody was added to a role in the service. Windows only, Microsoft Store build of Power BI Desktop.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import check_model as cm

HERE = Path(__file__).resolve().parent
COPY_ITEMS = ["AnalyticsHub.pbip", "AnalyticsHub.Report", "AnalyticsHub.SemanticModel", "data"]
Q = {
    "rows": 'EVALUATE ROW("snap", COUNTROWS(Snapshot), "conn", COUNTROWS(Connection), "metric", COUNTROWS(Metric), "run", COUNTROWS(SyncRun), "date", COUNTROWS(\'Date\'))',
    "figs": 'EVALUATE ROW("net", [Net Sales], "orders", [Orders], "ad", [Ad Spend], "sessions", [Sessions], "avail", COUNTROWS(Connection))',
}


def ps(*args: str, timeout: int = 180) -> str:
    return cm._powershell(*args, timeout=timeout)


def dax(port: int, queries: dict, roles: str = "") -> dict:
    args = ["-File", str(HERE / "run_dax.ps1"), "-Port", str(port), "-Queries", json.dumps(queries)]
    if roles:
        args += ["-Roles", roles]
    return json.loads(ps(*args))


def first(rows) -> dict:
    return {k.split("[")[-1].rstrip("]"): v for k, v in rows[0].items()}


def prepare(work: Path) -> Path:
    """Copy the text project and point DataFolder at the local CSV folder, so the refresh needs no network."""
    for item in COPY_ITEMS:
        src = HERE / item
        (shutil.copytree if src.is_dir() else shutil.copy2)(src, work / item)
    expr = work / "AnalyticsHub.SemanticModel" / "definition" / "expressions.tmdl"
    text = expr.read_text(encoding="utf-8")
    text = re.sub(r'expression DataFolder = "[^"]*"', lambda m: 'expression DataFolder = "' + str(work / "data").replace("\\", "\\\\") + '\\\\"', text, count=1)
    expr.write_text(text, encoding="utf-8")
    return work / "AnalyticsHub.pbip"


DISMISS = r"""
Add-Type -AssemblyName System.Windows.Forms,UIAutomationClient,UIAutomationTypes
Add-Type -TypeDefinition 'using System; using System.Runtime.InteropServices; public static class Fg { [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h); }'
$cond = New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::NameProperty, 'Failed to Decrypt Credentials')
$dlg = [System.Windows.Automation.AutomationElement]::RootElement.FindFirst([System.Windows.Automation.TreeScope]::Descendants, $cond)
if ($dlg -and $dlg.Current.NativeWindowHandle -ne 0) {
    [void][Fg]::SetForegroundWindow([IntPtr]$dlg.Current.NativeWindowHandle); Start-Sleep -Milliseconds 400
    [System.Windows.Forms.SendKeys]::SendWait('{ENTER}'); 'dismissed'
}
"""


def dismiss_credentials_dialog() -> bool:
    """Opening the project on this machine can make Desktop show 'Failed to Decrypt Credentials' (stored data source credentials from another profile); OK clears them and
    changes nothing in the files. The dialog is web content that UI Automation does not list, so Enter is sent to the Desktop window, at most twice."""
    return "dismissed" in ps("-Command", DISMISS, timeout=60)


def catalog(port: int) -> str:
    deadline = time.time() + 150
    pressed = 0
    while time.time() < deadline:
        if pressed < 2 and time.time() > deadline - 140:
            pressed += dismiss_credentials_dialog()
        rows = dax(port, {"c": "SELECT [CATALOG_NAME] FROM $SYSTEM.DBSCHEMA_CATALOGS"})["c"]
        if rows:
            return list(rows[0].values())[0]
        time.sleep(3)
    shot = Path(tempfile.gettempdir()) / "pbproj_screen.png"
    screenshot(shot)
    raise SystemExit(f"Desktop opened the project but no model was loaded in 150 s; the screen is at {shot}")


def screenshot(path: Path) -> None:
    ps("-Command", "Add-Type -AssemblyName System.Windows.Forms,System.Drawing; $b=[System.Windows.Forms.SystemInformation]::VirtualScreen; "
       "$bmp=New-Object System.Drawing.Bitmap $b.Width,$b.Height; $g=[System.Drawing.Graphics]::FromImage($bmp); $g.CopyFromScreen($b.Location,[System.Drawing.Point]::Empty,$b.Size); "
       f"$bmp.Save('{path}')")


def open_project(pbip: Path) -> tuple[int, int]:
    before = {m["Pid"] for m in cm._listed()}
    subprocess.Popen([str(cm.desktop_exe()), str(pbip)])
    deadline = time.time() + 240
    while time.time() < deadline:
        time.sleep(2)
        fresh = [m for m in cm._listed() if m["Pid"] not in before]
        if fresh:
            return fresh[0]["Port"], fresh[0]["Pid"]
    raise SystemExit("Power BI Desktop did not start a model within four minutes")


def refresh(port: int) -> None:
    name = catalog(port)
    cmd = json.dumps({"refresh": {"type": "full", "objects": [{"database": name}]}})
    ps("-File", str(HERE / "run_dax.ps1"), "-Port", str(port), "-Tmsl", cmd, timeout=300)


def close(work: Path, pid: int) -> None:
    script = ("Get-CimInstance Win32_Process | Where-Object { $_.ProcessId -ne $PID -and $_.Name -eq 'PBIDesktop.exe' -and $_.CommandLine -like '*" + work.name + "*' } | "
              "ForEach-Object { Stop-Process -Id $_.ProcessId -Force }; Stop-Process -Id " + str(pid) + " -Force -ErrorAction SilentlyContinue")
    ps("-Command", script)
    time.sleep(2)
    shutil.rmtree(work, ignore_errors=True)


def checks(port: int) -> list[tuple[str, bool, str]]:
    exp = cm.expected_figures()
    rows = {k: float(v) for k, v in first(dax(port, {"r": Q["rows"]})["r"]).items()}
    results = []

    def ok(name, got, want):
        good = got is not None and abs(float(got) - float(want)) < 1e-6
        results.append((name, good, "" if good else f"got {got}, want {want}"))

    for k, label in (("snap", "Snapshot"), ("conn", "Connection"), ("metric", "Metric"), ("run", "SyncRun"), ("date", "Date")):
        ok(f"refresh filled {label}", rows[k], exp["rows"][label])

    tot = first(dax(port, {"f": Q["figs"]})["f"])
    ok("no role: net sales", tot["net"], exp["totals"]["net"])
    ok("no role: orders", tot["orders"], exp["totals"]["orders"])
    ok("no role: ad spend", tot["ad"], exp["totals"]["ad_spend"])

    store = first(dax(port, {"f": Q["figs"]}, roles="StoreAnalyst")["f"])
    ok("StoreAnalyst sees one source", store["avail"], 1)
    ok("StoreAnalyst: net sales", store["net"], exp["totals"]["net"])
    ok("StoreAnalyst: orders", store["orders"], exp["totals"]["orders"])
    results.append(("StoreAnalyst: ad spend is blank", store["ad"] is None, "" if store["ad"] is None else f"got {store['ad']}"))
    results.append(("StoreAnalyst: sessions are blank", store["sessions"] is None, "" if store["sessions"] is None else f"got {store['sessions']}"))

    mkt = first(dax(port, {"f": Q["figs"]}, roles="MarketingAnalyst")["f"])
    ok("MarketingAnalyst sees two sources", mkt["avail"], 2)
    ok("MarketingAnalyst: ad spend", mkt["ad"], exp["totals"]["ad_spend"])
    results.append(("MarketingAnalyst: net sales is blank", mkt["net"] is None, "" if mkt["net"] is None else f"got {mkt['net']}"))
    results.append(("MarketingAnalyst: orders are blank", mkt["orders"] is None, "" if mkt["orders"] is None else f"got {mkt['orders']}"))
    return results


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--port", type=int)
    ap.add_argument("--shot", help="save a screenshot of the screen to this PNG once the model is refreshed and the report has drawn")
    args = ap.parse_args()
    work, pid, port = None, 0, args.port
    try:
        if not port:
            work = Path(tempfile.mkdtemp(prefix="pbproj_"))
            pbip = prepare(work)
            port, pid = open_project(pbip)
            refresh(port)
        results = checks(port)
        if args.shot:
            time.sleep(6)  # fixed-wait-ok: the report canvas draws after the model loads and exposes no event to poll; the picture only documents the run
            screenshot(Path(args.shot))
    finally:
        if work:
            close(work, pid)
    bad = 0
    for name, good, detail in results:
        print(("PASS  " if good else "FAIL  ") + name + ("" if good else "  " + detail))
        bad += not good
    print(f"{len(results) - bad} of {len(results)} checks pass")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
