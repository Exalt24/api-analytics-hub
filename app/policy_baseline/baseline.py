"""The baseline a tenant's Conditional Access and Intune policies are compared with, and the comparison.

The baseline is a JSON file (docs/policy-baseline/baseline.sample.json). The comparison is a pure function of two lists of policies as Graph returns them, so it can be tested against a brute
force oracle with no network. Every rule here is THIS TOOL'S definition of a baseline item; Microsoft's pages state the fields and their values, not what a good policy is (what they leave
unstated is in docs/vendor-contract/graph-policy/README.md).

WHAT A POLICY COUNTS AS. A "candidate" for an item is a policy whose grant controls do the job (below). A candidate with no defect satisfies the item. A candidate with defects is reported as
`weak` with the defects of the closest one (fewest, then lowest id). No candidate is `missing`. The defects are:

    state:<state>            the policy is not `enabled` (a report-only or disabled policy enforces nothing)
    excludes:<ids>           it excludes users, groups or roles the baseline does not allow (break glass accounts are always allowed)
    users-not-all            the item needs everyone and `includeUsers` lacks "All"
    apps-not-all             the item needs every application and `includeApplications` lacks "All", or `excludeApplications` is not empty
    roles-not-covered:<ids>  an administrator role of the baseline is neither included nor (with "All" users) left out of the exclusions

GRANT CONTROLS. A policy lists `builtInControls` and an `operator` (AND or OR). `block` is treated as a control nobody can satisfy. A policy CAN BE PASSED when, with the unsatisfiable controls
removed, the operator is still met: AND needs every control satisfied, OR needs one (no controls at all can be passed). A policy REQUIRES a control when it can be passed and cannot be passed with
that control unsatisfiable. A policy BLOCKS when it lists `block` and cannot be passed. An `authenticationStrength` whose `requirementsSatisfied` is `mfa` counts as one more control of the
policy and as an MFA control (the policy page shows that shape; it does not say how it combines with the operator, so it is treated as one more listed control).

THE ITEMS.
    mfa_for_admins            candidate: requires MFA (`mfa` or an MFA authentication strength). Needs all apps, and covers every administrator role of the baseline.
    block_legacy_auth         candidate: blocks, with `clientAppTypes` holding both `exchangeActiveSync` and `other`. Needs everyone and all applications.
    require_compliant_device  candidate: requires `compliantDevice`. Needs everyone and all applications.
    break_glass_excluded      every ENABLED policy that restricts sign-in (it lists a control or an authentication strength, `block` included) and could reach a break glass account must exclude them.
                              "Could reach" is: `All` users, a break glass user or group included, or a role the break glass accounts hold included. Excluded means every break glass user is in
                              `excludeUsers` and every break glass group is in `excludeGroups`. Status `ok`, or `gap` naming the policies. Microsoft's emergency access page says report-only policies need no exclusion.
    intune.<platform>         a compliance policy of `#microsoft.graph.<platform>CompliancePolicy` whose every baseline setting holds (a boolean must be equal, a number within `min` and `max`). A
                              setting the policy does not carry is a defect `<name>:not-returned`; a candidate that carries none of the baseline settings is `unreadable`.
    defender.edr, defender.antivirus, defender.legacy_atp
                              the Microsoft Defender for Endpoint items of the baseline's `defender` section, defined in app/policy_baseline/defender.py.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

from .defender import LEGACY_PROPS, evaluate_defender

__all__ = ["Baseline", "BaselineError", "Finding", "load_baseline", "parse_baseline", "evaluate", "can_pass", "requires", "blocks", "CA_ITEMS", "STATUSES"]

CA_ITEMS = ("mfa_for_admins", "block_legacy_auth", "require_compliant_device", "break_glass_excluded")
STATUSES = ("ok", "weak", "missing", "gap", "unreadable")
LEGACY_CLIENT_TYPES = ("exchangeActiveSync", "other")
MFA_CONTROLS = frozenset({"mfa", "authStrength:mfa"})
STRENGTH_MFA = "authStrength:mfa"
TOP_KEYS = {"version", "break_glass", "admin_roles", "allowed_exclusions", "conditional_access", "intune", "defender"}
DEFENDER_KEYS = {"edr", "antivirus", "legacy_atp"}


class BaselineError(ValueError):
    """The baseline file is not usable. Raised at load so a typo is found before any tenant is read."""


@dataclass(frozen=True)
class Finding:
    requirement: str
    status: str
    detail: str = ""
    policies: tuple[tuple[str, str], ...] = ()

    @property
    def drift(self) -> bool:
        return self.status != "ok"


@dataclass(frozen=True)
class Baseline:
    break_glass_users: tuple[str, ...]
    break_glass_groups: tuple[str, ...]
    break_glass_roles: tuple[str, ...]
    admin_roles: tuple[str, ...]
    allowed_users: tuple[str, ...]
    allowed_groups: tuple[str, ...]
    allowed_roles: tuple[str, ...]
    ca_items: tuple[str, ...]
    intune: dict[str, dict[str, dict[str, Any]]] = field(default_factory=dict)
    #: The Defender for Endpoint section: `edr` (True to require an assigned EDR policy), `antivirus` (setting definition id -> the value it must hold), `legacy_atp` (property -> boolean). Empty: not checked.
    defender: dict[str, Any] = field(default_factory=dict)


# ---------------------------------------------------------------------------------------- loading


def _strings(value: Any, what: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
        raise BaselineError("%s must be a list of non-empty strings" % what)
    if len(set(value)) != len(value):
        raise BaselineError("%s lists the same id twice" % what)
    return tuple(value)


def _parse_defender(section: Any) -> dict[str, Any]:
    if section is None:
        return {}
    if not isinstance(section, dict) or not section:
        raise BaselineError("defender must be an object with edr, antivirus and/or legacy_atp")
    unknown = set(section) - DEFENDER_KEYS
    if unknown:
        raise BaselineError("unknown defender key(s): %s (known: %s)" % (", ".join(sorted(unknown)), ", ".join(sorted(DEFENDER_KEYS))))
    out: dict[str, Any] = {}
    if "edr" in section:
        if not isinstance(section["edr"], bool):
            raise BaselineError("defender.edr must be true or false")
        if section["edr"]:
            out["edr"] = True
    if "antivirus" in section:
        settings = section["antivirus"]
        if not isinstance(settings, dict) or not settings:
            raise BaselineError("defender.antivirus must name at least one setting")
        for did, value in settings.items():
            if not isinstance(did, str) or not did.strip():
                raise BaselineError("defender.antivirus names a setting with no definition id")
            if not isinstance(value, (bool, int, str)) or (isinstance(value, str) and not value):
                raise BaselineError("defender.antivirus.%s must be a boolean, a whole number or a non-empty string" % did)
        out["antivirus"] = dict(settings)
    if "legacy_atp" in section:
        props = section["legacy_atp"]
        if not isinstance(props, dict) or not props:
            raise BaselineError("defender.legacy_atp must name at least one property")
        for name, value in props.items():
            if name not in LEGACY_PROPS:
                raise BaselineError("defender.legacy_atp.%s is not a property this tool reads (known: %s)" % (name, ", ".join(LEGACY_PROPS)))
            if not isinstance(value, bool):
                raise BaselineError("defender.legacy_atp.%s must be true or false" % name)
        out["legacy_atp"] = dict(props)
    if not out:
        raise BaselineError("defender asks for nothing: set edr true, or name antivirus settings or legacy_atp properties")
    return out


def parse_baseline(data: Any) -> Baseline:
    if not isinstance(data, dict):
        raise BaselineError("the baseline must be a JSON object")
    unknown = set(data) - TOP_KEYS
    if unknown:
        raise BaselineError("unknown baseline key(s): %s" % ", ".join(sorted(unknown)))
    if data.get("version") != 1:
        raise BaselineError("baseline version must be 1")
    bg = data.get("break_glass") or {}
    if not isinstance(bg, dict) or set(bg) - {"users", "groups", "roles"}:
        raise BaselineError("break_glass takes users, groups and roles only")
    users, groups, roles = (_strings(bg.get(k), "break_glass." + k) for k in ("users", "groups", "roles"))
    allowed = data.get("allowed_exclusions") or {}
    if not isinstance(allowed, dict) or set(allowed) - {"users", "groups", "roles"}:
        raise BaselineError("allowed_exclusions takes users, groups and roles only")
    items = tuple(data.get("conditional_access") or ())
    for item in items:
        if item not in CA_ITEMS:
            raise BaselineError("unknown conditional_access item %r (known: %s)" % (item, ", ".join(CA_ITEMS)))
    if len(set(items)) != len(items):
        raise BaselineError("conditional_access lists an item twice")
    admin_roles = _strings(data.get("admin_roles"), "admin_roles")
    if "mfa_for_admins" in items and not admin_roles:
        raise BaselineError("mfa_for_admins needs admin_roles: the role ids that count as administrators")
    if "break_glass_excluded" in items and not (users or groups):
        raise BaselineError("break_glass_excluded needs at least one break glass user or group id")
    intune: dict[str, dict[str, dict[str, Any]]] = {}
    for platform, settings in (data.get("intune") or {}).items():
        if not isinstance(settings, dict) or not settings:
            raise BaselineError("intune.%s must name at least one setting" % platform)
        rules: dict[str, dict[str, Any]] = {}
        for name, rule in settings.items():
            if isinstance(rule, bool):
                rules[name] = {"equals": rule}
            elif isinstance(rule, dict) and rule and set(rule) <= {"min", "max"} and all(isinstance(v, int) and not isinstance(v, bool) for v in rule.values()):
                if "min" in rule and "max" in rule and rule["min"] > rule["max"]:
                    raise BaselineError("intune.%s.%s has min above max" % (platform, name))
                rules[name] = dict(rule)
            else:
                raise BaselineError("intune.%s.%s must be true, false or an object with min and/or max whole numbers" % (platform, name))
        intune[platform] = rules
    return Baseline(users, groups, roles, admin_roles, _strings(allowed.get("users"), "allowed_exclusions.users"), _strings(allowed.get("groups"), "allowed_exclusions.groups"),
                    _strings(allowed.get("roles"), "allowed_exclusions.roles"), items, intune, _parse_defender(data.get("defender")))


def load_baseline(path: str | Path) -> Baseline:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except ValueError as exc:
        raise BaselineError("the baseline is not valid JSON: %s" % exc) from None
    return parse_baseline(data)


# ---------------------------------------------------------------------------------------- grant controls


def controls_of(policy: dict[str, Any]) -> tuple[frozenset[str], str]:
    """The controls a policy lists (strings) and its operator. An authentication strength that satisfies MFA is one more control."""
    grant = policy.get("grantControls") or {}
    listed = {c for c in (grant.get("builtInControls") or []) if isinstance(c, str)}
    strength = grant.get("authenticationStrength")
    if isinstance(strength, dict) and strength.get("requirementsSatisfied") == "mfa":
        listed.add(STRENGTH_MFA)
    elif isinstance(strength, dict):
        listed.add("authStrength:other")
    operator = grant.get("operator") if grant.get("operator") in ("AND", "OR") else "OR"
    return frozenset(listed), operator


def can_pass(controls: frozenset[str], operator: str, unsatisfiable: frozenset[str]) -> bool:
    """True when the policy's grant can still be met with the `unsatisfiable` controls (and `block`) impossible."""
    dead = unsatisfiable | {"block"}
    if operator == "AND":
        return not (controls & dead)
    return not controls or bool(controls - dead)


