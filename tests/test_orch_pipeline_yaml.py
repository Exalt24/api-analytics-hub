"""devops/azure-pipelines.yml checked against Microsoft's published Azure Pipelines JSON schema (devops/schema/azure-pipelines.schema.json, the file autoflow-pro keeps from the same source), and against
the scripts it calls: every script the pipeline runs exists, every stage the failure stage waits on exists, and the failure stage only runs when something failed.

This is a static check. The pipeline was NOT run on Azure DevOps (docs/orchestration.md says why); what it calls was run against the stand-in servers.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import jsonschema
import yaml

ROOT = Path(__file__).resolve().parents[1]
DOC = yaml.safe_load((ROOT / "devops" / "azure-pipelines.yml").read_text(encoding="utf-8"))
RAW = (ROOT / "devops" / "azure-pipelines.yml").read_text(encoding="utf-8")


def as_text(node):
    if isinstance(node, bool) or isinstance(node, (int, float)):
        return str(node)
    if isinstance(node, dict):
        return {k: as_text(v) for k, v in node.items()}
    if isinstance(node, list):
        return [as_text(v) for v in node]
    return node


def test_the_pipeline_passes_the_published_azure_pipelines_schema():
    schema = json.loads((ROOT / "devops" / "schema" / "azure-pipelines.schema.json").read_text(encoding="utf-8"))
    cls = jsonschema.validators.validator_for(schema)
    # The published schema types numbers and booleans as strings (`timeoutInMinutes: 20` and a parameter's `default: false` are both rejected as "not of type string", although Azure Pipelines
    # accepts and documents them), so the check compares a copy in which every number and boolean is written as text. Nothing else is changed.
    doc = as_text(DOC)
    errors = list(cls(schema).iter_errors(doc))
    assert errors == [], [e.message[:160] for e in errors[:3]]


def test_the_schema_check_can_fail():
    schema = json.loads((ROOT / "devops" / "schema" / "azure-pipelines.schema.json").read_text(encoding="utf-8"))
    check = jsonschema.validators.validator_for(schema)(schema)
    good = as_text({**DOC, "stages": [{"stage": "X", "jobs": [{"job": "J", "steps": [{"script": "echo"}]}]}]})
    broken = as_text({**DOC, "stages": [{"stage": "X", "jobs": [{"job": "J", "steps": [{"scrpt": "echo"}]}]}]})
    assert list(check.iter_errors(good)) == [] and list(check.iter_errors(broken))


def test_every_script_the_pipeline_runs_exists():
    called = set(re.findall(r"scripts/[a-z_]+\.py", RAW)) | set(re.findall(r"devops/[a-z_.-]+\.(?:json|txt)", RAW))
    assert called >= {"scripts/measure_orchestration.py", "scripts/regression_gate.py", "scripts/audit_approval_gate.py", "scripts/ado_report_failure.py", "devops/baseline.json", "devops/requirements.txt"}
    assert [c for c in called if not (ROOT / c).exists()] == []


def test_the_stages_run_in_the_order_the_story_needs_and_the_failure_stage_waits_on_all_of_them():
    stages = {s["stage"]: s for s in DOC["stages"]}
    assert list(stages) == ["Test", "RegressionGate", "GateAudit", "Deploy", "ReportFailure"]
    assert stages["RegressionGate"]["dependsOn"] == "Test" and stages["GateAudit"]["dependsOn"] == "RegressionGate" and stages["Deploy"]["dependsOn"] == "GateAudit"
    assert stages["ReportFailure"]["condition"] == "failed()" and set(stages["ReportFailure"]["dependsOn"]) == {"Test", "RegressionGate", "GateAudit", "Deploy"}


def test_the_deploy_stage_is_a_deployment_job_on_the_gated_environment_so_it_waits_for_the_approval():
    deploy = next(s for s in DOC["stages"] if s["stage"] == "Deploy")["jobs"][0]
    assert "deployment" in deploy and deploy["environment"] == "production-gate"


def test_no_secret_is_written_into_the_pipeline_and_the_token_is_the_runs_own():
    assert "ADO_PAT: $(System.AccessToken)" in RAW and not re.search(r"(?i)(password|secret)\s*:\s*\S{12,}", RAW)
