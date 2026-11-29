"""The stand-in Graph server for user lifecycle work (tests/graph_users_fake.py), checked against the facts the saved Microsoft pages state.

Each refusal has a positive control: the same call without the defect succeeds. What the stand-in invents (every error body, the status of refusals the pages do not name) is listed in the module
docstring and in docs/vendor-contract/graph-users/README.md, and a test here only pins that the stand-in behaves the same every time.
"""
from __future__ import annotations

import httpx
import pytest

from app.connectors.fake_http import Fault
from tests.graph_users_fake import ALL_PERMISSIONS, DEFAULT_PROPS, FakeGraphUsers

TOKEN = "stand-in-token"
SKU_A, SKU_B = "11111111-aaaa-4aaa-8aaa-000000000001", "22222222-bbbb-4bbb-8bbb-000000000002"
G_STATIC, G_DYNAMIC, G_LICENSED = "g0000000-0000-4000-8000-000000000001", "g0000000-0000-4000-8000-000000000002", "g0000000-0000-4000-8000-000000000003"
BOSS, ALICE = "b0000000-0000-4000-8000-000000000001", "a0000000-0000-4000-8000-000000000002"


@pytest.fixture()
def world():
    with FakeGraphUsers() as srv:
        tenant = srv.add_tenant(TOKEN, domains=["acme.example"])
        tenant.seed({
            "skus": [{"skuId": SKU_A, "partNumber": "O365_BUSINESS_PREMIUM", "enabled": 2, "grantsMailbox": True}, {"skuId": SKU_B, "partNumber": "POWER_BI_PRO", "enabled": 1}],
            "groups": [{"id": G_STATIC, "name": "Helpdesk"}, {"id": G_DYNAMIC, "name": "All staff", "dynamic": True, "members": [ALICE]}, {"id": G_LICENSED, "name": "Licensed", "licenses": [SKU_B]}],
            "users": [{"id": BOSS, "upn": "boss@acme.example", "usageLocation": "US"}, {"id": ALICE, "upn": "alice@acme.example", "usageLocation": "US", "licenses": [{"skuId": SKU_A}]}],
        })
        yield srv, tenant


def call(srv, method, path, body=None, *, token=TOKEN, params=None):
    return httpx.request(method, srv.url + "/v1.0" + path, json=body, params=params, headers={"Authorization": "Bearer " + token}, timeout=10)


NEW_USER = {"accountEnabled": True, "displayName": "New Person", "mailNickname": "newp", "userPrincipalName": "newp@acme.example", "passwordProfile": {"password": "x" * 12, "forceChangePasswordNextSignIn": True}}


def test_a_user_is_created_and_only_the_default_properties_come_back(world):
    srv, tenant = world
    r = call(srv, "POST", "/users", NEW_USER)
    assert r.status_code == 201
    shown = {k for k in r.json() if not k.startswith("@")}
    assert shown == set(DEFAULT_PROPS)
    assert "accountEnabled" not in r.json() and "assignedLicenses" not in r.json()
    assert [w[1] for w in tenant.writes] == ["/users"] and "passwordProfile" not in tenant.writes[0][2]


@pytest.mark.parametrize("missing", ["accountEnabled", "displayName", "mailNickname", "passwordProfile", "userPrincipalName"])
def test_each_property_the_create_page_requires_is_required(world, missing):
    srv, _ = world
    assert call(srv, "POST", "/users", NEW_USER).status_code == 201  # positive control
    bad = {k: v for k, v in NEW_USER.items() if k != missing}
    bad["userPrincipalName"] = "other@acme.example" if missing != "userPrincipalName" else None
    bad = {k: v for k, v in bad.items() if v is not None}
    assert call(srv, "POST", "/users", bad).status_code == 400


def test_an_unverified_domain_and_a_duplicate_upn_are_refused(world):
    srv, _ = world
    assert call(srv, "POST", "/users", {**NEW_USER, "userPrincipalName": "ok@acme.example"}).status_code == 201
    assert call(srv, "POST", "/users", {**NEW_USER, "userPrincipalName": "x@elsewhere.example"}).status_code == 400
    assert call(srv, "POST", "/users", {**NEW_USER, "userPrincipalName": "ALICE@acme.example"}).status_code == 400


