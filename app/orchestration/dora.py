"""The four DORA delivery numbers, computed from a pipeline's own run history.

Deployment frequency, lead time for changes, change failure rate and time to restore, from the
list of runs of ONE deploy workflow (`gh run list --json ...`) and the commit times of the
commits those runs built (`git log --format=%H%x09%cI`). Nothing here calls the network: the
functions take plain lists so the numbers can be checked against a hand-made history.

Rules, each pinned by tests/test_orch_dora.py:
  * only COMPLETED runs of the chosen workflow count; a run still in progress or queued is ignored;
  * only runs that ended inside the window count (the window ends at `now`);
  * a deploy is a run whose conclusion is `success`; a failed deploy is `failure` or `timed_out`;
    `cancelled` and `skipped` are neither (a cancelled run says nothing about the change);
  * lead time is the deploy run's end minus the commit time of the commit it built, in seconds,
    and the median is reported; a run whose commit time is unknown is left out of that number only;
  * time to restore is the gap from a failed run to the next successful run of the same workflow;
    a failure with no later success inside the data is reported as still open, never as zero;
  * a number with nothing to measure is None, never 0.
"""
from __future__ import annotations

import json
import statistics
import subprocess
from datetime import datetime, timedelta, timezone

FAILED = ("failure", "timed_out")


def _t(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(timezone.utc)


def _median(values: list[float]) -> float | None:
    return statistics.median(values) if values else None


def compute(runs: list[dict], commit_times: dict[str, str], now: datetime, days: int = 30) -> dict:
    """The four numbers for the runs that ended in the `days` before `now`.

    Each run needs `status`, `conclusion`, `headSha` and `updatedAt` (the end time)."""
    start = now - timedelta(days=days)
    done = [r for r in runs if r.get("status") == "completed" and r.get("updatedAt")]
    done = sorted((r for r in done if start < _t(r["updatedAt"]) <= now), key=lambda r: _t(r["updatedAt"]))
    deploys = [r for r in done if r.get("conclusion") == "success"]
    failed = [r for r in done if r.get("conclusion") in FAILED]

    lead = []
    for r in deploys:
        ct = commit_times.get(r.get("headSha", ""))
        if ct:
            lead.append((_t(r["updatedAt"]) - _t(ct)).total_seconds())

    restore, still_open = [], 0
    for f in failed:
        later = [d for d in deploys if _t(d["updatedAt"]) > _t(f["updatedAt"])]
        if later:
            restore.append((_t(later[0]["updatedAt"]) - _t(f["updatedAt"])).total_seconds())
        else:
            still_open += 1

    measured = len(deploys) + len(failed)
    return {
        "window_days": days,
        "deployments": len(deploys),
        "deployment_frequency_per_day": len(deploys) / days if days > 0 else None,
        "lead_time_median_seconds": _median(lead),
        "lead_time_runs_measured": len(lead),
        "change_failure_rate": (len(failed) / measured) if measured else None,
        "failed_deployments": len(failed),
        "time_to_restore_median_seconds": _median(restore),
        "failures_still_open": still_open,
    }


def parse_commit_times(git_log: str) -> dict[str, str]:
    """`git log --format=%H%x09%cI` output to {sha: committer time}."""
    out = {}
    for line in git_log.splitlines():
        sha, _, when = line.partition("\t")
        if sha and when:
            out[sha.strip()] = when.strip()
    return out


def fetch(repo: str, workflow: str, limit: int = 300) -> list[dict]:
    """The run history of one workflow through the GitHub CLI."""
    r = subprocess.run(
        ["gh", "run", "list", "-R", repo, "--workflow", workflow, "--limit", str(limit), "--json", "status,conclusion,headSha,updatedAt,createdAt"],
        capture_output=True, text=True, timeout=120, check=True,
    )
    return json.loads(r.stdout or "[]")


def main(argv: list[str] | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(description="DORA numbers from a workflow's run history")
    ap.add_argument("--repo", help="owner/name, for gh run list")
    ap.add_argument("--workflow", help="workflow file or name that deploys")
    ap.add_argument("--runs-file", help="JSON list of runs instead of gh (for a saved history)")
    ap.add_argument("--git-dir", default=".", help="a clone of the repo, for the commit times")
    ap.add_argument("--days", type=int, default=30)
    a = ap.parse_args(argv)
    if a.runs_file:
        with open(a.runs_file, encoding="utf-8") as f:
            runs = json.load(f)
    elif a.repo and a.workflow:
        runs = fetch(a.repo, a.workflow)
    else:
        ap.error("give --runs-file, or --repo and --workflow")
    log = subprocess.run(["git", "-C", a.git_dir, "log", "--format=%H%x09%cI", "-n", "2000"], capture_output=True, text=True, timeout=60).stdout
    print(json.dumps(compute(runs, parse_commit_times(log), datetime.now(timezone.utc), a.days), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
