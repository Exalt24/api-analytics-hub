"""The Microsoft Defender for Endpoint checks of the policy baseline: three items read through Microsoft Graph, compared with the `defender` section of the baseline file.

Every rule here is THIS TOOL'S definition of a baseline item; Microsoft's pages state the resources and their fields, not what a good Defender policy is (what they leave unstated is in
docs/vendor-contract/graph-policy/README.md, section "Defender for Endpoint"). Nothing here ran against a Microsoft tenant: it is checked against a stand-in Graph server and a brute force oracle.

THE ITEMS (each one finding per tenant).
    defender.edr         a settings catalog policy whose template family is `endpointSecurityEndpointDetectionAndResponse` (the page: it "facilitates management of the EDR settings and onboard devices
                         to Microsoft Defender for Endpoint") that is assigned (`isAssigned`, read only on the policy resource). Status `ok`, `weak` (it exists but is `not-assigned`) or `missing`.
    defender.antivirus   a settings catalog policy of the template family `endpointSecurityAntivirus` that is assigned and whose settings hold every baseline setting. A setting is named by its
                         `settingDefinitionId` and compared with the value of its setting instance (a choice instance's `choiceSettingValue.value`, a simple instance's `simpleSettingValue.value`,
                         children included): `<id>:not-set` when the policy does not carry it, `<id>:duplicate` when it appears twice, `<id>:<value>` when it holds another value (a boolean, a whole number
                         and a string only equal their own kind). A setting of a collection instance never equals a baseline value. The closest candidate (fewest defects, then lowest id) is named.
                         Status `ok`, `weak` or `missing`.
    defender.legacy_atp  a device configuration profile of type `#microsoft.graph.windowsDefenderAdvancedThreatProtectionConfiguration` whose properties hold the baseline values (`allowSampleSharing`,
                         `enableExpeditedTelemetryReporting`, booleans). A property the answer lacks is `<name>:not-returned`; candidates that carry none of the baseline properties make the item `unreadable` (the
                         saved list example shows only the base fields). Assignment of a device configuration is not checked: the saved list page does not show how it is read.

The functions return plain tuples `(requirement, status, detail, ((policy id, name), ...))` so baseline.py can wrap them in its own Finding.
"""
from __future__ import annotations

from typing import Any, Iterable

__all__ = ["FAMILY_AV", "FAMILY_EDR", "LEGACY_TYPE", "LEGACY_PROPS", "COLLECTION", "flatten_settings", "evaluate_defender"]

FAMILY_AV = "endpointSecurityAntivirus"
FAMILY_EDR = "endpointSecurityEndpointDetectionAndResponse"
LEGACY_TYPE = "#microsoft.graph.windowsDefenderAdvancedThreatProtectionConfiguration"
LEGACY_PROPS = ("allowSampleSharing", "enableExpeditedTelemetryReporting")
COLLECTION = "<collection>"

Row = tuple[str, str, str, tuple[tuple[str, str], ...]]


def _name(policy: dict[str, Any]) -> str:
    return str(policy.get("name") or policy.get("displayName") or "")


def _family(policy: dict[str, Any]) -> Any:
    ref = policy.get("templateReference")
    return ref.get("templateFamily") if isinstance(ref, dict) else None


def flatten_settings(settings: Iterable[dict[str, Any]]) -> dict[str, list[Any]]:
    """Every setting instance of a policy's settings (children included) as setting definition id -> the values found, in order."""
    found: dict[str, list[Any]] = {}

    def walk(instance: Any) -> None:
        if not isinstance(instance, dict):
            return
        did = instance.get("settingDefinitionId")
        choice, simple = instance.get("choiceSettingValue"), instance.get("simpleSettingValue")
        if isinstance(choice, dict):
            if isinstance(did, str):
                found.setdefault(did, []).append(choice.get("value"))
            for child in choice.get("children") or []:
                walk(child)
        elif isinstance(simple, dict):
            if isinstance(did, str):
                found.setdefault(did, []).append(simple.get("value"))
        elif "choiceSettingCollectionValue" in instance or "simpleSettingCollectionValue" in instance:
            if isinstance(did, str):
                found.setdefault(did, []).append(COLLECTION)
            for member in instance.get("choiceSettingCollectionValue") or []:
                for child in (member or {}).get("children") or []:
                    walk(child)
        elif "groupSettingCollectionValue" in instance or "groupSettingValue" in instance:
            members = list(instance.get("groupSettingCollectionValue") or [])
            if isinstance(instance.get("groupSettingValue"), dict):
                members.append(instance["groupSettingValue"])
            for member in members:
                for child in (member or {}).get("children") or []:
                    walk(child)

    for row in settings:
        walk(row.get("settingInstance") if isinstance(row, dict) else None)
    return found