def requires(controls: frozenset[str], operator: str, needed: frozenset[str]) -> bool:
    return can_pass(controls, operator, frozenset()) and not can_pass(controls, operator, needed)


def blocks(controls: frozenset[str], operator: str) -> bool:
    # `"block" in controls` is implied by "cannot be passed" (block is the only control dead by default); it stays so the line reads as the definition. No test can tell the two apart.
    return "block" in controls and not can_pass(controls, operator, frozenset())


# ---------------------------------------------------------------------------------------- the policy items


def _lists(policy: dict[str, Any]) -> dict[str, list[str]]:
    users = (policy.get("conditions") or {}).get("users") or {}
    apps = (policy.get("conditions") or {}).get("applications") or {}
    pick = lambda d, k: [v for v in (d.get(k) or []) if isinstance(v, str)]  # noqa: E731
    return {"iu": pick(users, "includeUsers"), "eu": pick(users, "excludeUsers"), "ig": pick(users, "includeGroups"), "eg": pick(users, "excludeGroups"),
            "ir": pick(users, "includeRoles"), "er": pick(users, "excludeRoles"), "ia": pick(apps, "includeApplications"), "ea": pick(apps, "excludeApplications")}


def _state_defect(policy: dict[str, Any]) -> list[str]:
    state = policy.get("state")
    return [] if state == "enabled" else ["state:%s" % state]


