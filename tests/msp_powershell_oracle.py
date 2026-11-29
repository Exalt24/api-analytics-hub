# LIFESPAN: permanent (the brute force oracle the Pester tests of msp-powershell/ are checked against)
"""A second, independent implementation of the two decisions the PowerShell module makes, for the Pester tests to compare it with.

    python tests/msp_powershell_oracle.py triage      world.json     -> JSON, one answer per ticket
    python tests/msp_powershell_oracle.py remediate   world.json     -> JSON, the outcome per alert and the ticket set that must exist afterwards
    python tests/msp_powershell_oracle.py onboard | offboard | undo-offboard   world.json    -> the user lifecycle (tests/msp_oracle_lifecycle.py)
    python tests/msp_powershell_oracle.py window | patch      world.json     -> maintenance windows and patch orchestration (tests/msp_oracle_patch.py)
    python tests/msp_powershell_oracle.py inventory           world.json     -> inventory drift and its fix (tests/msp_oracle_inventory.py)
    python tests/msp_powershell_oracle.py report              world.json     -> the automation report over a run log (tests/msp_oracle_report.py)

It reads the SAME rules files as the module (msp-powershell/MspAutomation/data/*.json) and shares no code with it. Where the module uses a regular expression or a joined string, this does
the plain thing instead: it walks characters, compares token slices and scans every rule in turn. A disagreement is therefore a real difference in behaviour, not a shared mistake.

The remediation oracle does not call any server. It replays the runbook's rules (docs/msp.md, section "The PowerShell module") over the world it is given: which rule decides, which refusal
applies first, that an open ticket stops a second attempt, the action budget, and what priority a ticket carries.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

DATA = Path(__file__).resolve().parents[1] / "msp-powershell" / "MspAutomation" / "data"


def load(name: str) -> dict:
    return json.loads((DATA / f"{name}_rules.json").read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------------------- words


def words_of(text: str) -> list[str]:
    """Lower case runs of ASCII letters and digits, found by walking the characters."""
    out, current = [], []
    for ch in (text or "").lower():
        if ("a" <= ch <= "z") or ("0" <= ch <= "9"):
            current.append(ch)
        elif current:
            out.append("".join(current))
            current = []
    if current:
        out.append("".join(current))
    return out


def has_phrase(text_words: list[str], phrase: str) -> bool:
    needle = words_of(phrase)
    if not needle:
        return False
    return any(text_words[i:i + len(needle)] == needle for i in range(len(text_words) - len(needle) + 1))


def hostnames(text: str) -> list[str]:
    """Names like SRV-042: split on every character that is not a letter, digit or dash, keep a piece that is exactly 2 to 4 letters, a dash and 2 to 4 digits."""
    pieces, current = [], []
    for ch in text:
        if ch.isascii() and (ch.isalnum() or ch == "-"):
            current.append(ch)
        else:
            pieces.append("".join(current))
            current = []
    pieces.append("".join(current))
    found: list[str] = []
    for piece in pieces:
        head, dash, tail = piece.partition("-")
        if dash and 2 <= len(head) <= 4 and head.isalpha() and 2 <= len(tail) <= 4 and tail.isdigit():
            name = piece.upper()
            if name not in found:
                found.append(name)
    return found


# ---------------------------------------------------------------------------------------- triage


def triage(rules: dict, ticket: dict) -> dict:
    text = (ticket.get("summary") or "") + " " + (ticket.get("description") or "")
    tw = words_of(text)
    best, best_hits = None, []
    for category in rules["categories"]:
        hits = [k for k in category["keywords"] if has_phrase(tw, k)]
        if len(hits) > len(best_hits):
            best, best_hits = category, hits
    needs_human = best is None
    category = rules["fallbackCategory"] if needs_human else best

    urgent = [k for k in rules["urgentKeywords"] if has_phrase(tw, k)]
    calm = [k for k in rules["calmKeywords"] if has_phrase(tw, k)]
    level = category["basePriority"]
    level -= min(len(urgent) * rules["urgentStep"], rules["urgentMaxSteps"])
    level += min(len(calm) * rules["calmStep"], rules["calmMaxSteps"])

    company = " ".join((ticket.get("company") or "").lower().split())
    tier = rules["clientTiers"].get(company, rules["defaultTier"]) if company else rules["defaultTier"]
    level += rules["tierShift"][tier]
    lowest = len(rules["priorityLevels"])
    level = 1 if level < 1 else lowest if level > lowest else level
    if "minLevel" in category and category["minLevel"] is not None and level > category["minLevel"]:
        level = category["minLevel"]

    route = category["route"]
    if tier in rules["priorityDeskTiers"] and level <= rules["priorityDeskMaxLevel"]:
        route = rules["priorityDeskRoute"]
    return {"Category": category["name"], "Priority": level, "Route": route, "Tier": tier, "NeedsHuman": needs_human,
            "Keywords": best_hits, "Urgent": urgent, "Calm": calm, "Devices": hostnames(text)}


# ---------------------------------------------------------------------------------------- remediation


def decide(rules: dict, alert: dict) -> tuple[str, str, dict | None]:
    """(Decision, Reason, the matched rule). Rules are tried in file order and the first whose source type and text fit decides."""
    text = words_of((alert.get("sourceName") or "") + " " + (alert.get("subject") or ""))
    matched = None
    for rule in rules["rules"]:
        if alert.get("sourceType") not in rule["sourceTypes"]:
            continue
        phrases = rule.get("textAnyOf") or []
        if phrases and not any(has_phrase(text, p) for p in phrases):
            continue
        matched = rule
        break
    if matched is None:
        return "Ticket", "no-rule", None
    if matched["risk"] != "low":
        return "Ticket", "high-risk", matched
    if alert.get("offline"):
        return "Ticket", "device-offline", matched
    if not alert.get("nodeClass") or alert["nodeClass"] not in matched["nodeClasses"]:
        return "Ticket", "node-class", matched
    if matched.get("serviceFromQuotes"):
        subject = alert.get("subject") or ""
        parts = subject.split("'")
        named = parts[1] if len(parts) >= 3 else ""
        if not named or named.lower() not in [s.lower() for s in matched["serviceAllowlist"]]:
            return "Ticket", "service-not-allowlisted", matched
    return "Run", "rule-matched", matched


def marker_of(uid: str) -> str:
    return "[NJ " + uid.replace("-", "").lower()[:8] + "]"


def level_of_alert(rules: dict, severity: str | None, failed: bool) -> int:
    level = rules["defaultLevel"]
    if severity and severity.upper() in rules["severityLevel"]:
        level = rules["severityLevel"][severity.upper()]
    return max(1, level - rules["failedAttemptEscalation"]) if failed else level


def level_of_priority_id(rules: dict, priority_id) -> int:
    for row in rules["priorityLevels"]:
        if row["id"] == priority_id:
            return row["level"]
    return 99


def remediate(rules: dict, world: dict) -> dict:
    budget = world.get("maxActions", rules["maxActionsPerRun"])
    tickets = [dict(t, notes=0) for t in world.get("tickets", [])]
    for t in tickets:
        t.setdefault("priorityId", None)
        t.setdefault("closed", False)
    results = []
    ran = 0
    for alert in world["alerts"]:
        marker = marker_of(alert["uid"])
        existing = next((t for t in tickets if not t["closed"] and t["summary"].startswith(marker)), None)
        decision, reason, rule = decide(rules, alert)
        run_it = decision == "Run"
        if run_it and existing is not None:
            run_it, reason = False, "already-ticketed"
        if run_it and ran >= budget:
            run_it, reason = False, "action-budget"
        outcome, failed = None, False
        if run_it:
            ran += 1
            if alert.get("heals"):
                outcome = "Remediated"
            else:
                outcome, failed = "RemediationFailed", True
        level = level_of_alert(rules, alert.get("severity"), failed)
        if outcome != "Remediated":
            if existing is not None:
                if level < level_of_priority_id(rules, existing["priorityId"]):
                    existing["priorityId"] = next(r["id"] for r in rules["priorityLevels"] if r["level"] == level)
                    existing["notes"] += 1
                    outcome = "TicketRaised"
                else:
                    outcome = "Unchanged"
            else:
                subject = alert.get("subject")
                title = subject if subject is not None else (alert.get("sourceName") if alert.get("sourceName") is not None else "NinjaOne alert")
                summary = "%s %s on %s" % (marker, title, alert.get("deviceName") or "device %s" % alert["deviceId"])
                if len(summary) > 100:
                    summary = summary[:100].rstrip()
                new = {"id": None, "summary": summary, "priorityId": next(r["id"] for r in rules["priorityLevels"] if r["level"] == level), "closed": False, "notes": 1}
                tickets.append(new)
                outcome = "RemediationFailed" if failed else "Ticketed"
        results.append({"uid": alert["uid"], "decision": "Run" if run_it else "Ticket", "reason": reason, "outcome": outcome, "level": level})
    final = sorted(([t["summary"], t["priorityId"], t["notes"], bool(t["closed"])] for t in tickets), key=lambda row: (row[0], row[1] if row[1] is not None else -1, row[2], row[3]))
    return {"results": results, "tickets": final, "actionsRun": ran}


KINDS = ("triage", "remediate", "onboard", "offboard", "undo-offboard", "window", "patch", "inventory", "report")


def main(argv: list[str]) -> int:
    if len(argv) != 3 or argv[1] not in KINDS:
        print(__doc__)
        return 2
    world = json.loads(Path(argv[2]).read_text(encoding="utf-8"))
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    if argv[1] == "triage":
        rules = load("triage")
        out = [triage(rules, t) for t in world["tickets"]]
    elif argv[1] == "remediate":
        out = remediate(load("remediation"), world)
    elif argv[1] in ("onboard", "offboard", "undo-offboard"):
        import msp_oracle_lifecycle as lifecycle
        out = {"onboard": lifecycle.onboard, "offboard": lifecycle.offboard, "undo-offboard": lifecycle.undo_offboarding}[argv[1]](world)
    elif argv[1] in ("window", "patch"):
        import msp_oracle_patch as patching
        out = {"window": patching.windows, "patch": patching.orchestrate}[argv[1]](world)
    elif argv[1] == "inventory":
        import msp_oracle_inventory as inventory
        out = inventory.compare(world)
    else:
        import msp_oracle_report as report
        out = report.build(world)
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
