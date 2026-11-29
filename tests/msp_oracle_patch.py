# LIFESPAN: permanent (the brute force oracle for the maintenance windows and the patch orchestration the Pester tests of msp-powershell/ are checked against)
"""A second implementation of Test-MspMaintenanceWindow and Invoke-MspPatchOrchestration, for the Pester tests to compare them with.

It reads the SAME policy file as the module (msp-powershell/MspAutomation/data/patch_policy.json) and shares no code with it or with the NinjaOne stand-in. Where the module computes a window by reasoning
about the day and the time of day, this enumerates: it asks, for the occurrences of every window on the day before and the day of the instant, whether the instant falls inside one, and finds the next
start by stepping one minute at a time. For the orchestration it holds its own model of a device's patch list and of what an apply job does (the knobs of tests/ninjaone_fake.py's contract) and
replays the documented decision order over it.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

DATA = Path(__file__).resolve().parents[1] / "msp-powershell" / "MspAutomation" / "data"
DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def load_policy(world: dict) -> dict:
    return world.get("policy") or json.loads((DATA / "patch_policy.json").read_text(encoding="utf-8"))


def parse(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def utc_text(moment: datetime | None) -> str | None:
    return None if moment is None else moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def clock(text: str) -> timedelta:
    hours, minutes = text.split(":")
    return timedelta(hours=int(hours), minutes=int(minutes))


def blackout(policy: dict, tier: str, at: datetime) -> str | None:
    for b in policy["blackouts"]:
        if "*" not in b["tiers"] and tier not in b["tiers"]:
            continue
        local = at.astimezone(timezone(timedelta(minutes=b["utcOffsetMinutes"]))).date().isoformat()
        if b["from"] <= local <= b["to"]:
            return b["reason"]
    return None


def occurrences(window: dict, at: datetime):
    """Every occurrence of a window that could contain `at`: those starting on the local day before and on the local day of the instant."""
    zone = timezone(timedelta(minutes=window["utcOffsetMinutes"]))
    local = at.astimezone(zone)
    start, end = clock(window["start"]), clock(window["end"])
    length = end - start if end > start else end - start + timedelta(hours=24)
    for back in (1, 0):
        day = (local - timedelta(days=back)).date()
        if DAYS[day.weekday()] in window["days"]:
            begin = datetime(day.year, day.month, day.day, tzinfo=zone) + start
            yield begin, begin + length


def window_state(policy: dict, tier: str, at: datetime) -> dict:
    reason = blackout(policy, tier, at)
    inside, ends = False, None
    if reason is None:
        for window in policy["tiers"][tier]["windows"]:
            hit = [finish for begin, finish in occurrences(window, at) if begin <= at < finish]
            if hit:
                inside, ends = True, min(hit)
                break
    next_start = None
    if not inside:
        step = at.replace(second=0, microsecond=0) + timedelta(minutes=1)
        if step <= at:
            step += timedelta(minutes=1)
        limit = at + timedelta(days=40)
        while step < limit and next_start is None:
            for window in policy["tiers"][tier]["windows"]:
                zone = timezone(timedelta(minutes=window["utcOffsetMinutes"]))
                local = step.astimezone(zone)
                if DAYS[local.weekday()] in window["days"] and local.hour * 60 + local.minute == int(clock(window["start"]).total_seconds() // 60) and blackout(policy, tier, step) is None:
                    next_start = step
                    break
            step += timedelta(minutes=1)
    return {"inWindow": inside, "blackout": reason, "windowEnd": utc_text(ends), "nextStart": utc_text(next_start)}


def windows(world: dict) -> list[dict]:
    policy = load_policy(world)
    return [window_state(policy, case["tier"], parse(case["at"])) for case in world["cases"]]


# ---------------------------------------------------------------------------------------- the orchestration


def matches(matcher: dict, ptype: str, severity: str) -> bool:
    for key, value in (("types", ptype), ("severities", severity)):
        if key in matcher and not any(v.lower() == value.lower() for v in matcher[key]):
            return False
    return True


def decide(rules: dict, ptype: str, severity: str) -> str:
    if any(matches(m, ptype, severity) for m in rules["blocked"]):
        return "Blocked"
    if any(matches(m, ptype, severity) for m in rules["hold"]):
        return "Hold"
    if any(matches(m, ptype, severity) for m in rules["auto"]):
        return "Allowed"
    return "Hold"


class Device:
    def __init__(self, spec: dict, rows: list[dict], mode: str):
        self.spec = spec
        self.rows = [dict(r) for r in rows]
        self.installs: list[dict] = []
        self.mode = mode
        self.delay: int | None = None
        self.maintenance = False

    def read(self) -> list[dict]:
        if self.delay is not None:
            if self.delay <= 0:
                self.delay = None
                self.mode = "install"
                self.run()
            else:
                self.delay -= 1
        return [dict(r) for r in self.rows]

    def apply(self) -> None:
        if self.mode == "noop":
            return
        if self.mode.startswith("delay:") and self.delay is None:
            self.delay = int(self.mode.split(":")[1])
            return
        self.run()

    def run(self) -> None:
        wanted = ("PENDING", "APPROVED") if self.mode == "install-all" else ("APPROVED",)
        for row in list(self.rows):
            if row["status"] not in wanted:
                continue
            if self.mode == "vanish":
                self.rows.remove(row)
            elif self.mode == "fail":
                row["status"] = "FAILED"
                self.installs.append({**row, "status": "FAILED"})
            else:
                self.rows.remove(row)
                self.installs.append({**row, "status": "INSTALLED"})


def orchestrate(world: dict) -> dict:
    policy = load_policy(world)
    kind = world.get("kind", "os")
    rules = policy["approval"][kind]
    now = parse(world["now"])
    pending_statuses = policy["pendingStatuses"]
    devices = {d["id"]: Device(d, world["patches"].get(str(d["id"]), []), world["modes"].get(str(d["id"]), "install")) for d in world["devices"]}
    tickets = [dict(t, notes=0) for t in world.get("tickets", [])]
    results, jobs = [], []
    maintenance_calls = {"put": 0, "delete": 0}
    marker = policy["ticket"]["marker"]
    cache: dict[str, dict] = {}
    for did in world["requested"]:
        res = {"deviceId": did, "tier": None, "decision": "Skip", "reason": "", "outcome": "", "installable": [], "awaiting": [], "held": [], "violations": [], "verified": [], "checks": 0,
               "ticketAction": "None", "maintenanceSet": False, "maintenanceCleared": None, "nextWindow": None}
        results.append(res)
        if not world.get("scope", True):
            res["outcome"], res["reason"] = "Refused", "scope-missing"
            continue
        dev = devices.get(did)
        if dev is None:
            res["outcome"], res["reason"] = "Refused", "device-not-found"
            continue
        org = str(dev.spec["org"])
        tier = policy["clientTiers"].get(org, policy["defaultTier"])
        res["tier"] = tier
        listed = dev.read()
        pending = [dict(r, decision=decide(rules, r["type"], r["severity"])) for r in listed if r["status"] in pending_statuses]
        installable = [p for p in pending if p["status"] == "APPROVED" and p["decision"] == "Allowed"]
        violations = [p for p in pending if p["status"] == "APPROVED" and p["decision"] != "Allowed"]
        awaiting = [p for p in pending if p["status"] == "PENDING" and p["decision"] == "Allowed"]
        held = [p for p in pending if p["decision"] != "Allowed" and p["status"] != "APPROVED"]
        res["installable"], res["violations"] = [p["id"] for p in installable], [p["id"] for p in violations]
        res["awaiting"], res["held"] = [p["id"] for p in awaiting], [p["id"] for p in held]
        offline = bool(dev.spec.get("offline"))
        if violations:
            res["decision"], res["outcome"], res["reason"] = "Hold", "HoldPolicy", "approved-against-policy"
            continue
        if not installable:
            res["outcome"], res["reason"] = "NothingToApply", "awaiting-approval" if awaiting else "no-approved-patch"
            continue
        state = cache.setdefault(tier, window_state(policy, tier, now)) if tier not in cache else cache[tier]
        if state["blackout"]:
            res["outcome"], res["reason"], res["nextWindow"] = "Blackout", "blackout", state["nextStart"]
            continue
        if not state["inWindow"]:
            res["outcome"], res["reason"], res["nextWindow"] = "OutsideWindow", "outside-window", state["nextStart"]
            continue
        if offline:
            res["outcome"], res["reason"] = "Skipped", "device-offline"
            continue
        res["decision"] = "Start"
        failure = None
        if policy["setMaintenanceMode"]:
            maintenance_calls["put"] += 1
            dev.maintenance = True
            res["maintenanceSet"] = True
        jobs.append((did, kind + "-apply"))
        dev.apply()
        want = [p["id"] for p in installable]
        others = [p["id"] for p in pending if p["id"] not in want]
        reason_now, verified = "still-pending", False
        for attempt in range(1, policy["verifyAttempts"] + 1):
            res["checks"] = attempt
            rows = [r for r in dev.read() if r["status"] in pending_statuses]
            still = [r["id"] for r in rows]
            remaining = [r for r in rows if r["id"] in want]
            if remaining:
                reason_now = "install-failed" if any(r["status"] == "FAILED" for r in remaining) else "still-pending"
                continue
            installed = [r["id"] for r in dev.installs if r["status"] == "INSTALLED"]
            unconfirmed = [i for i in want if i not in installed]
            unexpected = [i for i in others if i not in still and i in installed]
            if unexpected:
                reason_now = "unexpected-install"
                break
            if unconfirmed:
                reason_now = "not-confirmed"
                continue
            verified = True
            break
        if verified:
            res["outcome"], res["reason"], res["verified"] = "Verified", "verified", want
        else:
            failure = reason_now
        if res["maintenanceSet"]:
            maintenance_calls["delete"] += 1
            dev.maintenance = False
            res["maintenanceCleared"] = True
        if failure:
            res["outcome"], res["reason"] = "PatchFailed", failure
            tag = "[%s %d]" % (marker, did)
            existing = next((t for t in tickets if not t.get("closed") and t["summary"].startswith(tag)), None)
            if existing is not None:
                existing["notes"] += 1
                res["ticketAction"] = "Updated"
            else:
                company = dev.spec.get("name") or "device %d" % did
                summary = "%s Patch install failed on %s" % (tag, company)
                tickets.append({"summary": summary[:100].rstrip(), "closed": False, "priorityId": policy["ticket"]["priorityId"], "notes": 1})
                res["ticketAction"] = "Created"
    final = {str(d): sorted([[r["id"], r["status"]] for r in dev.rows]) for d, dev in devices.items()}
    hist = {str(d): sorted([[r["id"], r["status"]] for r in dev.installs]) for d, dev in devices.items()}
    return {"results": results, "patches": final, "installs": hist, "jobs": jobs, "maintenance": maintenance_calls,
            "maintenanceNow": {str(d): dev.maintenance for d, dev in devices.items()},
            "tickets": sorted([[t["summary"], t["notes"], bool(t.get("closed"))] for t in tickets], key=lambda r: (r[0], r[1], r[2]))}