def _excludes_defect(b: Baseline, lists: dict[str, list[str]]) -> list[str]:
    extra = [i for i in lists["eu"] if i not in b.break_glass_users and i not in b.allowed_users]
    extra += [i for i in lists["eg"] if i not in b.break_glass_groups and i not in b.allowed_groups]
    extra += [i for i in lists["er"] if i not in b.allowed_roles]
    return ["excludes:%s" % ",".join(sorted(extra))] if extra else []


def _apps_defect(lists: dict[str, list[str]]) -> list[str]:
    return [] if "All" in lists["ia"] and not lists["ea"] else ["apps-not-all"]


def _users_all_defect(lists: dict[str, list[str]]) -> list[str]:
    return [] if "All" in lists["iu"] else ["users-not-all"]


def _candidate_finding(item: str, rows: list[tuple[dict[str, Any], list[str]]], detail_ok: str) -> Finding:
    """`rows` are the candidates with their defects. Zero defects anywhere is ok; else the closest candidate; none is missing."""
    if not rows:
        return Finding(item, "missing", "no policy does this")
    best = min(rows, key=lambda r: (len(r[1]), r[0]["id"]))
    if not best[1]:
        return Finding(item, "ok", detail_ok, tuple((p["id"], str(p.get("displayName", ""))) for p, d in sorted(rows, key=lambda r: r[0]["id"]) if not d))
    return Finding(item, "weak", "closest policy has: " + "; ".join(best[1]), ((best[0]["id"], str(best[0].get("displayName", ""))),))


