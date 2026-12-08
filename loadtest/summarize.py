#!/usr/bin/env python
# LIFESPAN: permanent (reads the saved series files of loadtest/results/ and prints the before and after table)
"""Put two saved series (run_series.ps1 output) side by side: for each concurrency level the median of the repeats for requests per second, p50, p95, p99 and error rate, with every repeat's
requests per second beside it so the spread is visible. Reads only the files; every number printed is copied from them (a median is the middle of the repeats' own numbers).

    python loadtest/summarize.py loadtest/results/before-series.txt loadtest/results/after-series.txt
"""
from __future__ import annotations

import re
import statistics
import sys
from collections import defaultdict


def parse(path: str) -> dict[int, list[dict]]:
    runs: dict[int, list[dict]] = defaultdict(list)
    cur = None
    for line in open(path, encoding="utf-8", errors="replace"):
        m = re.match(r"vus=(\d+) duration=(\d+)s requests=(\d+) rps=([\d.]+) error_rate=([\d.]+)%", line)
        if m:
            cur = {"vus": int(m[1]), "requests": int(m[3]), "rps": float(m[4]), "err": float(m[5])}
            runs[cur["vus"]].append(cur)
            continue
        m = re.match(r"\s+all\s+avg ([\d.]+)\s+p50 ([\d.]+)\s+p95 ([\d.]+)\s+p99 ([\d.]+)", line)
        if m and cur is not None:
            cur.update(avg=float(m[1]), p50=float(m[2]), p95=float(m[3]), p99=float(m[4]))
            continue
        m = re.match(r"\s+cpu seconds over the ([\d.]+) s window: api process ([\d.]+) .*postgres container ([\d.]+)", line)
        if m and cur is not None:
            cur.update(api_cpu=float(m[2]), db_cpu=float(m[3]))
    return runs


def med(rs: list[dict], key: str) -> float:
    return statistics.median(r[key] for r in rs)


def main() -> None:
    before, after = parse(sys.argv[1]), parse(sys.argv[2])
    print("median of the repeats per concurrency level (each repeat 30 s); rps of each repeat in brackets\n")
    print("%-8s %-7s %-34s %8s %8s %8s %8s %9s" % ("clients", "series", "requests/s", "p50 ms", "p95 ms", "p99 ms", "avg ms", "error %"))
    for v in sorted(before):
        for label, data in (("before", before), ("after", after)):
            rs = data.get(v, [])
            if not rs:
                continue
            spread = ", ".join("%.1f" % r["rps"] for r in rs)
            print("%-8d %-7s %-34s %8.1f %8.1f %8.1f %8.1f %9.3f" % (
                v, label, "%.1f [%s]" % (med(rs, "rps"), spread), med(rs, "p50"), med(rs, "p95"), med(rs, "p99"), med(rs, "avg"), med(rs, "err")))
        print()
    print("cpu seconds over each 31 s window, median of the repeats (api = the one uvicorn process, db = the Postgres container)")
    for v in sorted(before):
        for label, data in (("before", before), ("after", after)):
            rs = data.get(v, [])
            if rs:
                print("%-8d %-7s api %5.1f   db %5.1f" % (v, label, med(rs, "api_cpu"), med(rs, "db_cpu")))


if __name__ == "__main__":
    main()
