# LIFESPAN: permanent
"""Builders for Conditional Access and Intune policy objects in the shape Graph documents, and a seeded random world generator for the policy baseline tests."""
from __future__ import annotations

import random
from typing import Any

ROLE_GLOBAL, ROLE_SECURITY, ROLE_OTHER = "62e90394-69f5-4237-9190-012177145e10", "194ae4cb-b126-40b2-bd5b-6091b380977d", "f28a1f50-f6e7-4571-818b-6a12f2af6b6c"
BG_USER, BG_GROUP = "c0ffee00-0000-0000-0000-000000000001", "eedad040-3722-4bcb-bde5-bc7c857f4983"
OTHER_USER, OTHER_GROUP = "d00d0000-0000-0000-0000-000000000002", "9e9e0000-0000-0000-0000-000000000003"
CONTROLS = ("block", "mfa", "compliantDevice", "domainJoinedDevice", "approvedApplication", "compliantApplication", "passwordChange")
CLIENT_TYPES = ("all", "browser", "mobileAppsAndDesktopClients", "exchangeActiveSync", "easSupported", "other")
STATES = ("enabled", "disabled", "enabledForReportingButNotEnforced")


def ca_policy(pid: str, name: str = "policy", state: str = "enabled", *, include_users=("All",), exclude_users=(), include_groups=(), exclude_groups=(), include_roles=(),
              exclude_roles=(), include_apps=("All",), exclude_apps=(), client_app_types=("all",), controls=None, operator="OR", strength: str | None = None) -> dict[str, Any]:
    grant: dict[str, Any] | None = None
    if controls is not None or strength is not None:
        grant = {"operator": operator, "builtInControls": list(controls or []), "customAuthenticationFactors": [], "termsOfUse": [],
                 "authenticationStrength": None if strength is None else {"id": "00000000-0000-0000-0000-000000000002", "displayName": "Multifactor authentication", "policyType": "builtIn",
                                                                           "requirementsSatisfied": strength}}
    return {"id": pid, "templateId": None, "displayName": name, "createdDateTime": "2026-01-02T03:04:05Z", "modifiedDateTime": "2026-02-03T04:05:06Z", "state": state, "sessionControls": None,
            "conditions": {"userRiskLevels": [], "signInRiskLevels": [], "clientAppTypes": list(client_app_types), "platforms": None, "locations": None, "devices": None,
                           "applications": {"includeApplications": list(include_apps), "excludeApplications": list(exclude_apps), "includeUserActions": [], "includeAuthenticationContextClassReferences": [], "applicationFilter": None},
                           "users": {"includeUsers": list(include_users), "excludeUsers": list(exclude_users), "includeGroups": list(include_groups), "excludeGroups": list(exclude_groups),
                                     "includeRoles": list(include_roles), "excludeRoles": list(exclude_roles), "includeGuestsOrExternalUsers": None, "excludeGuestsOrExternalUsers": None}},
            "grantControls": grant}


def compliance_policy(pid: str, platform: str = "windows10", name: str = "compliance", **settings: Any) -> dict[str, Any]:
    return {"@odata.type": "#microsoft.graph.%sCompliancePolicy" % platform, "id": pid, "createdDateTime": "2026-01-01T00:02:43Z", "description": "d", "lastModifiedDateTime": "2026-01-01T00:00:35Z",
            "displayName": name, "version": 1, **settings}


BASELINE_DICT: dict[str, Any] = {
    "version": 1,
    "break_glass": {"users": [BG_USER], "groups": [BG_GROUP], "roles": [ROLE_GLOBAL]},
    "admin_roles": [ROLE_GLOBAL, ROLE_SECURITY],
    "allowed_exclusions": {"users": [], "groups": [], "roles": []},
    "conditional_access": ["mfa_for_admins", "block_legacy_auth", "require_compliant_device", "break_glass_excluded"],
    "intune": {"windows10": {"passwordRequired": True, "bitLockerEnabled": True, "passwordMinimumLength": {"min": 8}, "passwordMinutesOfInactivityBeforeLock": {"max": 15}}},
}


def good_world() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """A tenant that meets BASELINE_DICT in every item."""
    ca = [
        ca_policy("a-mfa", "CA001 MFA for admins", include_users=(), include_roles=(ROLE_GLOBAL, ROLE_SECURITY), exclude_groups=(BG_GROUP,), exclude_users=(BG_USER,), controls=["mfa"]),
        ca_policy("b-legacy", "CA002 block legacy", client_app_types=("exchangeActiveSync", "other"), exclude_groups=(BG_GROUP,), exclude_users=(BG_USER,), controls=["block"]),
        ca_policy("c-device", "CA003 compliant device", exclude_groups=(BG_GROUP,), exclude_users=(BG_USER,), controls=["compliantDevice"]),
    ]
    compliance = [compliance_policy("w-1", passwordRequired=True, bitLockerEnabled=True, passwordMinimumLength=12, passwordMinutesOfInactivityBeforeLock=10)]
    return ca, compliance


