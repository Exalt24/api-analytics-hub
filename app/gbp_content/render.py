"""The calendar and the review queue as terminal text and as one static HTML page. Reads the store only."""
from __future__ import annotations

import json
from html import escape

from .store import Store

_WAITING = "SELECT * FROM review WHERE status IN ('escalated','queued') ORDER BY status, business, name"
_REMOVED = "(text removed after 29 days: read it on Google)"


def calendar_text(store: Store, business: str | None = None, limit: int | None = None) -> str:
    lines = []
    for b in store.businesses():
        if business and b.key != business:
            continue
        lines.append("%s (%s)" % (b.name, b.key))
        rows = store.rows("SELECT * FROM post WHERE business = ? ORDER BY day, id", b.key)
        for row in rows[:limit]:
            lines.append("  #%-3d %s  %-10s %s" % (row["id"], row["day"], row["status"], row["text"][:70]))
        if limit and len(rows) > limit:
            lines.append("  ... %d more" % (len(rows) - limit))
    return "\n".join(lines)


def queue_text(store: Store) -> str:
    lines = []
    for row in store.rows(_WAITING):
        lines.append("%-9s %d star  %s" % (row["status"].upper(), row["stars"], row["name"]))
        lines.append("    why:    %s" % ", ".join(json.loads(row["reasons"])))
        lines.append("    review: %s" % (_REMOVED if row["comment"] is None else row["comment"] or "(rating only)"))
        lines.append("    draft:  %s" % (row["draft"] or "(none)"))
    return "\n".join(lines) or "nothing is waiting for a person"


def notifications_text(store: Store) -> str:
    rows = store.rows("SELECT * FROM notification ORDER BY id")
    return "\n".join("%s  %-13s %s  %s: %s" % (r["at"][:16], r["kind"], r["business"], r["ref"], r["reason"]) for r in rows) or "no records"


def _table(headings: list[str], rows: list[list[str]], classes: list[str]) -> str:
    head = "".join("<th>%s</th>" % escape(h) for h in headings)
    body = "".join('<tr class="%s">%s</tr>' % (escape(css), "".join("<td>%s</td>" % escape(cell) for cell in row)) for row, css in zip(rows, classes))
    return "<table><thead><tr>%s</tr></thead><tbody>%s</tbody></table>" % (head, body)


def page_html(store: Store) -> str:
    waiting = store.rows(_WAITING)
    parts = ['<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Posts and reviews</title><style>'
             "body{font:15px system-ui,sans-serif;margin:24px;color:#1b1f24}table{border-collapse:collapse;width:100%;margin-bottom:28px}"
             "td,th{border:1px solid #d0d7de;padding:6px 9px;text-align:left;vertical-align:top}tr.published,tr.replied{background:#e6f4ea}"
             "tr.approved{background:#e8f0fe}tr.escalated,tr.failed,tr.missed{background:#fdecea}tr.queued,tr.publishing{background:#fff4e0}"
             "tr.rejected{color:#8c959f}td:nth-child(-n+2){white-space:nowrap}</style></head><body><h1>Posts and reviews</h1>"]
    parts.append("<h2>Waiting for a person (%d)</h2>" % len(waiting))
    parts.append(_table(["State", "Business", "Stars", "Why", "Review", "Draft reply"],
                        [[r["status"], r["business"], str(r["stars"]), ", ".join(json.loads(r["reasons"])),
                          _REMOVED if r["comment"] is None else r["comment"] or "(rating only)", r["draft"] or ""] for r in waiting],
                        [r["status"] for r in waiting]))
    for b in store.businesses():
        rows = store.rows("SELECT * FROM post WHERE business = ? ORDER BY day, id", b.key)
        parts.append("<h2>%s: calendar</h2>" % escape(b.name))
        parts.append(_table(["Post", "Date", "State", "Text", "Approved by", "Note"],
                            [[str(r["id"]), r["day"], r["status"], r["text"], r["approved_by"] or "", r["note"] or ""] for r in rows],
                            [r["status"] for r in rows]))
    notes = store.rows("SELECT * FROM notification ORDER BY id")
    parts.append("<h2>Notification record</h2>")
    parts.append(_table(["When", "Business", "Kind", "About", "Reason"],
                        [[n["at"][:16], n["business"], n["kind"], n["ref"], n["reason"]] for n in notes], [n["kind"] for n in notes]))
    parts.append("</body></html>")
    return "".join(parts)
