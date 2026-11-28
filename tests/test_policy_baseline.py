"""The policy baseline comparison: the baseline file, the grant control algebra, worked examples for every item and defect, and 300 seeded random tenants checked against a brute force oracle.

No network. Every refusal runs a positive control first (the same input without the defect passes). Written from Microsoft's saved pages (docs/vendor-contract/graph-policy/); whether Microsoft
agrees with the DEFINITIONS in app/policy_baseline/baseline.py is not something a test here can prove: they are this tool's, and the module docstring says so.
"""
from __future__ import annotations

import copy
import itertools
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import policy_oracle as oracle  # noqa: E402
from app.policy_baseline import BaselineError, evaluate, parse_baseline  # noqa: E402
from app.policy_baseline import baseline as base_mod  # noqa: E402
from policy_fixtures import (BASELINE_DICT, BG_GROUP, BG_USER, CONTROLS, OTHER_GROUP, OTHER_USER, ROLE_GLOBAL, ROLE_OTHER, ROLE_SECURITY, ca_policy, compliance_policy,  # noqa: E402
                             good_world, random_world)

ROOT = Path(__file__).resolve().parents[1]


def run(ca, comp=None, baseline=None):
    b = parse_baseline(copy.deepcopy(baseline or BASELINE_DICT))
    return {f.requirement: f for f in evaluate(b, ca, comp)}


# ---------------------------------------------------------------------------------------- the baseline file


def test_the_sample_baseline_in_docs_loads():
    import json
    parse_baseline(json.loads((ROOT / "docs" / "policy-baseline" / "baseline.sample.json").read_text(encoding="utf-8")))


@pytest.mark.parametrize("edit,why", [
    (lambda d: d.update(extra=1), "unknown baseline key"),
    (lambda d: d.update(version=2), "baseline version"),
    (lambda d: d.update(conditional_access=["mfa_for_admins", "typo"]), "unknown conditional_access item"),
    (lambda d: d.update(conditional_access=["break_glass_excluded", "break_glass_excluded"]), "twice"),
    (lambda d: d.update(admin_roles=[]), "needs admin_roles"),
    (lambda d: d["break_glass"].update(users=[], groups=[]), "at least one break glass"),
    (lambda d: d["break_glass"].update(users=[BG_USER, BG_USER]), "same id twice"),
    (lambda d: d["break_glass"].update(extra=[]), "break_glass takes"),
    (lambda d: d["intune"]["windows10"].update(passwordRequired="yes"), "must be true, false or an object"),
    (lambda d: d["intune"]["windows10"].update(passwordMinimumLength={"min": 9, "max": 3}), "min above max"),
    (lambda d: d["intune"]["windows10"].update(passwordMinimumLength={"min": 1.5}), "must be true, false or an object"),
    (lambda d: d["intune"]["windows10"].update(passwordMinimumLength={"minimum": 3}), "must be true, false or an object"),
    (lambda d: d["intune"]["windows10"].update(passwordMinimumLength={}), "must be true, false or an object"),
    (lambda d: d["intune"].update(android={}), "at least one setting"),
])
def test_a_baseline_that_is_wrong_is_refused_at_load_and_the_good_one_loads(edit, why):
    parse_baseline(copy.deepcopy(BASELINE_DICT))  # positive control
    bad = copy.deepcopy(BASELINE_DICT)
    edit(bad)
    with pytest.raises(BaselineError, match=why):
        parse_baseline(bad)


def test_a_baseline_that_is_not_an_object_is_refused():
    with pytest.raises(BaselineError):
        parse_baseline([1, 2])


# ---------------------------------------------------------------------------------------- the grant control algebra


TOKENS = ("block", "mfa", "compliantDevice", "authStrength:mfa")


def all_control_sets():
    for n in range(len(TOKENS) + 1):
        for combo in itertools.combinations(TOKENS, n):
            yield frozenset(combo)