# ---------------------------------------------------------------------------------------- seeded random worlds


def _subset(rng: random.Random, pool, p: float = 0.4) -> list:
    return [x for x in pool if rng.random() < p]


def random_ca_policy(rng: random.Random, index: int) -> dict[str, Any]:
    users_pool = [BG_USER, OTHER_USER]
    groups_pool = [BG_GROUP, OTHER_GROUP]
    roles_pool = [ROLE_GLOBAL, ROLE_SECURITY, ROLE_OTHER]
    include_users = ["All"] if rng.random() < 0.5 else _subset(rng, users_pool)
    controls = _subset(rng, CONTROLS, 0.3) if rng.random() < 0.85 else None
    strength = rng.choice([None, None, "mfa", "none"])
    return ca_policy(
        "p-%03d-%04x" % (index, rng.randrange(65536)), "policy %d" % index, rng.choice(STATES), include_users=include_users, exclude_users=_subset(rng, users_pool, 0.35),
        include_groups=_subset(rng, groups_pool, 0.25), exclude_groups=_subset(rng, groups_pool, 0.4), include_roles=_subset(rng, roles_pool, 0.35), exclude_roles=_subset(rng, roles_pool, 0.15),
        include_apps=["All"] if rng.random() < 0.7 else ["app-1"], exclude_apps=_subset(rng, ["app-2"], 0.15),
        client_app_types=_subset(rng, CLIENT_TYPES, 0.5) or ["all"], controls=controls, operator=rng.choice(["AND", "OR"]), strength=strength)


def random_compliance_policy(rng: random.Random, index: int) -> dict[str, Any]:
    settings: dict[str, Any] = {}
    if rng.random() < 0.12:  # only the base fields, as the saved list page's example shows
        return compliance_policy("c-%03d-%04x" % (index, rng.randrange(65536)), "windows10", "compliance %d" % index)
    for name in ("passwordRequired", "bitLockerEnabled", "secureBootEnabled"):
        if rng.random() < 0.8:
            settings[name] = rng.random() < 0.6
    if rng.random() < 0.8:
        settings["passwordMinimumLength"] = rng.choice([4, 6, 8, 12])
    if rng.random() < 0.7:
        settings["passwordMinutesOfInactivityBeforeLock"] = rng.choice([5, 15, 30, 60])
    if rng.random() < 0.1:
        settings["passwordMinimumLength"] = None
    platform = rng.choice(["windows10", "windows10", "android", "iOS"])
    return compliance_policy("c-%03d-%04x" % (index, rng.randrange(65536)), platform, "compliance %d" % index, **settings)


def random_world(seed: int) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]] | None]:
    """(baseline dict, CA policies, Intune policies or None) all from one seed."""
    rng = random.Random(seed)
    baseline = {
        "version": 1,
        "break_glass": {"users": _subset(rng, [BG_USER], 0.9), "groups": _subset(rng, [BG_GROUP], 0.7), "roles": _subset(rng, [ROLE_GLOBAL], 0.8)},
        "admin_roles": _subset(rng, [ROLE_GLOBAL, ROLE_SECURITY, ROLE_OTHER], 0.6) or [ROLE_GLOBAL],
        "allowed_exclusions": {"users": _subset(rng, [OTHER_USER], 0.2), "groups": _subset(rng, [OTHER_GROUP], 0.2), "roles": _subset(rng, [ROLE_OTHER], 0.1)},
        "conditional_access": [i for i in ("mfa_for_admins", "block_legacy_auth", "require_compliant_device", "break_glass_excluded") if rng.random() < 0.8] or ["break_glass_excluded"],
        "intune": {"windows10": {"passwordRequired": True, "bitLockerEnabled": rng.random() < 0.5, "passwordMinimumLength": {"min": rng.choice([6, 8])},
                                 "passwordMinutesOfInactivityBeforeLock": {"max": rng.choice([15, 30])}}} if rng.random() < 0.8 else {},
    }
    if "break_glass_excluded" in baseline["conditional_access"] and not (baseline["break_glass"]["users"] or baseline["break_glass"]["groups"]):
        baseline["break_glass"]["users"] = [BG_USER]
    ca = [random_ca_policy(rng, i) for i in range(rng.randrange(0, 13))]
    # plant a few near misses so most worlds hold candidates with a defect
    if rng.random() < 0.7:
        ca.append(ca_policy("m-%04x" % rng.randrange(65536), "mfa", rng.choice(STATES), include_users=("All",), exclude_users=_subset(rng, [BG_USER, OTHER_USER], 0.5),
                            exclude_groups=_subset(rng, [BG_GROUP], 0.5), include_apps=["All"], controls=["mfa"] + _subset(rng, ["compliantDevice"], 0.3), operator=rng.choice(["AND", "OR"])))
    if rng.random() < 0.7:
        ca.append(ca_policy("l-%04x" % rng.randrange(65536), "legacy", rng.choice(STATES), client_app_types=("exchangeActiveSync", "other"), exclude_groups=_subset(rng, [BG_GROUP], 0.5),
                            controls=["block"] + _subset(rng, ["mfa"], 0.2), operator=rng.choice(["AND", "OR"])))
    rng.shuffle(ca)
    comp = None if rng.random() < 0.1 else [random_compliance_policy(rng, i) for i in range(rng.randrange(0, 6))]
    return baseline, ca, comp


