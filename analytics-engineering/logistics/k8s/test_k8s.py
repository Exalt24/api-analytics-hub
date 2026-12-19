"""Checks on the Kubernetes manifests: schema validation with kubeconform when it is installed, and plain rules that need no binary.

kubeconform: https://github.com/yannh/kubeconform  (set KUBECONFORM to its path, or have it on PATH). Nothing here talks to a cluster.
"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

FILE = Path(__file__).parent / "logistics.yaml"
DOCS = [d for d in yaml.safe_load_all(FILE.read_text(encoding="utf-8")) if d]
KUBECONFORM = os.environ.get("KUBECONFORM") or shutil.which("kubeconform")


@pytest.mark.skipif(not KUBECONFORM, reason="kubeconform not installed")
def test_manifests_validate_against_the_kubernetes_schemas():
    r = subprocess.run([KUBECONFORM, "-strict", "-summary", "-kubernetes-version", "1.31.0", str(FILE)], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "Invalid: 0" in r.stdout and "Errors: 0" in r.stdout


@pytest.mark.skipif(not KUBECONFORM, reason="kubeconform not installed")
def test_kubeconform_really_rejects_a_broken_manifest(tmp_path):
    broken = tmp_path / "b.yaml"
    broken.write_text(FILE.read_text(encoding="utf-8").replace("concurrencyPolicy: Forbid", "concurrencyPolicy: Sometimes").replace("replicas: 2", "replicas: two"), encoding="utf-8")
    r = subprocess.run([KUBECONFORM, "-strict", "-kubernetes-version", "1.31.0", str(broken)], capture_output=True, text=True)
    assert r.returncode != 0


def pod_specs():
    for d in DOCS:
        if d["kind"] == "Deployment":
            yield d["metadata"]["name"], d["spec"]["template"]["spec"]
        if d["kind"] == "CronJob":
            yield d["metadata"]["name"], d["spec"]["jobTemplate"]["spec"]["template"]["spec"]


def test_every_container_has_limits_requests_nonroot_and_no_privilege_escalation():
    for name, spec in pod_specs():
        assert spec["securityContext"]["runAsNonRoot"] is True, name
        for c in spec["containers"]:
            assert {"requests", "limits"} <= set(c["resources"]), name
            assert c["securityContext"]["allowPrivilegeEscalation"] is False and c["securityContext"]["readOnlyRootFilesystem"] is True, name
            assert ":latest" not in c["image"], name


def test_the_loader_cronjob_cannot_overlap_itself_and_is_bounded():
    cj = next(d for d in DOCS if d["kind"] == "CronJob")["spec"]
    assert cj["concurrencyPolicy"] == "Forbid" and cj["jobTemplate"]["spec"]["activeDeadlineSeconds"] <= 900 and cj["jobTemplate"]["spec"]["backoffLimit"] <= 3


def test_no_secret_value_is_in_the_file_and_the_receiver_has_probes():
    text = FILE.read_text(encoding="utf-8")
    assert "kind: Secret" not in text and "postgresql://" not in text
    dep = next(d for d in DOCS if d["kind"] == "Deployment")["spec"]["template"]["spec"]["containers"][0]
    assert dep["readinessProbe"]["httpGet"]["path"] == "/healthz" and dep["livenessProbe"]["httpGet"]["path"] == "/healthz"
