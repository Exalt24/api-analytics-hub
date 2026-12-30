"""Pipeline health checks that alert: freshness, event volume, failed or missing runs and warehouse load lag.

Each check turns the pipeline's own tables into a list of alerts (a key and a sentence). An alert is posted to a Slack style incoming webhook, at most
once per cooldown for the same key, and a post that fails is NOT recorded as sent, so the next run tries again.

  freshness  the newest 3PL event for a tenant is older than the limit
  volume     events in the latest window fell below half the median of the six windows before it (only once there is a baseline of 5 or more)
  run        the newest run of a pipeline failed, or no run succeeded within the SLA
  lag        the warehouse watermark trails the newest source row by more than the limit

    python analytics-engineering/logistics/monitor.py --slack-url http://127.0.0.1:9099/services/T/B/x
"""
from __future__ import annotations

import argparse
import json
import statistics
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta

from common import connect, utcnow


@dataclass
class Limits:
    fresh: timedelta = timedelta(minutes=30)
    window: timedelta = timedelta(minutes=60)
    run_sla: timedelta = timedelta(hours=2)
    lag: timedelta = timedelta(minutes=30)
    cooldown: timedelta = timedelta(hours=1)


def check(conn, now: datetime, lim: Limits) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    with conn.cursor() as cur:
        cur.execute("select tenant_id, max(received_at) from logi.raw_3pl_events group by 1")
        for tenant, newest in cur.fetchall():
            if now - newest > lim.fresh:
                out.append((f"fresh:{tenant}", f"No 3PL event for {tenant} since {newest:%Y-%m-%d %H:%M} UTC, limit {int(lim.fresh.total_seconds() // 60)} min."))
        counts = []
        for i in range(7):  # window 0 is the latest, 1 to 6 the baseline
            cur.execute("select count(*) from logi.raw_3pl_events where received_at > %s and received_at <= %s", (now - lim.window * (i + 1), now - lim.window * i))
            counts.append(cur.fetchone()[0])
        base = statistics.median(counts[1:])
        if base >= 5 and counts[0] < base * 0.5:
            out.append(("volume", f"3PL events fell to {counts[0]} in the last window against a median of {int(base)}."))
        cur.execute("select distinct on (pipeline) pipeline, status, finished_at, error from logi.pipeline_runs order by pipeline, run_id desc")
        for pipeline, status, finished, error in cur.fetchall():
            if status == "failed":
                out.append((f"run:{pipeline}", f"{pipeline} failed: {error or 'no error text'}."))
        cur.execute("select pipeline, max(finished_at) from logi.pipeline_runs where status = 'ok' group by 1")
        for pipeline, last_ok in cur.fetchall():
            if now - last_ok > lim.run_sla:
                out.append((f"stale:{pipeline}", f"{pipeline} has not succeeded since {last_ok:%Y-%m-%d %H:%M} UTC."))
        cur.execute("select pipeline, watermark_ts from logi.load_state where pipeline like 'pg_to_bq:%'")
        for pipeline, wm in cur.fetchall():
            table = pipeline.split(":", 1)[1]
            cur.execute(f"select max(updated_at) from logi.{table}")
            newest = cur.fetchone()[0]
            if newest and wm and newest - wm > lim.lag:
                out.append((f"lag:{table}", f"The warehouse copy of {table} trails the source by {int((newest - wm).total_seconds() // 60)} min."))
    return out


def post(url: str, text: str) -> bool:
    try:
        req = urllib.request.Request(url, data=json.dumps({"text": text}).encode(), method="POST", headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status == 200
    except Exception:
        return False


def run(conn, slack_url: str, now: datetime | None = None, lim: Limits | None = None) -> list[str]:
    now, lim = now or utcnow(), lim or Limits()
    sent = []
    for key, text in check(conn, now, lim):
        if not slack_url:  # no webhook set: say it in the task log and record nothing, so it is posted once one is
            print(f"[pipeline health] {text} (no Slack webhook is set)")
            continue
        with conn.cursor() as cur:
            cur.execute("select last_sent_at from logi.alert_state where alert_key = %s", (key,))
            row = cur.fetchone()
        if row and now - row[0] < lim.cooldown:
            continue
        if post(slack_url, f"[pipeline health] {text}"):
            with conn.cursor() as cur:
                cur.execute("insert into logi.alert_state (alert_key, last_sent_at) values (%s, %s) on conflict (alert_key) do update set last_sent_at = excluded.last_sent_at", (key, now))
            conn.commit()
            sent.append(key)
    return sent


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--slack-url", required=True)
    print(run(connect(), ap.parse_args().slack_url))