@pytest.mark.parametrize("operator", ["AND", "OR"])
def test_can_pass_requires_and_blocks_agree_with_trying_every_subset_of_controls(operator):
    checked = 0
    for controls in all_control_sets():
        for dead_n in range(len(TOKENS) + 1):
            for dead in itertools.combinations(TOKENS, dead_n):
                dead = frozenset(dead)
                assert base_mod.can_pass(controls, operator, dead) == oracle.can_pass(set(controls), operator, set(dead)), (sorted(controls), operator, sorted(dead))
                checked += 1
        for needed in ({"mfa", "authStrength:mfa"}, {"compliantDevice"}):
            assert base_mod.requires(controls, operator, frozenset(needed)) == oracle.requires(set(controls), operator, set(needed)), (sorted(controls), operator, sorted(needed))
        assert base_mod.blocks(controls, operator) == oracle.blocks(set(controls), operator), (sorted(controls), operator)
    assert checked == 2 ** len(TOKENS) * 2 ** len(TOKENS)


@pytest.mark.parametrize("controls,operator,needed,expected", [
    (["mfa"], "OR", {"mfa"}, True),
    (["mfa", "compliantDevice"], "AND", {"mfa"}, True),
    (["mfa", "compliantDevice"], "OR", {"mfa"}, False),   # either control is enough, so MFA is not required
    ([], "AND", {"mfa"}, False),
    (["block"], "OR", {"mfa"}, False),                    # a block requires nothing: it stops everyone
    (["block", "mfa"], "AND", {"mfa"}, False),
])
def test_requires_in_words(controls, operator, needed, expected):
    assert base_mod.requires(frozenset(controls), operator, frozenset(needed)) is expected


def test_a_block_beside_another_control_with_or_does_not_block():
    assert base_mod.blocks(frozenset({"block"}), "OR") is True
    assert base_mod.blocks(frozenset({"block", "mfa"}), "OR") is False   # the user can satisfy mfa instead
    assert base_mod.blocks(frozenset({"block", "mfa"}), "AND") is True


# ---------------------------------------------------------------------------------------- worked examples


def test_a_tenant_that_meets_the_baseline_has_no_drift():
    ca, comp = good_world()
    findings = run(ca, comp)
    assert {k: f.status for k, f in findings.items()} == {"mfa_for_admins": "ok", "block_legacy_auth": "ok", "require_compliant_device": "ok", "break_glass_excluded": "ok", "intune.windows10": "ok"}


def test_every_item_is_missing_in_an_empty_tenant_except_the_break_glass_check_which_has_nothing_to_find():
    findings = run([], [])
    assert {k: f.status for k, f in findings.items()} == {"mfa_for_admins": "missing", "block_legacy_auth": "missing", "require_compliant_device": "missing", "break_glass_excluded": "ok",
                                                          "intune.windows10": "missing"}


@pytest.mark.parametrize("state,defect", [("disabled", "state:disabled"), ("enabledForReportingButNotEnforced", "state:enabledForReportingButNotEnforced")])
def test_a_policy_that_is_not_enforced_is_weak_and_says_why(state, defect):
    ca, _ = good_world()
    assert run(ca)["require_compliant_device"].status == "ok"                       # positive control
    ca[2]["state"] = state
    f = run(ca)["require_compliant_device"]
    assert f.status == "weak" and defect in f.detail and f.policies[0][0] == "c-device"


def test_an_exclusion_beyond_the_break_glass_accounts_makes_a_policy_weak_until_the_baseline_allows_it():
    ca, _ = good_world()
    ca[2]["conditions"]["users"]["excludeUsers"].append(OTHER_USER)
    f = run(ca)["require_compliant_device"]
    assert f.status == "weak" and "excludes:%s" % OTHER_USER in f.detail
    allowed = copy.deepcopy(BASELINE_DICT)
    allowed["allowed_exclusions"]["users"] = [OTHER_USER]
    assert run(ca, baseline=allowed)["require_compliant_device"].status == "ok"


