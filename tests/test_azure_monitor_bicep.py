"""The Azure Monitor Bicep file compiles with ZERO warnings, and the compiler really does flag a planted type error.

Bicep reports a wrongly typed property as a warning (BCP036) and still exits 0, so exit code alone proves nothing: the check is
"no warning and no error in the output". Skipped when the Bicep compiler is not installed (the Linux CI job does not carry it);
run it on a machine that has it: `bicep` on PATH, or the BICEP_PATH variable.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
BICEP_FILE = ROOT / "devops" / "azure-monitor" / "monitoring.bicep"
BICEP = os.environ.get("BICEP_PATH") or shutil.which("bicep") or (r"C:\Tools\bicep\bicep.exe" if os.path.exists(r"C:\Tools\bicep\bicep.exe") else None)

pytestmark = pytest.mark.skipif(not BICEP, reason="the Bicep compiler is not installed here")


def build(path: Path) -> tuple[int, str, str]:
    r = subprocess.run([BICEP, "build", str(path), "--stdout"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180)
    return r.returncode, r.stdout, r.stderr


def test_the_monitoring_file_compiles_with_no_warning_and_no_error():
    code, out, err = build(BICEP_FILE)
    assert code == 0, err
    assert "Warning" not in err and "Error" not in err, err


def test_it_produces_the_six_resource_types_it_is_meant_to():
    _, out, _ = build(BICEP_FILE)
    types = {r["type"] for r in json.loads(out)["resources"]}
    assert types == {
        "Microsoft.OperationalInsights/workspaces",
        "Microsoft.Insights/components",
        "Microsoft.Insights/actionGroups",
        "Microsoft.Insights/webtests",
        "Microsoft.Insights/metricAlerts",
        "Microsoft.Consumption/budgets",
    }


def test_a_planted_type_error_is_reported_so_the_zero_warning_check_bites(tmp_path):
    text = BICEP_FILE.read_text(encoding="utf-8")
    assert "retentionInDays: 30" in text
    broken = tmp_path / "broken.bicep"
    broken.write_text(text.replace("retentionInDays: 30", "retentionInDays: 'thirty'"), encoding="utf-8")
    code, _, err = build(broken)
    assert "BCP036" in err


def test_the_alert_watches_the_availability_metric_below_ninety_percent():
    _, out, _ = build(BICEP_FILE)
    alert = next(r for r in json.loads(out)["resources"] if r["type"] == "Microsoft.Insights/metricAlerts")
    crit = alert["properties"]["criteria"]["allOf"][0]
    assert crit["metricName"] == "availabilityResults/availabilityPercentage"
    assert crit["operator"] == "LessThan" and crit["threshold"] == 90
