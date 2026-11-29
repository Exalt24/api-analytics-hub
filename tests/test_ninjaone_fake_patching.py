"""The NinjaOne stand-in's patch, software and maintenance routes, added for the PowerShell module's patch orchestration and inventory drift functions.

The routes and fields are those of docs/vendor-contract/ninjaone/ninjaone-openapi-patching-and-inventory-extract.txt. What the stand-in invents (the `management` scope rule, the status words of the
pending list, what an apply job installs) is listed in app/connectors/ninjaone_fake.py. Each refusal has a positive control.
"""
from __future__ import annotations

from datetime import datetime, timezone

import httpx
import pytest

from app.connectors.ninjaone_fake import FakeNinjaOne


def token(srv, scope="monitoring management"):
    r = httpx.post(srv.url + "/ws/oauth/token", data={"grant_type": "client_credentials", "client_id": srv.client_id, "client_secret": srv.client_secret, "scope": scope})
    return r.json()["access_token"]


@pytest.fixture()
def ninja():
    with FakeNinjaOne(scopes=("monitoring", "management")) as srv:
        srv.add_device(1, "SRV-01")
        srv.add_device(2, "SRV-02", offline=True)
        srv.add_patch(1, "p-1", status="APPROVED", severity="CRITICAL", ptype="SECURITY_UPDATES")
        srv.add_patch(1, "p-2", status="PENDING", severity="MODERATE", ptype="FEATURE_PACKS")
        srv.add_patch(1, "p-3", status="REJECTED", severity="LOW", ptype="DRIVERS")
        srv.add_patch(1, "s-1", kind="software", name="Browser 120", severity="CRITICAL", status="APPROVED", ptype="PATCH")
        srv.software[1] = [{"name": "Contoso Backup Agent", "publisher": "Contoso", "version": "3.1", "isSystemComponent": False}]
        yield srv


def call(srv, method, path, body=None, *, tok=None, params=None):
    tok = tok or token(srv)
    return httpx.request(method, srv.url + path, json=body, params=params, headers={"Authorization": "Bearer " + tok}, timeout=10)


def test_the_pending_list_filters_by_status_type_and_severity(ninja):
    everything = call(ninja, "GET", "/v2/device/1/os-patches").json()
    assert [p["id"] for p in everything] == ["p-1", "p-2", "p-3"]
    assert {p["id"] for p in call(ninja, "GET", "/v2/device/1/os-patches", params={"status": "PENDING"}).json()} == {"p-2"}
    assert {p["id"] for p in call(ninja, "GET", "/v2/device/1/os-patches", params={"type": "DRIVERS"}).json()} == {"p-3"}
    assert {p["id"] for p in call(ninja, "GET", "/v2/device/1/os-patches", params={"severity": "CRITICAL"}).json()} == {"p-1"}
    assert [p["id"] for p in call(ninja, "GET", "/v2/device/1/software-patches").json()] == ["s-1"]
    assert call(ninja, "GET", "/v2/device/99/os-patches").status_code == 404


def test_an_apply_job_installs_the_approved_patches_only_and_moves_them_to_the_history(ninja):
    assert call(ninja, "POST", "/v2/device/1/patch/os/apply").status_code == 204
    assert {p["id"] for p in call(ninja, "GET", "/v2/device/1/os-patches").json()} == {"p-2", "p-3"}
    hist = call(ninja, "GET", "/v2/device/1/os-patch-installs").json()
    assert [(p["id"], p["status"]) for p in hist] == [("p-1", "INSTALLED")] and hist[0]["installedAt"]
    assert call(ninja, "GET", "/v2/device/1/os-patch-installs", params={"status": "FAILED"}).json() == []
    assert [p["id"] for p in call(ninja, "GET", "/v2/device/1/software-patches").json()] == ["s-1"]   # the software list is untouched by an OS apply
    assert ninja.jobs == [(1, "os-apply")]