def test_mfa_for_admins_needs_every_admin_role_covered_all_apps_and_mfa_that_cannot_be_skipped():
    ca, _ = good_world()
    assert run(ca)["mfa_for_admins"].status == "ok"                                  # positive control
    ca[0]["conditions"]["users"]["includeRoles"] = [ROLE_GLOBAL]
    f = run(ca)["mfa_for_admins"]
    assert f.status == "weak" and "roles-not-covered:%s" % ROLE_SECURITY in f.detail
    ca[0]["conditions"]["users"]["includeRoles"] = [ROLE_GLOBAL, ROLE_SECURITY]
    ca[0]["conditions"]["applications"]["includeApplications"] = ["app-1"]
    assert "apps-not-all" in run(ca)["mfa_for_admins"].detail
    ca[0]["conditions"]["applications"]["includeApplications"] = ["All"]
    ca[0]["grantControls"].update(operator="OR", builtInControls=["mfa", "compliantDevice"])
    assert run(ca)["mfa_for_admins"].status == "missing"                             # either control passes, so MFA is not required


def test_all_users_policy_covers_the_admin_roles_unless_it_excludes_one():
    ca = [ca_policy("a", controls=["mfa"], exclude_groups=(BG_GROUP,), exclude_users=(BG_USER,))]
    assert run(ca)["mfa_for_admins"].status == "ok"
    ca[0]["conditions"]["users"]["excludeRoles"] = [ROLE_SECURITY]
    f = run(ca)["mfa_for_admins"]
    assert f.status == "weak" and "roles-not-covered:%s" % ROLE_SECURITY in f.detail and "excludes:" in f.detail


def test_an_authentication_strength_that_satisfies_mfa_counts_as_mfa():
    ca = [ca_policy("a", controls=[], strength="mfa", operator="AND", exclude_groups=(BG_GROUP,), exclude_users=(BG_USER,))]
    assert run(ca)["mfa_for_admins"].status == "ok"
    ca[0]["grantControls"]["authenticationStrength"]["requirementsSatisfied"] = "none"
    assert run(ca)["mfa_for_admins"].status == "missing"


def test_legacy_auth_block_needs_both_legacy_client_types_and_a_real_block():
    ca, _ = good_world()
    assert run(ca)["block_legacy_auth"].status == "ok"                               # positive control
    ca[1]["conditions"]["clientAppTypes"] = ["exchangeActiveSync"]
    assert run(ca)["block_legacy_auth"].status == "missing"
    ca[1]["conditions"]["clientAppTypes"] = ["exchangeActiveSync", "other"]
    ca[1]["grantControls"].update(builtInControls=["block", "mfa"], operator="OR")
    assert run(ca)["block_legacy_auth"].status == "missing"                          # block beside mfa with OR lets the user in with mfa


def test_the_break_glass_check_names_every_enabled_restricting_policy_that_does_not_exclude_the_accounts():
    ca, _ = good_world()
    assert run(ca)["break_glass_excluded"].status == "ok"                            # positive control
    ca[2]["conditions"]["users"]["excludeUsers"] = []
    f = run(ca)["break_glass_excluded"]
    assert f.status == "gap" and f.policies[0][0] == "c-device"
    ca[2]["state"] = "enabledForReportingButNotEnforced"                              # report-only policies need no exclusion
    assert run(ca)["break_glass_excluded"].status == "ok"
    ca[2]["state"] = "enabled"
    ca[2]["grantControls"] = None                                                     # no control, nothing restricted
    assert run(ca)["break_glass_excluded"].status == "ok"


def test_a_policy_that_cannot_reach_the_break_glass_accounts_needs_no_exclusion():
    ca = [ca_policy("a", include_users=(), include_roles=(ROLE_OTHER,), controls=["mfa"])]
    assert run(ca)["break_glass_excluded"].status == "ok"
    ca[0]["conditions"]["users"]["includeRoles"] = [ROLE_GLOBAL]                      # the role the break glass accounts hold
    assert run(ca)["break_glass_excluded"].status == "gap"


def test_a_group_excluded_but_a_user_missing_is_still_a_gap():
    ca = [ca_policy("a", controls=["mfa"], exclude_groups=(BG_GROUP,))]
    assert run(ca)["break_glass_excluded"].status == "gap"
    ca[0]["conditions"]["users"]["excludeUsers"] = [BG_USER]
    assert run(ca)["break_glass_excluded"].status == "ok"


