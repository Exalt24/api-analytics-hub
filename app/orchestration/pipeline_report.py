"""Turn an Azure Pipelines build timeline into failure reports: one per failed task, with the stage it ran in and the tail of its log.

The timeline (GET build/builds/{id}/timeline, saved in docs/vendor-contract/azure-devops/ado-build-timeline.txt) is a flat list of records with `id`, `parentId`, `type` (Stage, Phase,
Job, Task), `name`, `result` and, for a record that has one, `log.id`. A task's stage is found by walking `parentId` up to a record of type Stage. A record that did not fail (succeeded,
skipped, canceled, or still running, as the reporting stage itself is) is never reported, so the stage that files the tickets cannot file one about itself.
"""
from __future__ import annotations

from typing import Any, Callable, Iterable

from .failure_ticket import FailureReport

MAX_LOG_CHARS = 6000
MAX_WALK = 20


def stage_of(record: dict[str, Any], by_id: dict[str, dict[str, Any]]) -> str:
    node = record
    for _ in range(MAX_WALK):
        if node.get("type") == "Stage":
            return str(node.get("name") or "")
        parent = by_id.get(node.get("parentId") or "")
        if parent is None:
            break
        node = parent
    return "(no stage)"


def reports_from_timeline(records: Iterable[dict[str, Any]], fetch_log: Callable[[int], str], *, pipeline: str, run_id: str, run_url: str, branch: str = "") -> list[FailureReport]:
    records = list(records)
    by_id = {str(r["id"]): r for r in records if r.get("id")}
    out: list[FailureReport] = []
    for r in records:
        if r.get("type") != "Task" or str(r.get("result", "")).lower() != "failed":
            continue
        log_id = (r.get("log") or {}).get("id")
        text = fetch_log(int(log_id))[-MAX_LOG_CHARS:] if log_id else ""
        issues = "\n".join("%s: %s" % (i.get("type", "issue"), i.get("message", "")) for i in (r.get("issues") or []))
        out.append(FailureReport(pipeline, stage_of(r, by_id), run_id, run_url, ("%s\n%s" % (issues, text)).strip() or "task %s failed with no log" % r.get("name"), branch))
    return out