def test_apply_modes_fail_noop_delay_and_install_all(ninja):
    ninja.apply_mode[1] = "fail"
    call(ninja, "POST", "/v2/device/1/patch/os/apply")
    left = {p["id"]: p["status"] for p in call(ninja, "GET", "/v2/device/1/os-patches").json()}
    assert left["p-1"] == "FAILED" and left["p-2"] == "PENDING"
    assert call(ninja, "GET", "/v2/device/1/os-patch-installs", params={"status": "FAILED"}).json()[0]["id"] == "p-1"
    ninja.patches[(1, "os")][0]["status"] = "APPROVED"
    ninja.apply_mode[1] = "noop"
    call(ninja, "POST", "/v2/device/1/patch/os/apply")
    assert "p-1" in {p["id"] for p in call(ninja, "GET", "/v2/device/1/os-patches").json()}
    ninja.apply_mode[1] = "delay:2"
    call(ninja, "POST", "/v2/device/1/patch/os/apply")
    reads = [("p-1" in {p["id"] for p in call(ninja, "GET", "/v2/device/1/os-patches").json()}) for _ in range(4)]
    assert reads == [True, True, False, False]   # two more reads still show it, the third finds it installed
    ninja.patches[(1, "os")].insert(0, {"id": "p-9", "name": "n", "severity": "LOW", "status": "APPROVED", "type": "DRIVERS", "kbNumber": None, "installedAt": None})
    ninja.apply_mode[1] = "vanish"
    call(ninja, "POST", "/v2/device/1/patch/os/apply")
    assert "p-9" not in {p["id"] for p in call(ninja, "GET", "/v2/device/1/os-patches").json()}                  # it left the list ...
    assert "p-9" not in {p["id"] for p in call(ninja, "GET", "/v2/device/1/os-patch-installs").json()}           # ... and the history never recorded it
    ninja.apply_mode[1] = "install-all"
    call(ninja, "POST", "/v2/device/1/patch/os/apply")
    assert {p["id"] for p in call(ninja, "GET", "/v2/device/1/os-patches").json()} == {"p-3"}   # the PENDING p-2 went too: install-all installs what the module did not expect


def test_an_offline_device_gets_the_400_the_file_lists_and_a_monitoring_token_gets_403(ninja):
    assert call(ninja, "POST", "/v2/device/1/patch/os/scan").status_code == 204   # positive control
    r = call(ninja, "POST", "/v2/device/2/patch/os/apply")
    assert r.status_code == 400 and "not applicable" in r.json()["error"]
    read_only = token(ninja, "monitoring")
    assert call(ninja, "GET", "/v2/device/1/os-patches", tok=read_only).status_code == 200
    assert call(ninja, "POST", "/v2/device/1/patch/os/apply", tok=read_only).status_code == 403
    assert call(ninja, "PUT", "/v2/device/1/maintenance", {"end": 1}, tok=read_only).status_code == 403
    assert call(ninja, "POST", "/v2/device/1/patch/os/apply", tok="wrong").status_code == 401


def test_maintenance_is_put_with_an_end_and_cancelled_with_delete(ninja):
    end = datetime(2026, 12, 1, 5, 0, tzinfo=timezone.utc).isoformat()
    assert call(ninja, "PUT", "/v2/device/1/maintenance", {"disabledFeatures": ["ALERTS"], "end": end, "reasonMessage": "patch window"}).status_code == 204
    assert call(ninja, "GET", "/v2/device/1").json()["maintenance"]["end"] == end
    assert any(d["maintenance"]["reasonMessage"] == "patch window" for d in ninja.devices if d["id"] == 1)
    assert call(ninja, "PUT", "/v2/device/1/maintenance", {"disabledFeatures": ["ALERTS"]}).status_code == 400    # end is required
    assert call(ninja, "DELETE", "/v2/device/1/maintenance").status_code == 204
    assert "maintenance" not in call(ninja, "GET", "/v2/device/1").json()
    assert [c[0] for c in ninja.maintenance_calls] == ["PUT", "DELETE"]


def test_software_inventory_and_device_details(ninja):
    assert [s["name"] for s in call(ninja, "GET", "/v2/device/1/software").json()] == ["Contoso Backup Agent"]
    assert call(ninja, "GET", "/v2/device/1").json()["displayName"] == "SRV-01"
    assert call(ninja, "GET", "/v2/device/5").status_code == 404
