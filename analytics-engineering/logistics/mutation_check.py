"""Break each guard in a temporary copy of this folder and require the tests to go red. A guard whose removal leaves the suite green is not tested.

    python analytics-engineering/logistics/mutation_check.py     (needs the local Postgres, like the tests)
"""
from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
MUTATIONS = [
    ("webhook_receiver.py", "not hmac.compare_digest(sig, sign(secret, ts, body))", "False", "signature check removed"),
    ("webhook_receiver.py", "abs(time.time() - int(ts)) > MAX_SKEW_SECONDS", "False", "stale timestamp check removed"),
    ("webhook_receiver.py", "            shipment.apply(delivery_id, status, at)\n", "            shipment.status, shipment.updated_at = status, at\n", "shipment status may move backwards"),
    ("webhook_receiver.py", "if d.get(\"reason\") == \"pick\" and int(d[\"qty\"]) < 0:", "if False:", "the receiver lets a pick take stock below zero"),
    ("webhook_receiver.py", "on conflict (delivery_id) do nothing", "on conflict (delivery_id) do update set tenant_id = excluded.tenant_id", "redelivery overwrites instead of being detected"),
    ("webhook_receiver.py", "                        conn.rollback()\n                        return self._reply(200, {\"status\": \"duplicate\"})", "                        pass", "duplicate is projected a second time"),
    ("pg_to_bq.py", "            sink.merge(spec, rows)  # may raise: the watermark below has not moved yet", "            pass", "rows never reach the sink"),
    ("monitor.py", "if row and now - row[0] < lim.cooldown:", "if False:", "cooldown removed"),
    ("monitor.py", "if post(slack_url, f\"[pipeline health] {text}\"):", "if (post(slack_url, f\"[pipeline health] {text}\") or True):", "a failed post is recorded as sent"),
    ("monitor.py", "if now - newest > lim.fresh:", "if False:", "freshness check removed"),
    ("stream_consumer.py", "        sink.merge(SPECS[\"stream_events\"], rows)  # raises on failure, before any ack is returned", "        pass", "valid events are acked without being loaded"),
    ("common.py", "when l.ledger_on_hand = w.on_hand then 'match'", "when true then 'match'", "variances reported as matches"),
    ("domain/shipping.py", "        if event_id in self.applied:\n            return []\n", "", "a redelivered event is applied again"),
    ("domain/shipping.py", "if self.updated_at is not None and at < self.updated_at:", "if False:", "a late event overwrites a newer status"),
    ("domain/shipping.py", "        if new_status not in LEGAL[self.status]:\n            raise IllegalTransition(f\"{self.status} -> {new_status}\")\n", "", "an illegal status jump is accepted"),
    ("domain/inventory.py", "        if qty > self.on_hand:", "        if False:", "a pick can take stock below zero"),
    ("domain/inventory.py", "        if movement_id in self.seen:\n            return False\n", "", "a movement id is counted every time it arrives"),
    ("domain/acl.py", "CARRIER_STATUS[str(payload[\"status\"]).upper()]", "CARRIER_STATUS.get(str(payload[\"status\"]).upper(), \"in_transit\")", "an unknown carrier status is guessed"),
    ("data_products/contract_check.py", "elif actual[name] != col[\"type\"]:", "elif False:", "a changed column type passes the contract"),
    ("data_products/contract_check.py", "if not c[\"nullable\"]:", "if False:", "nulls in a not-null column pass the contract"),
    ("k8s/logistics.yaml", "concurrencyPolicy: Forbid", "concurrencyPolicy: Allow", "the loader CronJob may overlap itself"),
    ("k8s/logistics.yaml", "readOnlyRootFilesystem: true", "readOnlyRootFilesystem: false", "a container gets a writable root filesystem"),
]


def main() -> int:
    survived = 0
    for fname, old, new, label in MUTATIONS:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp) / "logistics"
            shutil.copytree(HERE, work, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache"))
            (work.parent / "alerts").mkdir()
            shutil.copy(HERE.parent / "alerts" / "fake_slack.py", work.parent / "alerts")
            src = (work / fname).read_text(encoding="utf-8")
            if old not in src:
                print(f"STALE  {label}: the text to break is not in {fname}")
                survived += 1
                continue
            (work / fname).write_text(src.replace(old, new, 1), encoding="utf-8")
            r = subprocess.run([sys.executable, "-m", "pytest", str(work), "-q", "-x", "-p", "no:cacheprovider", "--ignore", str(work / "test_stream_emulator.py"), "--ignore", str(work / "gcp")],
                               capture_output=True, text=True)
            red = r.returncode != 0
            survived += not red
            print(f"{'KILLED ' if red else 'SURVIVED'} {label}")
    print(f"{len(MUTATIONS) - survived} of {len(MUTATIONS)} breakages turned the suite red")
    return 1 if survived else 0


if __name__ == "__main__":
    sys.exit(main())
