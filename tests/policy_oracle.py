# LIFESPAN: permanent (the brute force oracle the policy baseline comparison is checked against)
"""A second implementation of app/policy_baseline/baseline.py's comparison, written to share no code with it.

Where the application reasons ("AND passes when no listed control is unsatisfiable"), this enumerates: it tries every subset of a policy's controls as "the controls the user satisfied" and asks
whether the policy's operator is met. Where the application keeps rules as small functions, this builds one flat description of every policy and tests the definitions from the module docstring
directly. The definitions themselves are the same on purpose (they are the specification); the code that applies them is not.
"""
from __future__ import annotations

from itertools import chain, combinations
from typing import Any

LEGACY = ("exchangeActiveSync", "other")


def powerset(items):
    items = sorted(items)
    return chain.from_iterable(combinations(items, n) for n in range(len(items) + 1))


def policy_controls(policy: dict[str, Any]) -> tuple[set[str], str]:
    grant = policy.get("grantControls")
    controls: set[str] = set()
    op = "OR"
    if isinstance(grant, dict):
        for c in grant.get("builtInControls") or []:
            if isinstance(c, str):
                controls.add(c)
        strength = grant.get("authenticationStrength")
        if isinstance(strength, dict):
            controls.add("authStrength:mfa" if strength.get("requirementsSatisfied") == "mfa" else "authStrength:other")
        if grant.get("operator") == "AND":
            op = "AND"
    return controls, op


def can_pass(controls: set[str], op: str, dead: set[str]) -> bool:
    """Is there a set of satisfied controls, none of them dead or `block`, that meets the operator?"""
    usable = set(controls) - set(dead) - {"block"}
    for chosen in powerset(usable):
        satisfied = set(chosen)
        if op == "AND":
            ok = satisfied == controls
        else:
            ok = len(satisfied) > 0 or len(controls) == 0
        if ok:
            return True
    return False


def requires(controls: set[str], op: str, needed: set[str]) -> bool:
    return can_pass(controls, op, set()) and not can_pass(controls, op, needed)


def blocks(controls: set[str], op: str) -> bool:
    return "block" in controls and not can_pass(controls, op, set())


def flat(policy: dict[str, Any]) -> dict[str, Any]:
    users = ((policy.get("conditions") or {}).get("users")) or {}
    apps = ((policy.get("conditions") or {}).get("applications")) or {}
    get = lambda d, k: set(x for x in (d.get(k) or []) if isinstance(x, str))  # noqa: E731
    controls, op = policy_controls(policy)
    return {"id": policy["id"], "name": str(policy.get("displayName", "")), "state": policy.get("state"), "controls": controls, "op": op,
            "iu": get(users, "includeUsers"), "eu": get(users, "excludeUsers"), "ig": get(users, "includeGroups"), "eg": get(users, "excludeGroups"),
            "ir": get(users, "includeRoles"), "er": get(users, "excludeRoles"), "ia": get(apps, "includeApplications"), "ea": get(apps, "excludeApplications"),
            "types": set((policy.get("conditions") or {}).get("clientAppTypes") or [])}


def common_defects(f: dict[str, Any], b: dict[str, Any], *, need_all_users: bool, need_all_apps: bool) -> set[str]:
    out: set[str] = set()
    if f["state"] != "enabled":
        out.add("state:%s" % f["state"])
    if need_all_users and "All" not in f["iu"]:
        out.add("users-not-all")
    if need_all_apps and not ("All" in f["ia"] and not f["ea"]):
        out.add("apps-not-all")
    allowed_u = set(b["break_glass"]["users"]) | set(b["allowed_exclusions"]["users"])
    allowed_g = set(b["break_glass"]["groups"]) | set(b["allowed_exclusions"]["groups"])
    allowed_r = set(b["allowed_exclusions"]["roles"])
    extra = (f["eu"] - allowed_u) | (f["eg"] - allowed_g) | (f["er"] - allowed_r)
    if extra:
        out.add("excludes:%s" % ",".join(sorted(extra)))
    return out