def test_get_user_returns_the_default_set_and_select_adds_the_rest_and_a_missing_user_is_404(world):
    srv, _ = world
    plain = call(srv, "GET", "/users/alice@acme.example").json()
    assert set(plain) == set(DEFAULT_PROPS)
    picked = call(srv, "GET", "/users/" + ALICE, params={"$select": "accountEnabled,assignedLicenses,usageLocation"}).json()
    assert picked["accountEnabled"] is True and picked["usageLocation"] == "US" and [x["skuId"] for x in picked["assignedLicenses"]] == [SKU_A]
    assert call(srv, "GET", "/users/nobody@acme.example").status_code == 404
    assert call(srv, "GET", "/users/" + ALICE, params={"$select": "nonsense"}).status_code == 400


def test_the_user_list_pages_and_refuses_skip(world):
    srv, tenant = world
    srv.default_page = 100
    for i in range(5):
        call(srv, "POST", "/users", {**NEW_USER, "userPrincipalName": "u%d@acme.example" % i})
    seen, url, params = [], srv.url + "/v1.0/users", {"$top": "3"}
    while url:
        body = httpx.get(url, params=params, headers={"Authorization": "Bearer " + TOKEN}).json()
        seen += [u["id"] for u in body["value"]]
        url, params = body.get("@odata.nextLink"), None
    assert len(seen) == len(set(seen)) == len(tenant.users)
    assert call(srv, "GET", "/users", params={"$skip": "2"}).status_code == 400
    assert call(srv, "GET", "/users", params={"$top": "1000"}).status_code == 400
    assert call(srv, "GET", "/users", params={"$top": "999"}).status_code == 200  # positive control


def test_patch_user_is_204_and_account_enabled_needs_the_combination(world):
    srv, tenant = world
    assert call(srv, "PATCH", "/users/" + ALICE, {"accountEnabled": False}).status_code == 204
    assert tenant.users[ALICE]["accountEnabled"] is False
    tenant.permissions = {"User.EnableDisableAccount.All"}                       # the page says it needs User.Read.All beside it
    assert call(srv, "PATCH", "/users/" + ALICE, {"accountEnabled": True}).status_code == 403
    tenant.permissions = {"User.EnableDisableAccount.All", "User.Read.All"}
    assert call(srv, "PATCH", "/users/" + ALICE, {"accountEnabled": True}).status_code == 204


def test_assign_license_needs_remove_licenses_a_usage_location_and_a_free_unit(world):
    srv, tenant = world
    add_b = {"addLicenses": [{"skuId": SKU_B, "disabledPlans": []}], "removeLicenses": []}
    assert call(srv, "POST", "/users/" + BOSS + "/assignLicense", {"addLicenses": [{"skuId": SKU_B}]}).status_code == 400   # removeLicenses is required
    assert call(srv, "POST", "/users/" + BOSS + "/assignLicense", add_b).status_code == 200                              # positive control, and it is the only unit of SKU_B
    assert call(srv, "POST", "/users/" + ALICE + "/assignLicense", add_b).status_code == 400                              # none left
    call(srv, "POST", "/users", NEW_USER)
    new = tenant.find_user("newp@acme.example")["id"]
    assert call(srv, "POST", "/users/" + new + "/assignLicense", {"addLicenses": [{"skuId": SKU_A}], "removeLicenses": []}).status_code == 400   # no usageLocation
    call(srv, "PATCH", "/users/" + new, {"usageLocation": "us"})
    assert call(srv, "POST", "/users/" + new + "/assignLicense", {"addLicenses": [{"skuId": SKU_A}], "removeLicenses": []}).status_code == 200
    assert call(srv, "POST", "/users/" + new + "/assignLicense", {"addLicenses": [], "removeLicenses": [SKU_B]}).status_code == 400   # not held
    assert call(srv, "POST", "/users/" + new + "/assignLicense", {"addLicenses": [{"skuId": "nope"}], "removeLicenses": []}).status_code == 400
    assert call(srv, "POST", "/users/" + ALICE + "/assignLicense", {"addLicenses": [], "removeLicenses": [SKU_A]}).status_code == 200
    skus = {s["skuPartNumber"]: s for s in call(srv, "GET", "/subscribedSkus").json()["value"]}
    assert skus["O365_BUSINESS_PREMIUM"]["consumedUnits"] == 1 and skus["POWER_BI_PRO"]["consumedUnits"] == 1 and skus["POWER_BI_PRO"]["prepaidUnits"]["enabled"] == 1


