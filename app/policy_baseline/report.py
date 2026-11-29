"""Runs the baseline over several tenants and renders the drift as a plain table or JSON.

A tenant is read with its own access token (named by an environment variable in the tenants file; this tool never signs in). One tenant that cannot be read (a refused token, a throttle that
asks for a long wait, a broken answer) is reported as an error line and the others still run. Exit codes of the command line: 0 no drift, 1 drift, 2 a usage or file problem, 3 a tenant could
not be read.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Callable

from .baseline import Baseline, Finding, evaluate
from .graph import GraphBroken, GraphNotFound, GraphPolicyClient, GraphRefused, RateLimited

__all__ = ["TenantResult", "check_tenants", "render_table", "render_json", "exit_code"]


@dataclass
class TenantResult:
    tenant: str
    findings: list[Finding] = field(default_factory=list)
    error: str | None = None
    #: Intune was not read: the tenant answered the compliance list with a refusal (no licence or no consent), so Intune items are not reported.
    intune_skipped: str | None = None
    #: The Defender items were not read: the tenant refused the call (a missing permission) or does not answer the settings catalog here (404), so no Defender finding is reported for it.
    defender_skipped: str | None = None

    @property
    def drift(self) -> int:
        return sum(1 for f in self.findings if f.drift)


async def check_one(name: str, client: GraphPolicyClient, baseline: Baseline) -> TenantResult:
    result = TenantResult(name)
    try:
        ca = await client.conditional_access_policies()
        compliance = None
        if baseline.intune:
            try:
                compliance = await client.device_compliance_policies()
            except GraphRefused as exc:
                result.intune_skipped = str(exc)
        defender = None
        if baseline.defender:
            try:
                defender = await client.defender_data(baseline.defender)
            except (GraphRefused, GraphNotFound) as exc:
                result.defender_skipped = str(exc)
        result.findings = evaluate(baseline, ca, compliance, defender)
    except (GraphRefused, GraphBroken, RateLimited) as exc:
        result.error = "%s: %s" % (type(exc).__name__, exc)
    finally:
        await client.aclose()
    return result


async def check_tenants(tenants: list[tuple[str, Callable[[], GraphPolicyClient]]], baseline: Baseline) -> list[TenantResult]:
    """`tenants` is (name, a factory for that tenant's client). Tenants run one after another: Graph throttles per tenant and app, and a report is easier to read in order."""
    return [await check_one(name, make(), baseline) for name, make in tenants]


def exit_code(results: list[TenantResult]) -> int:
    if any(r.error for r in results):
        return 3
    return 1 if any(r.drift for r in results) else 0


def render_table(results: list[TenantResult]) -> str:
    rows = [("TENANT", "ITEM", "STATUS", "DETAIL")]
    for r in results:
        if r.error:
            rows.append((r.tenant, "(tenant)", "error", r.error))
            continue
        for f in r.findings:
            detail = f.detail + ("  [" + ", ".join("%s %s" % (pid, name) if name else pid for pid, name in f.policies) + "]" if f.policies and f.status != "ok" else "")
            rows.append((r.tenant, f.requirement, f.status, detail))
        if r.intune_skipped:
            rows.append((r.tenant, "intune", "skipped", r.intune_skipped))
        if r.defender_skipped:
            rows.append((r.tenant, "defender", "skipped", r.defender_skipped))
    widths = [max(len(row[i]) for row in rows) for i in range(3)]
    lines = ["%-*s  %-*s  %-*s  %s" % (widths[0], a, widths[1], b, widths[2], c, d) for a, b, c, d in rows]
    drift = sum(r.drift for r in results)
    unread = sum(1 for r in results if r.error)
    lines.append("")
    lines.append("%d tenant(s): %d item(s) drifted from the baseline, %d tenant(s) could not be read" % (len(results), drift, unread))
    return "\n".join(lines)


def render_json(results: list[TenantResult]) -> str:
    return json.dumps([{"tenant": r.tenant, "error": r.error, "intune_skipped": r.intune_skipped, "defender_skipped": r.defender_skipped, "drift": r.drift,
                        "findings": [{"requirement": f.requirement, "status": f.status, "detail": f.detail, "policies": [{"id": i, "displayName": n} for i, n in f.policies]} for f in r.findings]}
                       for r in results], indent=2)