def _same(value: Any, expected: Any) -> bool:
    if isinstance(expected, bool):
        return isinstance(value, bool) and value == expected
    if isinstance(expected, int):
        return isinstance(value, int) and not isinstance(value, bool) and value == expected
    return isinstance(value, str) and value == expected


def _setting_defects(expected: dict[str, Any], flat: dict[str, list[Any]]) -> list[str]:
    out = []
    for did in sorted(expected):
        values = flat.get(did) or []
        if not values:
            out.append("%s:not-set" % did)
        elif len(values) > 1:
            out.append("%s:duplicate" % did)
        elif not _same(values[0], expected[did]):
            out.append("%s:%r" % (did, values[0]))
    return out


def _pick(item: str, rows: list[tuple[dict[str, Any], list[str]]], ok_detail: str) -> Row:
    if not rows:
        return (item, "missing", "no policy does this", ())
    best = min(rows, key=lambda r: (len(r[1]), r[0]["id"]))
    if not best[1]:
        return (item, "ok", ok_detail, tuple((p["id"], _name(p)) for p, d in sorted(rows, key=lambda r: r[0]["id"]) if not d))
    return (item, "weak", "closest policy has: " + "; ".join(best[1]), ((best[0]["id"], _name(best[0])),))


def _assigned_defect(policy: dict[str, Any]) -> list[str]:
    return [] if policy.get("isAssigned") is True else ["not-assigned"]


def check_edr(policies: list[dict[str, Any]]) -> Row:
    rows = [(p, _assigned_defect(p)) for p in policies if _family(p) == FAMILY_EDR]
    return _pick("defender.edr", rows, "an assigned endpoint detection and response policy onboards devices to Defender for Endpoint")


def check_antivirus(expected: dict[str, Any], policies: list[dict[str, Any]]) -> Row:
    rows = []
    for p in policies:
        if _family(p) != FAMILY_AV:
            continue
        rows.append((p, _assigned_defect(p) + _setting_defects(expected, flatten_settings(p.get("settings") or []))))
    return _pick("defender.antivirus", rows, "an assigned antivirus policy holds every baseline setting")


def check_legacy(expected: dict[str, bool], configurations: list[dict[str, Any]]) -> Row:
    item = "defender.legacy_atp"
    candidates = [c for c in configurations if c.get("@odata.type") == LEGACY_TYPE]
    if not candidates:
        return (item, "missing", "no Defender for Endpoint device configuration profile", ())
    if all(all(name not in c or c[name] is None for name in expected) for c in candidates):
        return (item, "unreadable", "the answer carried none of the baseline properties (the list may return only the base fields)", tuple(sorted((c["id"], _name(c)) for c in candidates)))
    rows = []
    for c in candidates:
        defects = []
        for name in sorted(expected):
            if name not in c or c[name] is None:
                defects.append("%s:not-returned" % name)
            elif not (isinstance(c[name], bool) and c[name] == expected[name]):
                defects.append("%s:%r" % (name, c[name]))
        rows.append((c, defects))
    return _pick(item, rows, "a Defender for Endpoint profile holds every baseline property")


def evaluate_defender(defender: dict[str, Any], data: dict[str, Any]) -> list[Row]:
    """`defender` is the baseline's section (edr, antivirus, legacy_atp); `data` holds `policies` (settings catalog policies, each with its `settings`) and `configurations` (device configurations)."""
    out: list[Row] = []
    policies = list(data.get("policies") or [])
    if defender.get("edr"):
        out.append(check_edr(policies))
    if defender.get("antivirus"):
        out.append(check_antivirus(defender["antivirus"], policies))
    if defender.get("legacy_atp"):
        out.append(check_legacy(defender["legacy_atp"], list(data.get("configurations") or [])))
    return out
