"""The two gates a pipeline stage runs: a regression gate over measured numbers, and an audit of an environment's approval check.

REGRESSION GATE. A baseline file says, per metric, which direction is better and how far a run may drift before it blocks: `{"metric": {"value": 12.0, "better": "lower", "tolerance_pct": 25}}`.
A current run is `{"metric": 13.1}`. The gate FAILS CLOSED: a metric in the baseline that the run did not report is a failure (a measurement that silently stopped is the regression nobody sees),
a non-number is a failure, and a metric the run reports that the baseline does not know is listed as new and does not fail it.

APPROVAL CHECK AUDIT. Given the check configurations Azure DevOps returns for an environment (`AdoClient.check_configurations`), it lists what is missing for a human approval gate that
holds a separation of duties: an approval check at all, at least one approver, the requester barred from approving their own run, and a timeout. It judges the settings it is shown, it does not
configure anything.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Mapping

APPROVAL_TYPE_ID = "8c6f20a7-a545-4486-9777-f762fafe0d4d"


@dataclass(frozen=True)
class GateResult:
    ok: bool
    failures: tuple[str, ...]
    new_metrics: tuple[str, ...]


def regression_gate(baseline: Mapping[str, Mapping[str, Any]], current: Mapping[str, Any]) -> GateResult:
    failures: list[str] = []
    for name, spec in baseline.items():
        better, tol, base = spec.get("better"), spec.get("tolerance_pct"), spec.get("value")
        if better not in ("lower", "higher") or not isinstance(tol, (int, float)) or tol < 0 or isinstance(base, bool) or not isinstance(base, (int, float)):
            failures.append("%s: the baseline entry is malformed" % name)
            continue
        if name not in current:
            failures.append("%s: not reported by this run" % name)
            continue
        value = current[name]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            failures.append("%s: %r is not a finite number" % (name, value))
            continue
        limit = base * (1 + tol / 100) if better == "lower" else base * (1 - tol / 100)
        worse = value > limit if better == "lower" else value < limit
        if worse:
            failures.append("%s: %s is past the limit %s (baseline %s, %s is better, tolerance %s%%)" % (name, value, round(limit, 6), base, better, tol))
    new = tuple(sorted(set(current) - set(baseline)))
    return GateResult(not failures, tuple(failures), new)


def audit_environment_checks(configs: list[Mapping[str, Any]]) -> list[str]:
    """What a human approval gate with separation of duties still lacks. An empty list means nothing is missing from what was shown."""
    approvals = [c for c in configs if ((c.get("type") or {}).get("id") or "").lower() == APPROVAL_TYPE_ID and not c.get("isDisabled")]
    if not approvals:
        return ["the environment has no enabled approval check"]
    problems: list[str] = []
    for c in approvals:
        settings = c.get("settings") or {}
        label = "approval check %s" % c.get("id", "?")
        if not settings.get("approvers"):
            problems.append("%s has no approvers" % label)
        if settings.get("requesterCannotBeApprover") is not True:
            problems.append("%s lets the requester approve their own run" % label)
        if not isinstance(c.get("timeout"), int) or c["timeout"] <= 0:
            problems.append("%s has no timeout, so an unanswered request would wait for ever" % label)
    return problems
