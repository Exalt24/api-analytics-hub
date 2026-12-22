"""The attribute based access decision: tenant first, deny by default, deny beats allow."""
import itertools

import pytest

from app.abac import Condition, Policy, decide

VIEW_OWN_REGION = Policy("view-own-region", "allow", frozenset({"report.view"}),
                         (Condition("resource.region", "in", "subject.regions", ref=True),))
EXPORT_BY_LIMIT = Policy("export-up-to-limit", "allow", frozenset({"report.export"}),
                         (Condition("resource.rows", "lte", "subject.export_limit", ref=True),))
NO_EXPORT_OFF_NETWORK = Policy("no-export-off-network", "deny", frozenset({"report.export"}),
                               (Condition("environment.network", "ne", "office"),))
POLICIES = (VIEW_OWN_REGION, EXPORT_BY_LIMIT, NO_EXPORT_OFF_NETWORK)

SUBJECT = {"tenant_id": "t1", "regions": ["north"], "export_limit": 100}
REPORT = {"tenant_id": "t1", "region": "north", "rows": 40}
OFFICE = {"network": "office"}


def test_allows_a_matching_request():
    assert decide(POLICIES, "report.view", SUBJECT, REPORT).allowed
    assert decide(POLICIES, "report.export", SUBJECT, REPORT, OFFICE).allowed


def test_refuses_another_tenant_even_with_an_allow_all_policy():
    allow_all = Policy("all", "allow", frozenset({"report.view"}))
    other = {**REPORT, "tenant_id": "t2"}
    assert decide([allow_all], "report.view", SUBJECT, other).reason == "tenant mismatch"
    assert not decide([allow_all], "report.view", {}, {}).allowed


def test_denies_by_default():
    assert decide(POLICIES, "report.delete", SUBJECT, REPORT).reason == "no policy allows it"
    assert not decide(POLICIES, "report.view", SUBJECT, {**REPORT, "region": "south"}).allowed


def test_deny_beats_allow_in_any_order():
    for order in itertools.permutations(POLICIES):
        decision = decide(order, "report.export", SUBJECT, REPORT, {"network": "home"})
        assert decision.reason == "denied by no-export-off-network"


def test_a_missing_attribute_never_allows_and_never_escapes_a_deny():
    assert not decide(POLICIES, "report.view", {"tenant_id": "t1"}, REPORT).allowed
    assert not decide(POLICIES, "report.export", SUBJECT, REPORT).allowed
    assert not decide(POLICIES, "report.export", SUBJECT, REPORT, {"network": None}).allowed


def test_values_that_cannot_be_compared_do_not_allow():
    assert not decide(POLICIES, "report.export", SUBJECT, {**REPORT, "rows": "many"}, OFFICE).allowed


@pytest.mark.parametrize("rows,limit", [(r, m) for r in (0, 99, 100, 101) for m in (0, 100)])
def test_export_limit_matches_plain_comparison(rows, limit):
    got = decide(POLICIES, "report.export", {**SUBJECT, "export_limit": limit}, {**REPORT, "rows": rows}, OFFICE)
    assert got.allowed is (rows <= limit)


def test_bad_policy_is_rejected_when_written():
    with pytest.raises(ValueError):
        Condition("subject.a", "like", 1)
    with pytest.raises(ValueError):
        Policy("p", "maybe", frozenset())