# ---------------------------------------------------------------------------------------- Defender for Endpoint (settings catalog policies and device configuration profiles)

AV_FAMILY, EDR_FAMILY, OTHER_FAMILY = "endpointSecurityAntivirus", "endpointSecurityEndpointDetectionAndResponse", "endpointSecurityFirewall"
LEGACY_ATP = "#microsoft.graph.windowsDefenderAdvancedThreatProtectionConfiguration"
SET_RT = "device_vendor_msft_policy_config_defender_allowrealtimemonitoring"
SET_BEH = "device_vendor_msft_policy_config_defender_allowbehaviormonitoring"
SET_CLOUD = "device_vendor_msft_policy_config_defender_allowcloudprotection"
SET_TIMEOUT = "device_vendor_msft_policy_config_defender_cloudextendedtimeout"
SET_PUA = "device_vendor_msft_policy_config_defender_puaprotection"
DEFENDER_SECTION = {"edr": True, "antivirus": {SET_RT: SET_RT + "_1", SET_BEH: SET_BEH + "_1", SET_CLOUD: SET_CLOUD + "_1", SET_TIMEOUT: 50, SET_PUA: SET_PUA + "_1"},
                    "legacy_atp": {"allowSampleSharing": True, "enableExpeditedTelemetryReporting": True}}


def choice_row(row_id: str, did: str, value: str, children=()) -> dict[str, Any]:
    return {"id": row_id, "settingInstance": {"@odata.type": "#microsoft.graph.deviceManagementConfigurationChoiceSettingInstance", "settingDefinitionId": did,
                                              "choiceSettingValue": {"@odata.type": "#microsoft.graph.deviceManagementConfigurationChoiceSettingValue", "value": value, "children": list(children)}}}


def simple_row(row_id: str, did: str, value: Any) -> dict[str, Any]:
    return {"id": row_id, "settingInstance": {"@odata.type": "#microsoft.graph.deviceManagementConfigurationSimpleSettingInstance", "settingDefinitionId": did,
                                              "simpleSettingValue": {"@odata.type": "#microsoft.graph.deviceManagementConfigurationIntegerSettingValue", "value": value}}}


def collection_row(row_id: str, did: str, values=("a", "b")) -> dict[str, Any]:
    return {"id": row_id, "settingInstance": {"@odata.type": "#microsoft.graph.deviceManagementConfigurationSimpleSettingCollectionInstance", "settingDefinitionId": did,
                                              "simpleSettingCollectionValue": [{"value": v} for v in values]}}


def catalog_policy(pid: str, family: str = AV_FAMILY, *, assigned: Any = True, name: str = "policy") -> dict[str, Any]:
    return {"id": pid, "name": name, "description": "", "platforms": "windows10", "technologies": "mdm,microsoftSense", "settingCount": 1, "isAssigned": assigned,
            "createdDateTime": "2026-01-01T00:00:00Z", "lastModifiedDateTime": "2026-01-02T00:00:00Z", "templateReference": {"templateId": "t-" + family, "templateFamily": family, "templateDisplayName": family}}