def test_assigned_licenses_include_inherited_ones_and_the_states_tell_them_apart(world):
    srv, tenant = world
    assert call(srv, "POST", "/groups/" + G_LICENSED + "/members/$ref", {"@odata.id": "https://graph.microsoft.com/v1.0/directoryObjects/" + ALICE}).status_code == 204
    user = call(srv, "GET", "/users/" + ALICE, params={"$select": "assignedLicenses,licenseAssignmentStates"}).json()
    assert sorted(x["skuId"] for x in user["assignedLicenses"]) == sorted([SKU_A, SKU_B])
    by_group = {s["skuId"]: s["assignedByGroup"] for s in user["licenseAssignmentStates"]}
    assert by_group == {SKU_A: None, SKU_B: G_LICENSED}
    # an inherited licence cannot be removed with assignLicense (the page does not say what happens; the stand-in refuses), leaving the group is how it goes
    assert call(srv, "POST", "/users/" + ALICE + "/assignLicense", {"addLicenses": [], "removeLicenses": [SKU_B]}).status_code == 400
    assert call(srv, "DELETE", "/groups/%s/members/%s/$ref" % (G_LICENSED, ALICE)).status_code == 204
    assert [x["skuId"] for x in call(srv, "GET", "/users/" + ALICE, params={"$select": "assignedLicenses"}).json()["assignedLicenses"]] == [SKU_A]


def test_group_membership_add_and_remove_rules(world):
    srv, _ = world
    ref = {"@odata.id": "https://graph.microsoft.com/v1.0/directoryObjects/" + ALICE}
    assert call(srv, "POST", "/groups/" + G_STATIC + "/members/$ref", ref).status_code == 204
    assert call(srv, "POST", "/groups/" + G_STATIC + "/members/$ref", ref).status_code == 400          # already a member, as the page says
    assert call(srv, "POST", "/groups/" + G_DYNAMIC + "/members/$ref", {"@odata.id": "https://graph.microsoft.com/v1.0/directoryObjects/" + BOSS}).status_code == 400
    assert call(srv, "DELETE", "/groups/%s/members/%s/$ref" % (G_DYNAMIC, ALICE)).status_code == 400  # "You can't remove a member from groups with dynamic memberships"
    assert call(srv, "DELETE", "/groups/%s/members/%s/$ref" % (G_STATIC, ALICE)).status_code == 204
    assert call(srv, "DELETE", "/groups/%s/members/%s/$ref" % (G_STATIC, ALICE)).status_code == 404
    assert call(srv, "POST", "/groups/nope/members/$ref", ref).status_code == 404


def test_member_of_lists_groups_with_group_types_and_pages(world):
    srv, _ = world
    call(srv, "POST", "/groups/" + G_STATIC + "/members/$ref", {"@odata.id": "https://graph.microsoft.com/v1.0/directoryObjects/" + ALICE})
    srv.default_page = 1
    url, params, rows = srv.url + "/v1.0/users/%s/memberOf/microsoft.graph.group" % ALICE, {"$select": "id,displayName,groupTypes"}, []
    while url:
        body = httpx.get(url, params=params, headers={"Authorization": "Bearer " + TOKEN}).json()
        rows += body["value"]
        url, params = body.get("@odata.nextLink"), None
    assert sorted(r["displayName"] for r in rows) == ["All staff", "Helpdesk"]
    assert {r["displayName"]: r["groupTypes"] for r in rows} == {"All staff": ["DynamicMembership"], "Helpdesk": []}