@pytest.mark.parametrize("name,value,defect", [("passwordRequired", False, "passwordRequired:False"), ("passwordRequired", 1, "passwordRequired:1"), ("bitLockerEnabled", False, "bitLockerEnabled:False"),
                                               ("passwordMinimumLength", 4, "passwordMinimumLength:4"), ("passwordMinutesOfInactivityBeforeLock", 60, "passwordMinutesOfInactivityBeforeLock:60")])
def test_an_intune_setting_below_the_baseline_makes_the_policy_weak(name, value, defect):
    _, comp = good_world()
    assert run([], comp)["intune.windows10"].status == "ok"                          # positive control
    comp[0][name] = value
    f = run([], comp)["intune.windows10"]
    assert f.status == "weak" and defect in f.detail


def test_an_intune_policy_that_carries_no_baseline_setting_is_unreadable_and_a_policy_of_another_platform_does_not_count():
    comp = [compliance_policy("w", "windows10")]
    assert run([], comp)["intune.windows10"].status == "unreadable"
    assert run([], [compliance_policy("a", "android", passwordRequired=True)])["intune.windows10"].status == "missing"


def test_a_setting_that_is_absent_is_a_defect_and_a_boolean_is_not_a_number():
    _, comp = good_world()
    del comp[0]["bitLockerEnabled"]
    assert "bitLockerEnabled:not-returned" in run([], comp)["intune.windows10"].detail
    _, comp = good_world()
    comp[0]["passwordMinutesOfInactivityBeforeLock"] = True        # True is 1 in Python, which would sit under the maximum of 15
    f = run([], comp)["intune.windows10"]
    assert f.status == "weak" and "passwordMinutesOfInactivityBeforeLock:True" in f.detail


def test_the_closest_policy_is_the_one_with_fewest_defects_then_lowest_id():
    ca = [ca_policy("z", controls=["compliantDevice"], state="disabled"), ca_policy("b", controls=["compliantDevice"], state="disabled", include_apps=("app-1",)),
          ca_policy("a", controls=["compliantDevice"], state="disabled", include_apps=("app-1",))]
    f = run(ca)["require_compliant_device"]
    assert f.policies[0][0] == "z"
    ca[0]["state"] = "enabled"
    ca[0]["conditions"]["users"]["excludeUsers"] = [OTHER_USER]
    assert run(ca)["require_compliant_device"].policies[0][0] == "z"                 # one defect still beats two
    ca[0]["conditions"]["users"]["excludeGroups"] = [OTHER_GROUP]
    ca[0]["conditions"]["users"]["excludeRoles"] = [ROLE_OTHER]
    assert run(ca)["require_compliant_device"].policies[0][0] == "z"                 # excludes is one defect however many ids


def test_intune_items_are_skipped_when_the_tenant_was_not_read_for_them():
    ca, _ = good_world()
    assert "intune.windows10" not in run(ca, None)


# ---------------------------------------------------------------------------------------- seeded random tenants against the oracle


def finding_view(f):
    defects = sorted(f.detail[len("closest policy has: "):].split("; ")) if f.status == "weak" or (f.requirement.startswith("intune.") and f.status == "weak") else []
    return {"requirement": f.requirement, "status": f.status, "defects": defects, "ids": sorted(p[0] for p in f.policies)}


def test_300_seeded_tenants_agree_with_the_brute_force_oracle_and_cover_every_status():
    seen_status = set()
    seen_defect_kinds = set()
    for seed in range(300):
        baseline_dict, ca, comp = random_world(seed)
        want = oracle.evaluate(baseline_dict, ca, comp)
        got = [finding_view(f) for f in evaluate(parse_baseline(copy.deepcopy(baseline_dict)), ca, comp)]
        assert got == want, "seed %d" % seed
        for w in want:
            seen_status.add(w["status"])
            for d in w["defects"]:
                seen_defect_kinds.add(d.split(":")[0])
    assert seen_status == {"ok", "weak", "missing", "gap", "unreadable"}, seen_status
    assert {"state", "excludes", "users-not-all", "apps-not-all", "roles-not-covered", "passwordRequired", "passwordMinimumLength"} <= seen_defect_kinds, seen_defect_kinds


def test_every_control_name_the_pages_list_is_handled_without_error():
    for control in CONTROLS:
        run([ca_policy("a", controls=[control])])
