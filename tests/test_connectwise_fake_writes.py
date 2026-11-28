"""The ConnectWise stand-in's write routes (POST and PATCH on tickets, POST on notes), added for the PowerShell module.

Each refusal has a positive control: the same call with the defect removed succeeds. The routes are the three the saved OpenAPI write extract names; what the stand-in invents is listed in
app/connectors/connectwise_fake.py.
"""
from __future__ import annotations

import httpx
import pytest

from app.connectors.connectwise_fake import FakeConnectWise


@pytest.fixture()
def cw():
    with FakeConnectWise() as server:
        yield server


def call(cw: FakeConnectWise, method: str, route: str, body=None, *, headers=None):
    h = {"Authorization": "Basic " + cw.basic, "clientId": cw.client_id, "Content-Type": "application/json"}
    h.update(headers or {})
    return httpx.request(method, cw.api_url + route, json=body, headers=h, timeout=10)


GOOD = {"summary": "Disk space low on SRV-042", "company": {"id": 5, "name": "Acme Co"}, "priority": {"id": 2}, "initialDescription": "alert 1"}


def test_a_ticket_is_created_with_priority_and_first_note(cw):
    r = call(cw, "POST", "/service/tickets", GOOD)
    assert r.status_code == 201
    row = r.json()
    assert row["summary"] == "Disk space low on SRV-042" and row["priority"]["name"] == "Priority 2 - High" and row["company"]["id"] == 5
    assert [n["text"] for n in cw.notes[row["id"]]] == ["alert 1"]
    listed = call(cw, "GET", "/service/tickets").json()
    assert [t["id"] for t in listed] == [row["id"]]


@pytest.mark.parametrize("bad", [
    {**GOOD, "summary": ""}, {**GOOD, "summary": "x" * 101}, {**GOOD, "company": None}, {**GOOD, "company": {"name": "no id"}},
    {**GOOD, "priority": {"id": 9}}, ["not", "an", "object"],
])
def test_a_ticket_the_stand_in_cannot_use_is_a_400_and_nothing_is_stored(cw, bad):
    assert call(cw, "POST", "/service/tickets", GOOD).status_code == 201  # positive control: the same call without the defect
    before = len(cw.tickets)
    r = call(cw, "POST", "/service/tickets", bad)
    assert r.status_code == 400 and r.json()["code"] == "InvalidObject"
    assert len(cw.tickets) == before


def test_a_patch_changes_the_priority_and_stamps_the_ticket(cw):
    tid = call(cw, "POST", "/service/tickets", GOOD).json()["id"]
    r = call(cw, "PATCH", "/service/tickets/%d" % tid, [{"op": "replace", "path": "/priority", "value": {"id": 1}}])
    assert r.status_code == 200 and r.json()["priority"] == {"id": 1, "name": "Priority 1 - Critical", "sort": 1}
    assert call(cw, "GET", "/service/tickets/%d" % tid).json()["priority"]["id"] == 1


@pytest.mark.parametrize("ops", [
    [{"op": "remove", "path": "/priority", "value": {"id": 1}}], [{"op": "replace", "path": "/summary", "value": {"id": 1}}],
    [{"op": "replace", "path": "/priority", "value": 1}], [{"op": "replace", "path": "/priority", "value": {"id": 9}}], [], {"op": "replace"},
])
def test_a_patch_the_stand_in_does_not_support_changes_nothing(cw, ops):
    tid = call(cw, "POST", "/service/tickets", GOOD).json()["id"]
    ok = call(cw, "PATCH", "/service/tickets/%d" % tid, [{"op": "replace", "path": "/priority", "value": {"id": 1}}])
    assert ok.status_code == 200  # positive control
    r = call(cw, "PATCH", "/service/tickets/%d" % tid, ops)
    assert r.status_code == 400
    assert next(t for t in cw.tickets if t["id"] == tid)["priority"]["id"] == 1


def test_a_patch_applies_all_or_nothing(cw):
    tid = call(cw, "POST", "/service/tickets", GOOD).json()["id"]
    r = call(cw, "PATCH", "/service/tickets/%d" % tid, [{"op": "replace", "path": "/priority", "value": {"id": 4}}, {"op": "replace", "path": "/nope", "value": {"id": 1}}])
    assert r.status_code == 400
    assert next(t for t in cw.tickets if t["id"] == tid)["priority"]["id"] == 2


def test_a_note_is_added_and_an_empty_one_is_refused(cw):
    tid = call(cw, "POST", "/service/tickets", GOOD).json()["id"]
    assert call(cw, "POST", "/service/tickets/%d/notes" % tid, {"text": "restarted Spooler"}).status_code == 201
    assert call(cw, "POST", "/service/tickets/%d/notes" % tid, {"text": "  "}).status_code == 400
    assert [n["text"] for n in cw.notes[tid]] == ["alert 1", "restarted Spooler"]


def test_a_write_to_a_ticket_that_does_not_exist_is_404(cw):
    assert call(cw, "PATCH", "/service/tickets/77", [{"op": "replace", "path": "/priority", "value": {"id": 1}}]).status_code == 404
    assert call(cw, "POST", "/service/tickets/77/notes", {"text": "x"}).status_code == 404


def test_a_write_without_the_keys_is_a_401_and_stores_nothing(cw):
    assert call(cw, "POST", "/service/tickets", GOOD).status_code == 201  # positive control
    r = call(cw, "POST", "/service/tickets", GOOD, headers={"clientId": "wrong"})
    assert r.status_code == 401
    assert len(cw.tickets) == 1


def test_a_write_that_is_not_json_content_is_a_415_and_stores_nothing(cw):
    assert call(cw, "POST", "/service/tickets", GOOD).status_code == 201  # positive control
    r = call(cw, "POST", "/service/tickets", GOOD, headers={"Content-Type": "text/plain"})
    assert r.status_code == 415
    assert len(cw.tickets) == 1