def pick(item: str, rows: list[tuple[dict[str, Any], set[str]]], ok_detail: str) -> dict[str, Any]:
    if not rows:
        return {"requirement": item, "status": "missing", "defects": [], "ids": []}
    clean = sorted(f["id"] for f, d in rows if not d)
    if clean:
        return {"requirement": item, "status": "ok", "defects": [], "ids": clean}
    best = sorted(rows, key=lambda r: (len(r[1]), r[0]["id"]))[0]
    return {"requirement": item, "status": "weak", "defects": sorted(best[1]), "ids": [best[0]["id"]]}


def evaluate(b: dict[str, Any], ca: list[dict[str, Any]], comp: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    flats = [flat(p) for p in ca]
    out = []
    for item in b["conditional_access"]:
        if item == "mfa_for_admins":
            rows = []
            for f in flats:
                if not requires(f["controls"], f["op"], {"mfa", "authStrength:mfa"}):
                    continue
                d = common_defects(f, b, need_all_users=False, need_all_apps=True)
                uncovered = [r for r in b["admin_roles"] if not (r in f["ir"] or ("All" in f["iu"] and r not in f["er"]))]
                if uncovered:
                    d.add("roles-not-covered:%s" % ",".join(sorted(uncovered)))
                rows.append((f, d))
            out.append(pick(item, rows, ""))
        elif item == "block_legacy_auth":
            rows = [(f, common_defects(f, b, need_all_users=True, need_all_apps=True)) for f in flats if blocks(f["controls"], f["op"]) and all(t in f["types"] for t in LEGACY)]
            out.append(pick(item, rows, ""))
        elif item == "require_compliant_device":
            rows = [(f, common_defects(f, b, need_all_users=True, need_all_apps=True)) for f in flats if requires(f["controls"], f["op"], {"compliantDevice"})]
            out.append(pick(item, rows, ""))
        elif item == "break_glass_excluded":
            bg = b["break_glass"]
            offenders = []
            for f in flats:
                if f["state"] != "enabled" or not f["controls"]:
                    continue
                reaches = "All" in f["iu"] or (f["iu"] & set(bg["users"])) or (f["ig"] & set(bg["groups"])) or (f["ir"] & set(bg["roles"]))
                excluded = set(bg["users"]) <= f["eu"] and set(bg["groups"]) <= f["eg"]
                if reaches and not excluded:
                    offenders.append(f["id"])
            out.append({"requirement": item, "status": "gap" if offenders else "ok", "defects": [], "ids": sorted(offenders)})
    if comp is not None:
        for platform, settings in sorted(b["intune"].items()):
            item = "intune.%s" % platform
            cands = [p for p in comp if p.get("@odata.type") == "#microsoft.graph.%sCompliancePolicy" % platform]
            if not cands:
                out.append({"requirement": item, "status": "missing", "defects": [], "ids": []})
                continue
            if all(all(p.get(n) is None for n in settings) for p in cands):
                out.append({"requirement": item, "status": "unreadable", "defects": [], "ids": sorted(p["id"] for p in cands)})
                continue
            scored = []
            for p in cands:
                d = set()
                for name, rule in settings.items():
                    v = p.get(name)
                    if v is None:
                        d.add("%s:not-returned" % name)
                    elif isinstance(rule, bool):
                        if not (isinstance(v, bool) and v == rule):
                            d.add("%s:%r" % (name, v))
                    else:
                        bad = isinstance(v, bool) or not isinstance(v, int) or ("min" in rule and v < rule["min"]) or ("max" in rule and v > rule["max"])
                        if bad:
                            d.add("%s:%r" % (name, v))
                scored.append((p, d))
            best = sorted(scored, key=lambda r: (len(r[1]), r[0]["id"]))[0]
            out.append({"requirement": item, "status": "ok" if not best[1] else "weak", "defects": sorted(best[1]), "ids": [best[0]["id"]]})
    return out


# ---------------------------------------------------------------------------------------- Defender for Endpoint


def all_instances(rows: list[dict[str, Any]]) -> list[tuple[str, Any]]:
    """Every (settingDefinitionId, value) of a policy's setting rows, children included, found with an explicit stack instead of recursion. A collection instance gives the value COLLECTION."""
    out: list[tuple[str, Any]] = []
    stack = [r.get("settingInstance") for r in reversed(rows) if isinstance(r, dict)]
    while stack:
        inst = stack.pop()
        if not isinstance(inst, dict):
            continue
        did = inst.get("settingDefinitionId")
        if isinstance(inst.get("choiceSettingValue"), dict):
            out.append((did, inst["choiceSettingValue"].get("value")))
            stack.extend(reversed(inst["choiceSettingValue"].get("children") or []))
        elif isinstance(inst.get("simpleSettingValue"), dict):
            out.append((did, inst["simpleSettingValue"].get("value")))
        elif "choiceSettingCollectionValue" in inst or "simpleSettingCollectionValue" in inst:
            out.append((did, "<collection>"))
            for member in inst.get("choiceSettingCollectionValue") or []:
                stack.extend(reversed((member or {}).get("children") or []))
        else:
            members = list(inst.get("groupSettingCollectionValue") or [])
            if isinstance(inst.get("groupSettingValue"), dict):
                members.append(inst["groupSettingValue"])
            for member in members:
                stack.extend(reversed((member or {}).get("children") or []))
    return [(d, v) for d, v in out if isinstance(d, str)]


def holds(value: Any, want: Any) -> bool:
    if type(want) is bool:
        return type(value) is bool and value == want
    if type(want) is int:
        return type(value) is int and value == want
    return type(value) is str and value == want


def family_of(p: dict[str, Any]) -> Any:
    ref = p.get("templateReference")
    return ref.get("templateFamily") if isinstance(ref, dict) else None


def label(p: dict[str, Any]) -> str:
    return str(p.get("name") or p.get("displayName") or "")


def choose(item: str, rows: list[tuple[dict[str, Any], list[str]]]) -> dict[str, Any]:
    if not rows:
        return {"requirement": item, "status": "missing", "defects": [], "ids": []}
    clean = sorted(p["id"] for p, d in rows if not d)
    if clean:
        return {"requirement": item, "status": "ok", "defects": [], "ids": clean}
    best = sorted(rows, key=lambda r: (len(r[1]), r[0]["id"]))[0]
    return {"requirement": item, "status": "weak", "defects": sorted(best[1]), "ids": [best[0]["id"]]}


def evaluate_defender(section: dict[str, Any], data: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    policies = data.get("policies") or []
    if section.get("edr"):
        out.append(choose("defender.edr", [(p, [] if p.get("isAssigned") is True else ["not-assigned"]) for p in policies if family_of(p) == "endpointSecurityEndpointDetectionAndResponse"]))
    if section.get("antivirus"):
        rows = []
        for p in policies:
            if family_of(p) != "endpointSecurityAntivirus":
                continue
            found = all_instances(p.get("settings") or [])
            defects = [] if p.get("isAssigned") is True else ["not-assigned"]
            for did, want in section["antivirus"].items():
                values = [v for d, v in found if d == did]
                if not values:
                    defects.append("%s:not-set" % did)
                elif len(values) > 1:
                    defects.append("%s:duplicate" % did)
                elif not holds(values[0], want):
                    defects.append("%s:%r" % (did, values[0]))
            rows.append((p, defects))
        out.append(choose("defender.antivirus", rows))
    if section.get("legacy_atp"):
        cands = [c for c in data.get("configurations") or [] if c.get("@odata.type") == "#microsoft.graph.windowsDefenderAdvancedThreatProtectionConfiguration"]
        if not cands:
            out.append({"requirement": "defender.legacy_atp", "status": "missing", "defects": [], "ids": []})
        elif all(c.get(n) is None for c in cands for n in section["legacy_atp"]):
            out.append({"requirement": "defender.legacy_atp", "status": "unreadable", "defects": [], "ids": sorted(c["id"] for c in cands)})
        else:
            rows = []
            for c in cands:
                defects = []
                for name, want in section["legacy_atp"].items():
                    if c.get(name) is None:
                        defects.append("%s:not-returned" % name)
                    elif not (type(c[name]) is bool and c[name] == want):
                        defects.append("%s:%r" % (name, c[name]))
                rows.append((c, defects))
            out.append(choose("defender.legacy_atp", rows))
    return out
