"""The ConnectWise stand-in's company configuration routes (list, get, POST, PATCH), added for the PowerShell module's inventory drift function.

The routes and the `Company.Configuration` field limits are those of docs/vendor-contract/connectwise/connectwise-manage-openapi-configurations-extract.txt; the error answers and the patch paths are
the stand-in's own (listed in app/connectors/connectwise_fake.py). Each refusal has a positive control.
"""
from __future__ import annotations

import httpx
import pytest

from app.connectors.connectwise_fake import FakeConnectWise


@pytest.fixture()
def cw():
    with FakeConnectWise() as server:
        server.add_configuration(1, "SRV-01", 5, device_identifier="uid-1", osType="Windows Server")
        server.add_configuration(2, "WS-02", 6, device_identifier="uid-2")
        yield server


def call(cw, method, route, body=None, *, headers=None, params=None):
    h = {"Authorization": "Basic " + cw.basic, "clientId": cw.client_id, "Content-Type": "application/json"}
    h.update(headers or {})
    return httpx.request(method, cw.api_url + route, json=body, params=params, headers=h, timeout=10)


GOOD = {"name": "SRV-09", "type": {"id": 1}, "company": {"id": 5, "name": "Acme Co"}, "deviceIdentifier": "uid-9", "osType": "Windows Server"}


def test_configurations_are_listed_with_forward_only_paging_and_read_by_id(cw):
    first = call(cw, "GET", "/company/configurations", params={"pageSize": 1, "pageId": 0}, headers={"pagination-type": "forward-only"})
    assert [c["id"] for c in first.json()] == [1] and 'rel="next"' in first.headers["Link"]
    assert call(cw, "GET", "/company/configurations/2").json()["name"] == "WS-02"
    assert call(cw, "GET", "/company/configurations/9").status_code == 404


def test_a_configuration_is_created_and_returns_201_with_its_id(cw):
    r = call(cw, "POST", "/company/configurations", GOOD)
    assert r.status_code == 201
    row = r.json()
    assert row["name"] == "SRV-09" and row["type"]["name"] == "Server" and row["company"]["id"] == 5 and row["deviceIdentifier"] == "uid-9" and row["activeFlag"] is True
    assert row["id"] > 2000 and cw.configurations[-1]["id"] == row["id"]


@pytest.mark.parametrize("bad", [
    {**GOOD, "name": ""}, {**GOOD, "name": "x" * 101}, {**GOOD, "type": None}, {**GOOD, "type": {"id": 9}}, {**GOOD, "company": {"name": "no id"}},
    {**GOOD, "deviceIdentifier": "x" * 101}, {**GOOD, "macAddress": "x" * 26}, {**GOOD, "activeFlag": "yes"}, {**GOOD, "status": {"id": 7}}, ["not", "an", "object"],
])
def test_a_configuration_the_stand_in_cannot_use_is_a_400_and_nothing_is_stored(cw, bad):
    assert call(cw, "POST", "/company/configurations", GOOD).status_code == 201   # positive control
    before = len(cw.configurations)
    r = call(cw, "POST", "/company/configurations", bad)
    assert r.status_code == 400 and r.json()["code"] == "InvalidObject"
    assert len(cw.configurations) == before


def test_patch_replaces_fields_all_or_nothing_and_checks_each_value(cw):
    ops = [{"op": "replace", "path": "/name", "value": "SRV-01-NEW"}, {"op": "replace", "path": "/osType", "value": "Windows Server 2022"}, {"op": "replace", "path": "/activeFlag", "value": False},
           {"op": "replace", "path": "/status", "value": {"id": 2}}]
    r = call(cw, "PATCH", "/company/configurations/1", ops)
    assert r.status_code == 200 and r.json()["name"] == "SRV-01-NEW" and r.json()["activeFlag"] is False and r.json()["status"]["name"] == "Inactive"
    before = dict(cw.configurations[1])
    bad = [{"op": "replace", "path": "/name", "value": "fine"}, {"op": "replace", "path": "/osType", "value": "x" * 251}]
    assert call(cw, "PATCH", "/company/configurations/2", bad).status_code == 400
    assert cw.configurations[1] == before                                              # the first operation was not applied either
    assert call(cw, "PATCH", "/company/configurations/2", [{"op": "replace", "path": "/name", "value": "fine"}]).status_code == 200
    assert call(cw, "PATCH", "/company/configurations/2", [{"op": "remove", "path": "/name"}]).status_code == 400
    assert call(cw, "PATCH", "/company/configurations/2", [{"op": "replace", "path": "/company", "value": {"id": 9}}]).status_code == 400
    assert call(cw, "PATCH", "/company/configurations/77", ops).status_code == 404
    assert [w[0] for w in cw.writes] == ["PATCH", "PATCH"]


def test_a_write_needs_json_and_the_keys(cw):
    assert call(cw, "POST", "/company/configurations", GOOD).status_code == 201
    r = httpx.post(cw.api_url + "/company/configurations", content="x", headers={"Authorization": "Basic " + cw.basic, "clientId": cw.client_id, "Content-Type": "text/plain"})
    assert r.status_code == 415
    r = httpx.post(cw.api_url + "/company/configurations", json=GOOD, headers={"Authorization": "Basic nope", "clientId": cw.client_id})
    assert r.status_code == 401


def test_a_create_that_forgets_the_identifier_answers_201_and_stores_none(cw):
    assert call(cw, "POST", "/company/configurations", GOOD).json()["deviceIdentifier"] == "uid-9"      # positive control
    cw.forget_identifier = True
    row = call(cw, "POST", "/company/configurations", {**GOOD, "name": "SRV-10"})
    assert row.status_code == 201 and "deviceIdentifier" not in row.json() and "deviceIdentifier" not in cw.configurations[-1]


def test_a_create_that_forgets_the_identifier_answers_201_and_stores_none(cw):
    assert call(cw, "POST", "/company/configurations", GOOD).json()["deviceIdentifier"] == "uid-9"      # positive control
    cw.forget_identifier = True
    row = call(cw, "POST", "/company/configurations", {**GOOD, "name": "SRV-10"})
    assert row.status_code == 201 and "deviceIdentifier" not in row.json() and "deviceIdentifier" not in cw.configurations[-1]


def test_a_lossy_patch_answers_200_and_changes_nothing(cw):
    op = [{"op": "replace", "path": "/name", "value": "changed"}]
    assert call(cw, "PATCH", "/company/configurations/1", op).json()["name"] == "changed"        # positive control: an ordinary patch applies
    cw.lossy_config_patches.add(2)
    r = call(cw, "PATCH", "/company/configurations/2", op)
    assert r.status_code == 200 and r.json()["name"] == "WS-02"
    assert call(cw, "GET", "/company/configurations/2").json()["name"] == "WS-02"
