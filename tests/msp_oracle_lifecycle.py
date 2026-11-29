# LIFESPAN: permanent (the brute force oracle for the user onboarding and offboarding the Pester tests of msp-powershell/ are checked against)
"""A second implementation of what Invoke-MspUserOnboarding, Invoke-MspUserOffboarding and their undo functions must do, for the Pester tests to compare them with.

It reads the SAME rules file as the module (msp-powershell/MspAutomation/data/onboarding_rules.json) and shares no code with it or with the stand-in server (tests/graph_users_fake.py): it holds its
own model of a tenant (users, groups, subscriptions and the group licence inheritance the saved Microsoft pages describe) and replays the documented steps over it. The model encodes the stand-in's
contract on purpose (what a write refuses, that a group's licences reach a member at once), because that is what the module is tested against; a disagreement is a real difference in behaviour.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

DATA = Path(__file__).resolve().parents[1] / "msp-powershell" / "MspAutomation" / "data"


def load_rules() -> dict:
    return json.loads((DATA / "onboarding_rules.json").read_text(encoding="utf-8"))


class Tenant:
    def __init__(self, spec: dict[str, Any]):
        self.domains = [d.lower() for d in spec.get("domains", ["acme.example"])]
        self.skus = {s["skuId"]: {"part": s["partNumber"], "enabled": int(s.get("enabled", 10)), "applies": s.get("appliesTo", "User"), "status": s.get("capabilityStatus", "Enabled"),
                                  "mailbox": bool(s.get("grantsMailbox", False))} for s in spec.get("skus", [])}
        self.groups = {g["id"]: {"name": g.get("name", g["id"]), "dynamic": bool(g.get("dynamic", False)), "licenses": list(g.get("licenses", [])), "members": set(g.get("members", []))}
                       for g in spec.get("groups", [])}
        self.users: dict[str, dict[str, Any]] = {}
        for u in spec.get("users", []):
            self.users[u["id"]] = {"id": u["id"], "upn": u["upn"], "enabled": bool(u.get("enabled", True)), "location": u.get("usageLocation"),
                                   "direct": [x["skuId"] for x in u.get("licenses", [])], "plans": {x["skuId"]: list(x.get("disabledPlans", [])) for x in u.get("licenses", [])},
                                   "manager": u.get("manager"), "sessions": u.get("sessionsValidFrom", "2026-01-01T00:00:00Z"), "reads": 0}
        self.delay = int(spec.get("mailboxDelay", 0))
        self.created = 0
        self.tick = 0

    def find(self, key: str) -> dict[str, Any] | None:
        if key in self.users:
            return self.users[key]
        for u in self.users.values():
            if u["upn"].lower() == key.lower():
                return u
        return None

    def inherited(self, uid: str) -> dict[str, str]:
        out: dict[str, str] = {}
        for gid, g in self.groups.items():
            if uid in g["members"]:
                for sku in g["licenses"]:
                    out.setdefault(sku, gid)
        return out

    def effective(self, u: dict[str, Any]) -> list[str]:
        inherited = [s for s in self.inherited(u["id"]) if s not in u["direct"]]
        return list(u["direct"]) + inherited

    def consumed(self, sku: str) -> int:
        return sum(1 for u in self.users.values() if sku in self.effective(u))

    def groups_of(self, uid: str) -> list[str]:
        return [gid for gid, g in self.groups.items() if uid in g["members"]]

    def mailbox_readable(self, u: dict[str, Any]) -> bool:
        has = any(self.skus.get(s, {}).get("mailbox") for s in self.effective(u))
        reads = u["reads"]
        u["reads"] = reads + 1
        return has and reads >= self.delay

    def state(self) -> dict[str, Any]:
        return {"users": {u["upn"].lower(): {"enabled": u["enabled"], "direct": sorted(u["direct"]), "effective": sorted(self.effective(u)), "groups": sorted(self.groups_of(u["id"])),
                                              "manager": u["manager"], "location": u["location"]} for u in self.users.values()},
                "consumed": {s: self.consumed(s) for s in sorted(self.skus)}}


def _free(t: Tenant, sku: str) -> int:
    return t.skus[sku]["enabled"] - t.consumed(sku)


def _facts_status(facts: list[list[str]]) -> bool:
    return all(f[1] == "Verified" for f in facts)


def _outcome(steps: list[list[str]], facts: list[list[str]], not_done: int) -> str:
    if any(s[1] == "Failed" for s in steps):
        return "Failed"
    if not _facts_status(facts) or not_done:
        return "Incomplete"
    return "Complete"


def _reason(steps: list[list[str]], facts: list[list[str]], outcome: str, dynamic_only: bool = False) -> str:
    failed = next((s for s in steps if s[1] == "Failed"), None)
    if failed:
        return "step:" + failed[0]
    if outcome == "Complete":
        return "verified"
    bad = [f[0] for f in facts if f[1] != "Verified"]
    if dynamic_only and not bad:
        return "dynamic-membership"
    return "facts:" + ",".join(bad)


def _verify(t: Tenant, uid: str, attempts: int, build) -> tuple[list[list[str]], int]:
    facts: list[list[str]] = []
    made = 0
    for i in range(1, attempts + 1):
        made = i
        facts = build(t.users[uid])
        if _facts_status(facts):
            break
    return facts, made


def undo_onboarding(t: Tenant, rules: dict, uid: str | None, changes: list[dict]) -> dict:
    users = [c for c in changes if c["kind"] == "user"]
    if not uid or not users:
        return {"outcome": "Refused", "reason": "nothing-to-undo", "steps": [], "facts": [], "checks": 0}
    groups = [c["id"] for c in changes if c["kind"] == "group"][::-1]
    skus = [s for c in changes if c["kind"] == "licenses" for s in c["skus"]]
    plan = ["remove-group:" + g for g in groups] + (["remove-licenses"] if skus else []) + ["block-sign-in"]
    steps: list[list[str]] = []
    user = t.users[uid]
    stopped = False
    for name in plan:
        if stopped:
            steps.append([name, "NotRun"])
            continue
        status = "Done"
        if name.startswith("remove-group:"):
            gid = name.split(":", 1)[1]
            g = t.groups.get(gid)
            if g is None:
                status = "Failed"
            elif g["dynamic"] or uid not in g["members"]:
                status = "Failed"
            else:
                g["members"].discard(uid)
        elif name == "remove-licenses":
            if any(s not in user["direct"] for s in skus):
                status = "Failed"
            else:
                user["direct"] = [s for s in user["direct"] if s not in skus]
        else:
            user["enabled"] = False
        steps.append([name, status])
        stopped = status == "Failed"
    facts, checks = [], 0
    if not stopped:
        def build(u):
            out = [["group-removed:" + g, "Verified" if g not in t.groups_of(u["id"]) else "Mismatch"] for g in groups]
            out += [["licence-removed:" + s, "Verified" if s not in u["direct"] else "Mismatch"] for s in skus]
            out.append(["account-blocked", "Verified" if u["enabled"] is False else "Mismatch"])
            return out
        facts, checks = _verify(t, uid, rules["verifyAttempts"], build)
    outcome = _outcome(steps, facts, 0)
    return {"outcome": outcome, "reason": _reason(steps, facts, outcome), "steps": steps, "facts": facts, "checks": checks}


def onboard(world: dict) -> dict:
    rules = load_rules()
    t = Tenant(world["tenant"])
    req = world["request"]
    upn = req["upn"]

    def refuse(why: str) -> dict:
        return {"outcome": "Refused", "reason": why, "steps": [], "facts": [], "final": t.state(), "rolledBack": None, "checks": 0}

    role = rules["roles"].get(req["role"])
    if role is None:
        # a role name is matched without regard to case, as a PowerShell property lookup is
        role = next((v for k, v in rules["roles"].items() if k.lower() == req["role"].lower()), None)
    if role is None:
        return refuse("unknown-role")
    location = req.get("usageLocation") or rules["defaultUsageLocation"]
    if not (len(location) == 2 and location.isalpha()):
        return refuse("bad-usage-location")
    location = location.upper()
    if t.find(upn) is not None:
        return refuse("already-exists")
    manager_id = None
    if req.get("manager"):
        manager = t.find(req["manager"])
        if manager is None:
            return refuse("manager-not-found")
        manager_id = manager["id"]
    wanted = role["licenses"]
    sku_ids: list[str] = []
    for part in wanted:
        match = next((sid for sid, s in t.skus.items() if s["part"].lower() == part.lower() and s["applies"] == "User" and s["status"] == "Enabled"), None)
        if match is None:
            return refuse("unknown-sku:" + part)
        if _free(t, match) < 1:
            return refuse("no-free-licence:" + part)
        sku_ids.append(match)
    group_ids = [g["id"] for g in role["groups"]]
    plan = ["create-user"] + (["assign-licenses"] if sku_ids else []) + ["add-group:" + g for g in group_ids] + (["set-manager"] if manager_id else [])

    steps: list[list[str]] = []
    changes: list[dict] = []
    uid = None
    stopped = False
    for name in plan:
        if stopped:
            steps.append([name, "NotRun"])
            continue
        status = "Done"
        if name == "create-user":
            if upn.rsplit("@", 1)[1].lower() not in t.domains:
                status = "Failed"
            else:
                uid = "new-%d" % (t.created + 1)
                t.created += 1
                t.users[uid] = {"id": uid, "upn": upn, "enabled": True, "location": location, "direct": [], "plans": {}, "manager": None, "sessions": "now", "reads": 0}
                changes.append({"kind": "user", "id": uid, "skus": []})
        elif name == "assign-licenses":
            user = t.users[uid]
            ok = True
            for sku in sku_ids:
                if sku in user["direct"] or t.consumed(sku) + 1 > t.skus[sku]["enabled"]:
                    ok = False
            if not ok:
                status = "Failed"
            else:
                user["direct"] += sku_ids
                changes.append({"kind": "licenses", "id": uid, "skus": list(sku_ids)})
        elif name.startswith("add-group:"):
            gid = name.split(":", 1)[1]
            g = t.groups.get(gid)
            if g is None or g["dynamic"] or uid in g["members"]:
                status = "Failed"
            else:
                g["members"].add(uid)
                changes.append({"kind": "group", "id": gid, "skus": []})
        else:
            t.users[uid]["manager"] = manager_id
            changes.append({"kind": "manager", "id": manager_id, "skus": []})
        steps.append([name, status])
        stopped = status == "Failed"

    facts: list[list[str]] = []
    checks = 0
    failed = any(s[1] == "Failed" for s in steps)
    if uid and not failed:
        def build(u):
            def f(name, ok):
                return [name, "Verified" if ok else "Mismatch"]
            out = [f("user-exists", True), f("account-enabled", u["enabled"] is True), f("usage-location", (u["location"] or "").upper() == location)]
            eff = t.effective(u)
            for part, sid in zip(wanted, sku_ids):
                out.append(f("licence:" + part, sid in eff))
            members = t.groups_of(u["id"])
            for g in group_ids:
                out.append(f("group:" + g, g in members))
            if manager_id:
                out.append(f("manager", u["manager"] == manager_id))
            if role["mailbox"]:
                out.append(f("mailbox", t.mailbox_readable(u)))
            return out
        facts, checks = _verify(t, uid, rules["verifyAttempts"], build)
    outcome = _outcome(steps, facts, 0)
    rolled = None
    if failed and req.get("rollback"):
        rolled = undo_onboarding(t, rules, uid, changes)
    return {"outcome": outcome, "reason": _reason(steps, facts, outcome), "steps": steps, "facts": facts, "final": t.state(), "rolledBack": rolled, "checks": checks}


def _offboard(t: Tenant, rules: dict, key: str) -> dict:
    off = rules["offboarding"]
    protected = [p.lower() for p in off["protectedUsers"]]

    def refuse(why: str) -> dict:
        return {"outcome": "Refused", "reason": why, "steps": [], "facts": [], "notDone": [], "checks": 0}

    if key.lower() in protected:
        return refuse("protected-user")
    user = t.find(key)
    if user is None:
        return refuse("not-found")
    if user["upn"].lower() in protected:
        return refuse("protected-user")
    uid = user["id"]
    keep = off["keepGroups"]
    member = t.groups_of(uid)
    removable = [g for g in member if g not in keep]
    dynamic = [g for g in removable if t.groups[g]["dynamic"]]
    snap_direct = list(user["direct"])
    # the stand-in lists every group licence as inherited, even one the user also holds directly
    snap_inherited = list(t.inherited(uid).items())
    blocking = ["dynamic-membership:" + g for g in dynamic]
    info = ["mailbox-conversion-not-done"] + ["kept-group:" + g for g in member if g in keep] + (["manager-not-cleared"] if user["manager"] else [])
    if user["enabled"] is False and not snap_direct and not snap_inherited and not removable:
        return {"outcome": "Complete", "reason": "already-offboarded", "steps": [], "facts": [], "notDone": info, "checks": 0}

    plan: list[tuple[str, bool]] = []
    for s in off["steps"]:
        if s == "block-sign-in":
            plan.append((s, user["enabled"] is True))
        elif s == "revoke-sessions":
            plan.append((s, True))
        elif s == "remove-licenses":
            plan.append((s, len(snap_direct) > 0))
        elif s == "remove-groups":
            for g in removable:
                plan.append(("remove-group:" + g, g not in dynamic))
    steps: list[list[str]] = []
    removed_groups: list[str] = []
    revoked = False
    for name, run in plan:
        if not run:
            steps.append([name, "Skipped"])
            continue
        if name == "block-sign-in":
            user["enabled"] = False
        elif name == "revoke-sessions":
            t.tick += 1
            user["sessions"] = "tick-%06d" % t.tick
            revoked = True
        elif name == "remove-licenses":
            user["direct"] = [s for s in user["direct"] if s not in snap_direct]
        else:
            gid = name.split(":", 1)[1]
            t.groups[gid]["members"].discard(uid)
            removed_groups.append(gid)
        steps.append([name, "Done"])
    done = {s[0] for s in steps if s[1] == "Done"}
    inherited_gone = [s for s, g in snap_inherited if g in removed_groups]
    removed_skus = snap_direct if "remove-licenses" in done else []

    def build(u):
        out = []
        if "block-sign-in" in done:
            out.append(["account-blocked", "Verified" if u["enabled"] is False else "Mismatch"])
        if "revoke-sessions" in done:
            out.append(["sessions-revoked", "Verified" if revoked else "Mismatch"])
        for s in removed_skus:
            out.append(["licence-removed:" + s, "Verified" if s not in u["direct"] else "Mismatch"])
        for g in removed_groups:
            out.append(["group-removed:" + g, "Verified" if g not in t.groups_of(u["id"]) else "Mismatch"])
        for s in inherited_gone:
            out.append(["inherited-licence-gone:" + s, "Verified" if s not in t.effective(u) else "Mismatch"])
        return out
    facts, checks = _verify(t, uid, rules["verifyAttempts"], build)
    outcome = _outcome(steps, facts, len(blocking))
    return {"outcome": outcome, "reason": _reason(steps, facts, outcome, bool(blocking)), "steps": steps, "facts": facts, "notDone": blocking + info, "checks": checks}


def offboard(world: dict) -> dict:
    t = Tenant(world["tenant"])
    out = _offboard(t, load_rules(), world["request"]["upn"])
    out["final"] = t.state()
    return out


def undo_offboarding(world: dict) -> dict:
    """Offboard, then undo from the snapshot taken before it: the offboarding result, the undo's steps and facts, and the final state."""
    rules = load_rules()
    before = Tenant(world["tenant"])
    t = Tenant(world["tenant"])
    first = _offboard(t, rules, world["request"]["upn"])
    if first["outcome"] == "Refused":
        first["final"] = t.state()
        return {"offboard": first, "undo": None}
    orig = before.find(world["request"]["upn"])
    snap_enabled = orig["enabled"]
    snap_direct = list(orig["direct"])
    snap_groups = before.groups_of(orig["id"])
    snap_dynamic = {g: before.groups[g]["dynamic"] for g in snap_groups}
    user = t.find(world["request"]["upn"])
    uid = user["id"]
    now_members = t.groups_of(uid)
    licenses = [s for s in snap_direct if s not in user["direct"]]
    groups = [g for g in snap_groups if not snap_dynamic[g] and g not in now_members]
    blocking = ["dynamic-membership:" + g for g in snap_groups if snap_dynamic[g] and g not in now_members]
    plan = (["enable-account"] if snap_enabled and not user["enabled"] else []) + (["restore-licenses"] if licenses else []) + ["restore-group:" + g for g in groups]
    steps: list[list[str]] = []
    stopped = False
    for name in plan:
        if stopped:
            steps.append([name, "NotRun"])
            continue
        status = "Done"
        if name == "enable-account":
            user["enabled"] = True
        elif name == "restore-licenses":
            unknown = any(s not in t.skus or t.skus[s]["applies"] != "User" for s in licenses)
            starved = (not unknown) and any(t.consumed(s) + 1 > t.skus[s]["enabled"] for s in licenses if s not in t.effective(user))
            if unknown or starved or not user["location"]:
                status = "Failed"
            else:
                user["direct"] += licenses
        else:
            gid = name.split(":", 1)[1]
            g = t.groups.get(gid)
            if g is None or g["dynamic"] or uid in g["members"]:
                status = "Failed"
            else:
                g["members"].add(uid)
        steps.append([name, status])
        stopped = status == "Failed"
    facts: list[list[str]] = []
    checks = 0
    if not stopped:
        def build(u):
            out = []
            if snap_enabled:
                out.append(["account-enabled", "Verified" if u["enabled"] is True else "Mismatch"])
            for s in snap_direct:
                out.append(["licence-restored:" + s, "Verified" if s in t.effective(u) else "Mismatch"])
            for g in snap_groups:
                if not snap_dynamic[g]:
                    out.append(["group-restored:" + g, "Verified" if g in t.groups_of(u["id"]) else "Mismatch"])
            return out
        facts, checks = _verify(t, uid, rules["verifyAttempts"], build)
    outcome = _outcome(steps, facts, len(blocking))
    first["final"] = None
    return {"offboard": first, "undo": {"outcome": outcome, "reason": _reason(steps, facts, outcome, bool(blocking)), "steps": steps, "facts": facts, "final": t.state(), "checks": checks}}
