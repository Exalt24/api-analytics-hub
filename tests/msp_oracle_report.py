# LIFESPAN: permanent (the brute force oracle for Get-MspAutomationReport the Pester tests of msp-powershell/ are checked against)
"""A second implementation of Get-MspAutomationReport, for the Pester tests to compare it with.

It reads the SAME slo.json and time_saved.json as the module and shares no code with it. It takes a log as a list of raw lines (so a damaged line is a damaged line) and counts with plain loops: an
attempt is a record whose result is success or failure, a percentage is a whole number rounded down by integer division, an alert is auto-resolved on success and ticketed on ticketed, failure or unchanged.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

DATA = Path(__file__).resolve().parents[1] / "msp-powershell" / "MspAutomation" / "data"
KINDS = ["alert", "patch", "onboarding", "offboarding", "inventory", "rollback"]
RESULTS = ["success", "failure", "ticketed", "unchanged", "skipped", "refused"]


def parse_ts(text) -> datetime | None:
    try:
        moment = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def pct(part: int, whole: int):
    return None if whole == 0 else (100 * part) // whole


def build(world: dict) -> dict:
    slo = world.get("slo") or json.loads((DATA / "slo.json").read_text(encoding="utf-8"))
    saved = world.get("timesaved") or json.loads((DATA / "time_saved.json").read_text(encoding="utf-8"))
    since = parse_ts(world["since"]) if world.get("since") else None
    until = parse_ts(world["until"]) if world.get("until") else None
    records, skipped = [], 0
    for line in world["lines"]:
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except ValueError:
            skipped += 1
            continue
        at = parse_ts(rec.get("ts")) if isinstance(rec, dict) else None
        if not isinstance(rec, dict) or rec.get("kind") not in KINDS or rec.get("result") not in RESULTS or at is None:
            skipped += 1
            continue
        if since and at < since:
            continue
        if until and at >= until:
            continue
        records.append({"at": at, "kind": rec["kind"], "result": rec["result"], "action": str(rec.get("action") or ""), "reason": str(rec.get("reason") or ""), "target": str(rec.get("target") or "")})
    attempts = [r for r in records if r["result"] in ("success", "failure")]
    successes = [r for r in attempts if r["result"] == "success"]
    failures = [r for r in attempts if r["result"] == "failure"]
    by_kind = []
    for k in KINDS:
        of = [r for r in records if r["kind"] == k]
        if of:
            by_kind.append({"kind": k, "records": len(of), "successes": sum(r["result"] == "success" for r in of), "failures": sum(r["result"] == "failure" for r in of),
                            "skipped": sum(r["result"] in ("skipped", "refused", "unchanged", "ticketed") for r in of)})
    alerts = [r for r in records if r["kind"] == "alert"]
    auto = sum(r["result"] == "success" for r in alerts)
    ticketed = sum(r["result"] in ("ticketed", "failure", "unchanged") for r in alerts)
    rollbacks = [r for r in records if r["kind"] == "rollback"]
    rb_ok = sum(r["result"] == "success" for r in rollbacks)
    rb_attempts = sum(r["result"] in ("success", "failure") for r in rollbacks)
    minutes, unpriced = 0, set()
    for r in successes:
        if r["action"] in saved["minutesPerAction"]:
            minutes += saved["minutesPerAction"][r["action"]]
        else:
            unpriced.add(r["action"])
    reasons: dict[str, int] = {}
    for r in failures:
        key = r["reason"] or "(no reason)"
        reasons[key] = reasons.get(key, 0) + 1
    rate = pct(len(successes), len(attempts))
    reduction = pct(auto, auto + ticketed)

    def line(name, target, actual, enough):
        return {"name": name, "target": target, "actual": actual, "status": "NoData" if not enough else ("Met" if actual >= target else "NotMet")}
    slos = [line("success-rate", slo["successRateTarget"], rate, len(attempts) >= slo["minAttempts"]),
            line("rollback-success", slo["rollbackSuccessTarget"], pct(rb_ok, rb_attempts), rb_attempts >= 1),
            line("auto-resolve", slo["autoResolveTarget"], reduction, auto + ticketed >= slo["minAttempts"])]
    ordered_reasons = sorted(reasons.items(), key=lambda kv: (-kv[1], kv[0]))

    def stamp(moment: datetime | None):
        return None if moment is None else moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"records": len(records), "skippedLines": skipped, "attempts": len(attempts), "successes": len(successes), "failures": len(failures), "successRate": rate, "byKind": by_kind,
            "auto": auto, "ticketed": ticketed, "reduction": reduction, "reasons": [list(kv) for kv in ordered_reasons], "rollbacks": [rb_attempts, rb_ok, pct(rb_ok, rb_attempts)],
            "minutes": minutes, "unpriced": sorted(unpriced), "slo": slos, "from": stamp(min((r["at"] for r in records), default=None)), "to": stamp(max((r["at"] for r in records), default=None)),
            "failed": [[r["kind"], r["target"], r["action"], r["reason"]] for r in failures]}