def good_av_rows() -> list[dict[str, Any]]:
    """Settings that meet DEFENDER_SECTION['antivirus'], one of them nested as a child of another (the settings catalog nests dependent settings)."""
    return [choice_row("r1", SET_RT, SET_RT + "_1", children=[choice_row("c1", SET_BEH, SET_BEH + "_1")["settingInstance"]]), choice_row("r2", SET_CLOUD, SET_CLOUD + "_1"),
            simple_row("r3", SET_TIMEOUT, 50), choice_row("r4", SET_PUA, SET_PUA + "_1")]


def legacy_atp(pid: str, name: str = "MDE onboarding", **props: Any) -> dict[str, Any]:
    return {"@odata.type": LEGACY_ATP, "id": pid, "displayName": name, "version": 1, "createdDateTime": "2026-01-01T00:00:00Z", **props}


def defender_good_world() -> dict[str, Any]:
    av = catalog_policy("av-1", AV_FAMILY, name="AV baseline")
    av["settings"] = good_av_rows()
    return {"policies": [av, catalog_policy("edr-1", EDR_FAMILY, name="MDE onboarding EDR")], "configurations": [legacy_atp("atp-1", allowSampleSharing=True, enableExpeditedTelemetryReporting=True)]}


def random_defender_world(seed: int) -> tuple[dict[str, Any], dict[str, Any]]:
    """(the baseline's defender section, the data) from one seed: near misses of every kind the three items report."""
    rng = random.Random(seed)
    section: dict[str, Any] = {}
    if rng.random() < 0.7:
        section["edr"] = True
    if rng.random() < 0.8:
        pool = {SET_RT: SET_RT + "_1", SET_BEH: SET_BEH + "_1", SET_CLOUD: SET_CLOUD + "_1", SET_TIMEOUT: 50, SET_PUA: SET_PUA + "_1", "flag_setting": True}
        section["antivirus"] = {k: v for k, v in pool.items() if rng.random() < 0.55} or {SET_RT: SET_RT + "_1"}
    if rng.random() < 0.7:
        section["legacy_atp"] = {k: rng.random() < 0.8 for k in ("allowSampleSharing", "enableExpeditedTelemetryReporting") if rng.random() < 0.7} or {"allowSampleSharing": True}
    if not section:
        section["edr"] = True
    wanted = section.get("antivirus", {})
    policies = []
    for i in range(rng.randrange(0, 6)):
        family = rng.choice([AV_FAMILY, AV_FAMILY, EDR_FAMILY, OTHER_FAMILY, None])
        p = catalog_policy("c-%02d-%04x" % (i, rng.randrange(65536)), family or "none", assigned=rng.choice([True, True, False, None]), name="catalog %d" % i)
        if family is None:
            p["templateReference"] = None if rng.random() < 0.5 else {"templateId": "x"}
        rows = []
        for n, (did, want) in enumerate(sorted(wanted.items())):
            roll = rng.random()
            if roll < 0.55:
                value = want
            elif roll < 0.7:
                continue                                                   # the policy does not carry the setting
            else:
                value = rng.choice([want if isinstance(want, bool) else str(want), "other", 7, True, None, 1 if want is True else want])
            kind = rng.random()
            if kind < 0.1:
                rows.append(collection_row("r%d" % n, did))
            elif kind < 0.45 and isinstance(want, str):
                rows.append(choice_row("r%d" % n, did, value))
            else:
                rows.append(simple_row("r%d" % n, did, value))
            if rng.random() < 0.08:
                rows.append(simple_row("d%d" % n, did, want))              # the same setting twice
        holders = [r for r in rows if "choiceSettingValue" in r["settingInstance"]]
        if len(rows) > 1 and holders and rng.random() < 0.4:
            nested = next(r for r in reversed(rows) if r is not holders[0])
            rows.remove(nested)
            holders[0]["settingInstance"]["choiceSettingValue"]["children"] = list(holders[0]["settingInstance"]["choiceSettingValue"].get("children") or []) + [nested["settingInstance"]]
        p["settings"] = rows
        policies.append(p)
    configs = []
    for i in range(rng.randrange(0, 4)):
        kind = rng.choice([LEGACY_ATP, LEGACY_ATP, "#microsoft.graph.windows10GeneralConfiguration"])
        c = {"@odata.type": kind, "id": "k-%02d-%04x" % (i, rng.randrange(65536)), "displayName": "config %d" % i, "version": 1}
        if rng.random() < 0.85:
            for name in ("allowSampleSharing", "enableExpeditedTelemetryReporting"):
                if rng.random() < 0.8:
                    c[name] = rng.choice([True, True, False, "true", 1, None])
        configs.append(c)
    rng.shuffle(policies)
    return section, {"policies": policies, "configurations": configs}
