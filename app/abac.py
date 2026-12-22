"""Attribute based access control (ABAC) for decisions that a role alone cannot make.

A policy is data: an effect, the actions it covers and conditions over the attributes of the
subject, the resource and the request. Three rules hold for every decision:

1. Another tenant's resource is refused before any policy is read.
2. Nothing is allowed unless a policy allows it.
3. A matching deny beats any number of allows.

A condition that names a missing attribute, or compares values that cannot be compared, is not a
match for an allow. For a deny it is a match, so a half filled request cannot slip past one.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

_MISSING = object()

_OPERATORS = {
    "eq": lambda a, b: a == b,
    "ne": lambda a, b: a != b,
    "in": lambda a, b: a in b,
    "contains": lambda a, b: b in a,
    "lte": lambda a, b: a <= b,
    "gte": lambda a, b: a >= b,
}


@dataclass(frozen=True)
class Condition:
    """`left` is a dotted attribute ("subject.region"). `right` is a literal, or another attribute when `ref` is set."""

    left: str
    op: str
    right: Any
    ref: bool = False

    def __post_init__(self) -> None:
        if self.op not in _OPERATORS:
            raise ValueError(f"unknown operator {self.op!r}")


@dataclass(frozen=True)
class Policy:
    name: str
    effect: str
    actions: frozenset[str]
    conditions: tuple[Condition, ...] = ()

    def __post_init__(self) -> None:
        if self.effect not in ("allow", "deny"):
            raise ValueError(f"effect must be allow or deny, not {self.effect!r}")


@dataclass(frozen=True)
class Decision:
    allowed: bool
    reason: str


def _lookup(path: str, context: Mapping[str, Mapping[str, Any]]) -> Any:
    scope, _, name = path.partition(".")
    value = context.get(scope, {}).get(name, _MISSING)
    return _MISSING if value is None else value


def _holds(condition: Condition, context: Mapping[str, Mapping[str, Any]]) -> bool | None:
    """True or False, or None when the request does not carry enough to say."""
    left = _lookup(condition.left, context)
    right = _lookup(condition.right, context) if condition.ref else condition.right
    if left is _MISSING or right is _MISSING:
        return None
    try:
        return bool(_OPERATORS[condition.op](left, right))
    except TypeError:
        return None


def decide(policies: tuple[Policy, ...] | list[Policy], action: str, subject: Mapping[str, Any],
           resource: Mapping[str, Any], environment: Mapping[str, Any] | None = None) -> Decision:
    tenant = subject.get("tenant_id")
    if not tenant or resource.get("tenant_id") != tenant:
        return Decision(False, "tenant mismatch")
    context = {"subject": subject, "resource": resource, "environment": environment or {}}
    allowed_by = None
    for policy in policies:
        if action not in policy.actions:
            continue
        results = [_holds(c, context) for c in policy.conditions]
        if policy.effect == "deny":
            if all(r is not False for r in results):
                return Decision(False, f"denied by {policy.name}")
        elif allowed_by is None and all(r is True for r in results):
            allowed_by = policy.name
    if allowed_by:
        return Decision(True, f"allowed by {allowed_by}")
    return Decision(False, "no policy allows it")
