# LIFESPAN: permanent (the brute force oracle for the inventory drift function the Pester tests of msp-powershell/ are checked against)
"""A second implementation of Compare-MspInventory, Compare-MspInventory -Fix and Undo-MspInventoryFix, for the Pester tests to compare them with.

It reads the SAME mapping file as the module (msp-powershell/MspAutomation/data/inventory_mapping.json) and shares no code with it or with the stand-ins. It matches a device to a configuration by
scanning every configuration for the uid (the module indexes nothing), compares every mapped field one at a time, and holds its own model of what the ConnectWise stand-in accepts for a create and a
patch, so that a fix that the stand-in would refuse is predicted as a failed fix.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

DATA = Path(__file__).resolve().parents[1] / "msp-powershell" / "MspAutomation" / "data"


def load_mapping(world: dict) -> dict:
    return world.get("mapping") or json.loads((DATA / "inventory_mapping.json").read_text(encoding="utf-8"))


def ci_get(table: dict, key: str, default=None):
    for k, v in table.items():
        if k.lower() == key.lower():
            return v
    return default


def desired(field: dict, device: dict) -> Any:
    raw = str(device.get(field["ninja"]) or "")
    value: Any = raw
    if "values" in field:
        value = field.get("default", "")
        if raw:
            for key, mapped in field["values"].items():
                if key.lower() == raw.lower():
                    value = mapped
                    break
    if field["cw"] == "activeFlag":
        return bool(value)
    text = str(value).strip()
    if "maxLength" in field and len(text) > field["maxLength"]:
        text = text[: field["maxLength"]]
    return text


def same(want: Any, actual: Any) -> bool:
    if isinstance(want, bool):
        return isinstance(actual, bool) and actual == want
    return str(want) == ("" if actual is None else str(actual))


def differences(mapping: dict, device: dict, config: dict, company_id: int) -> list[dict]:
    out = []
    for f in mapping["fields"]:
        want = desired(f, device)
        actual = config.get(f["cw"])
        if not same(want, actual):
            out.append({"field": f["cw"], "ninja": want, "connectwise": actual, "fixable": True})
    if config.get("company") != company_id:
        out.append({"field": "company", "ninja": company_id, "connectwise": config.get("company"), "fixable": False})
    return out


def compare(world: dict) -> dict:
    mapping = load_mapping(world)
    devices = sorted(world["devices"], key=lambda d: d["id"])
    org_filter = world.get("orgFilter")
    if org_filter:
        devices = [d for d in devices if d["org"] in org_filter]
    configs = [dict(c) for c in sorted(world["configs"], key=lambda c: c["id"])]
    for c in configs:
        c["activeFlag"] = c.pop("active", True)          # the world spells it `active`; ConnectWise (and the mapping) call it activeFlag
    companies = mapping["companies"]
    judged = [c["id"] for org, c in companies.items() if not org_filter or int(org) in org_filter]
    claimed: set[int] = set()
    rows: list[dict] = []
    others: list[dict] = []

    def row(client, org, kind, reason, device=None, config=None) -> dict:
        return {"client": client, "org": org, "kind": kind, "reason": reason, "deviceId": device["id"] if device else None, "configurationId": config["id"] if config else None, "fields": [],
                "softwareMissing": [], "softwareForbidden": [], "fixAction": "None", "fixVerified": None, "before": {}, "device": device, "config": config}

    for d in devices:
        org = str(d["org"])
        company = companies.get(org)
        if company is None:
            rows.append(row("org " + org, org, "Unmapped", "no-company-mapping", d))
            continue
        uid = d.get("uid") or ""
        matching = [c for c in configs if uid and (c.get("deviceIdentifier") or "") == uid]
        if not matching:
            r = row(company["name"], org, "Missing", "no-configuration", d)
            r["fields"] = [{"field": f["cw"], "ninja": desired(f, d), "connectwise": None, "fixable": True} for f in mapping["fields"]]
        else:
            first = matching[0]
            claimed.add(first["id"])
            diff = differences(mapping, d, first, company["id"])
            r = row(company["name"], org, "Mismatch" if diff else "Ok", "fields-differ" if diff else "", d, first)
            r["fields"] = diff
            for later in matching[1:]:
                claimed.add(later["id"])
                others.append(row(company["name"], org, "Duplicate", "duplicate-identifier", None, later))
        if world.get("includeSoftware"):
            installed = [s.lower() for s in world.get("software", {}).get(str(d["id"]), [])]
            required = ci_get(mapping["software"]["required"], d.get("nodeClass") or "", []) or []
            r["softwareMissing"] = [s for s in required if s.lower() not in installed]
            r["softwareForbidden"] = [s for s in mapping["software"]["forbidden"] if s.lower() in installed]
        rows.append(r)
    for c in configs:
        if c["id"] in claimed:
            continue
        if c.get("typeId") not in mapping["managedConfigurationTypeIds"] or c.get("company") not in judged:
            continue
        ident = c.get("deviceIdentifier") or ""
        others.append(row("Company %d" % c["company"], "", "Extra", "unknown-device" if ident else "no-device-identifier", None, c))
    ordered = rows + sorted(others, key=lambda r: r["configurationId"])

    state = {c["id"]: dict(c) for c in configs}
    next_id = max([c["id"] for c in configs] + [2000]) + 1

    if world.get("fix"):
        for r in ordered:
            if r["kind"] not in ("Missing", "Mismatch"):
                continue
            d = r["device"]
            company_id = companies[r["org"]]["id"]
            fixable = [f for f in r["fields"] if f["fixable"]]
            if r["kind"] == "Mismatch" and not fixable:
                r["fixAction"] = "NotFixable"
                continue
            if r["kind"] == "Missing":
                by_field = {f["field"]: f["ninja"] for f in r["fields"]}
                name = str(by_field.get("name", ""))
                if not (1 <= len(name) <= 100) or not name.strip():
                    r["fixAction"] = "Failed"
                    continue
                type_id = ci_get(mapping["configurationTypes"], d.get("nodeClass") or "", mapping["configurationTypes"]["default"])
                cfg = {"id": next_id, "name": name, "company": company_id, "deviceIdentifier": d["uid"], "typeId": type_id, "activeFlag": by_field.get("activeFlag", True)}
                if "osType" in by_field:
                    cfg["osType"] = by_field["osType"]
                state[next_id] = cfg
                r["configurationId"] = next_id
                r["fixAction"] = "Created"
                next_id += 1
            else:
                cfg = state[r["configurationId"]]
                patch = {}
                bad = False
                for f in fixable:
                    r["before"][f["field"]] = f["connectwise"]
                    if f["field"] == "name" and not str(f["ninja"]).strip():
                        bad = True
                    patch[f["field"]] = f["ninja"]
                if bad:
                    r["fixAction"] = "Failed"
                    continue
                cfg.update(patch)
                r["fixAction"] = "Updated"
            cfg = state[r["configurationId"]]
            left = [x for x in differences(mapping, d, cfg, company_id) if x["fixable"]]
            r["fixVerified"] = not left and (cfg.get("deviceIdentifier") or "") == d["uid"]

    undone = None
    if world.get("undo"):
        undone = []
        for r in ordered:
            if r["fixAction"] not in ("Created", "Updated"):
                continue
            cfg = state[r["configurationId"]]
            if r["fixAction"] == "Created":
                cfg["activeFlag"] = False
                undone.append({"configurationId": r["configurationId"], "action": "Deactivated", "restored": cfg["activeFlag"] is False})
            else:
                for field, old in r["before"].items():
                    cfg[field] = ("" if old is None else old) if field != "activeFlag" else bool(old)
                ok = all(same(("" if old is None else old) if field != "activeFlag" else bool(old), cfg.get(field)) for field, old in r["before"].items())
                undone.append({"configurationId": r["configurationId"], "action": "Restored", "restored": ok})
    for r in ordered:
        r.pop("device", None)
        r.pop("config", None)

    def line(c: dict) -> str:
        return "|".join(str(x) for x in (c.get("name"), c.get("company"), c.get("deviceIdentifier") or "", c.get("osType") or "", c.get("activeFlag"), c.get("typeId")))
    final = sorted(line(c) for c in state.values())
    return {"rows": ordered, "final": final, "undone": undone}