def _check_mfa_for_admins(b: Baseline, policies: list[dict[str, Any]]) -> Finding:
    rows = []
    for p in policies:
        controls, op = controls_of(p)
        if not requires(controls, op, MFA_CONTROLS):
            continue
        lists = _lists(p)
        uncovered = sorted(r for r in b.admin_roles if not (r in lists["ir"] or ("All" in lists["iu"] and r not in lists["er"])))
        defects = _state_defect(p) + _apps_defect(lists) + _excludes_defect(b, lists) + (["roles-not-covered:%s" % ",".join(uncovered)] if uncovered else [])
        rows.append((p, defects))
    return _candidate_finding("mfa_for_admins", rows, "MFA is required for every administrator role of the baseline")


def _check_block_legacy(b: Baseline, policies: list[dict[str, Any]]) -> Finding:
    rows = []
    for p in policies:
        controls, op = controls_of(p)
        types = (p.get("conditions") or {}).get("clientAppTypes") or []
        if not (blocks(controls, op) and all(t in types for t in LEGACY_CLIENT_TYPES)):
            continue
        lists = _lists(p)
        rows.append((p, _state_defect(p) + _users_all_defect(lists) + _apps_defect(lists) + _excludes_defect(b, lists)))
    return _candidate_finding("block_legacy_auth", rows, "legacy authentication clients are blocked for everyone")


def _check_compliant_device(b: Baseline, policies: list[dict[str, Any]]) -> Finding:
    rows = []
    for p in policies:
        controls, op = controls_of(p)
        if not requires(controls, op, frozenset({"compliantDevice"})):
            continue
        lists = _lists(p)
        rows.append((p, _state_defect(p) + _users_all_defect(lists) + _apps_defect(lists) + _excludes_defect(b, lists)))
    return _candidate_finding("require_compliant_device", rows, "a compliant device is required for everyone")