def test_revoke_sign_in_sessions_moves_the_valid_from_time_and_returns_true(world):
    srv, tenant = world
    before = tenant.users[ALICE]["signInSessionsValidFromDateTime"]
    r = call(srv, "POST", "/users/" + ALICE + "/revokeSignInSessions")
    assert r.status_code == 200 and r.json()["value"] is True
    after = call(srv, "GET", "/users/" + ALICE, params={"$select": "signInSessionsValidFromDateTime"}).json()["signInSessionsValidFromDateTime"]
    assert after > before


def test_a_lossy_revoke_answers_200_and_leaves_the_valid_from_time_alone(world):
    srv, tenant = world
    before = tenant.users[ALICE]["signInSessionsValidFromDateTime"]
    tenant.lossy_revoke = True
    assert call(srv, "POST", "/users/" + ALICE + "/revokeSignInSessions").status_code == 200
    assert tenant.users[ALICE]["signInSessionsValidFromDateTime"] == before
    tenant.lossy_revoke = False
    call(srv, "POST", "/users/" + ALICE + "/revokeSignInSessions")                                  # positive control: an ordinary revoke moves it
    assert tenant.users[ALICE]["signInSessionsValidFromDateTime"] > before


def test_manager_is_set_with_a_reference_and_read_back(world):
    srv, _ = world
    assert call(srv, "GET", "/users/" + ALICE + "/manager").status_code == 404
    assert call(srv, "PUT", "/users/" + ALICE + "/manager/$ref", {"@odata.id": "https://graph.microsoft.com/v1.0/users/" + BOSS}).status_code == 204
    assert call(srv, "GET", "/users/" + ALICE + "/manager").json()["id"] == BOSS
    assert call(srv, "PUT", "/users/" + ALICE + "/manager/$ref", {"@odata.id": "https://graph.microsoft.com/v1.0/users/" + ALICE}).status_code == 400


def test_mailbox_settings_need_a_mailbox_licence_and_can_appear_late(world):
    srv, tenant = world
    assert call(srv, "GET", "/users/" + ALICE + "/mailboxSettings").status_code == 200       # holds SKU_A which grants a mailbox
    assert call(srv, "GET", "/users/" + BOSS + "/mailboxSettings").status_code == 404        # no licence
    tenant.mailbox_delay, tenant.mailbox_reads = 2, {}
    codes = [call(srv, "GET", "/users/" + ALICE + "/mailboxSettings").status_code for _ in range(3)]
    assert codes == [404, 404, 200]


def test_a_missing_permission_is_403_and_a_wrong_token_is_401_and_a_429_carries_retry_after(world):
    srv, tenant = world
    assert call(srv, "GET", "/users/" + ALICE).status_code == 200
    tenant.permissions = {"GroupMember.ReadWrite.All"}
    assert call(srv, "GET", "/users/" + ALICE).status_code == 403
    assert call(srv, "GET", "/subscribedSkus").status_code == 403
    tenant.permissions = set(ALL_PERMISSIONS)
    assert call(srv, "GET", "/subscribedSkus").status_code == 200
    assert call(srv, "GET", "/users", token="wrong").status_code == 401
    srv.faults.append(Fault(429, {"error": "slow"}, {"Retry-After": "2"}))
    r = call(srv, "GET", "/subscribedSkus")
    assert r.status_code == 429 and r.headers["Retry-After"] == "2"
    assert call(srv, "GET", "/subscribedSkus").status_code == 200


def test_a_lossy_group_answers_204_and_keeps_nobody(world):
    srv, tenant = world
    ref = {"@odata.id": "https://graph.microsoft.com/v1.0/directoryObjects/" + BOSS}
    assert call(srv, "POST", "/groups/" + G_STATIC + "/members/$ref", ref).status_code == 204          # positive control: this group keeps its members
    assert BOSS in tenant.groups[G_STATIC]["members"]
    tenant.groups[G_STATIC]["members"].clear()
    tenant.lossy_groups.add(G_STATIC)
    assert call(srv, "POST", "/groups/" + G_STATIC + "/members/$ref", ref).status_code == 204
    assert tenant.groups[G_STATIC]["members"] == set()
    assert [g["displayName"] for g in call(srv, "GET", "/users/" + BOSS + "/memberOf/microsoft.graph.group").json()["value"]] == []