def _check_break_glass(b: Baseline, policies: list[dict[str, Any]]) -> Finding:
    offenders = []
    for p in policies:
        controls, _ = controls_of(p)
        if p.get("state") != "enabled" or not controls:
            continue
        lists = _lists(p)
        reaches = ("All" in lists["iu"] or bool(set(lists["iu"]) & set(b.break_glass_users)) or bool(set(lists["ig"]) & set(b.break_glass_groups))
                   or bool(set(lists["ir"]) & set(b.break_glass_roles)))
        excluded = all(u in lists["eu"] for u in b.break_glass_users) and all(g in lists["eg"] for g in b.break_glass_groups)
        if reaches and not excluded:
            offenders.append((p["id"], str(p.get("displayName", ""))))
    if offenders:
        return Finding("break_glass_excluded", "gap", "%d enabled policy(ies) could lock the break glass accounts out" % len(offenders), tuple(sorted(offenders)))
    return Finding("break_glass_excluded", "ok", "every enabled restricting policy that could reach the break glass accounts excludes them")


# ---------------------------------------------------------------------------------------- Intune


def _setting_defect(name: str, rule: dict[str, Any], policy: dict[str, Any]) -> str | None:
    if name not in policy or policy[name] is None:
        return "%s:not-returned" % name
    value = policy[name]
    if "equals" in rule:
        return None if isinstance(value, bool) and value == rule["equals"] else "%s:%r" % (name, value)
    if isinstance(value, bool) or not isinstance(value, int):
        return "%s:%r" % (name, value)
    if ("min" in rule and value < rule["min"]) or ("max" in rule and value > rule["max"]):
        return "%s:%d" % (name, value)
    return None


def _check_intune(b: Baseline, platform: str, rules: dict[str, dict[str, Any]], policies: list[dict[str, Any]]) -> Finding:
    item = "intune.%s" % platform
    wanted = "#microsoft.graph.%sCompliancePolicy" % platform
    candidates = [p for p in policies if p.get("@odata.type") == wanted]
    if not candidates:
        return Finding(item, "missing", "no %s compliance policy" % platform)
    if all(all(name not in p or p[name] is None for name in rules) for p in candidates):
        return Finding(item, "unreadable", "the answer carried none of the baseline settings (the list may return only the base fields)",
                       tuple(sorted((p["id"], str(p.get("displayName", ""))) for p in candidates)))
    scored = [(p, [d for d in (_setting_defect(n, r, p) for n, r in sorted(rules.items())) if d]) for p in candidates]
    best = min(scored, key=lambda r: (len(r[1]), r[0]["id"]))
    ident = ((best[0]["id"], str(best[0].get("displayName", ""))),)
    if not best[1]:
        return Finding(item, "ok", "a %s compliance policy meets every baseline setting" % platform, ident)
    return Finding(item, "weak", "closest policy has: " + "; ".join(best[1]), ident)


# ---------------------------------------------------------------------------------------- entry point

_CA_CHECKS = {"mfa_for_admins": _check_mfa_for_admins, "block_legacy_auth": _check_block_legacy, "require_compliant_device": _check_compliant_device,
              "break_glass_excluded": _check_break_glass}


def evaluate(baseline: Baseline, ca_policies: Iterable[dict[str, Any]], compliance_policies: Iterable[dict[str, Any]] | None = None, defender: dict[str, Any] | None = None) -> list[Finding]:
    """One finding per baseline item, in the order of the baseline. Intune items are skipped when `compliance_policies` is None (the tenant has no Intune licence or was not read), and the Defender items
    when `defender` is None (not read). `defender` holds `policies` (settings catalog policies, each with its `settings`) and `configurations` (device configurations)."""
    ca = list(ca_policies)
    out = [_CA_CHECKS[item](baseline, ca) for item in baseline.ca_items]
    if compliance_policies is not None:
        comp = list(compliance_policies)
        out += [_check_intune(baseline, platform, rules, comp) for platform, rules in sorted(baseline.intune.items())]
    if defender is not None and baseline.defender:
        out += [Finding(req, status, detail, policies) for req, status, detail, policies in evaluate_defender(baseline.defender, defender)]
    return out
