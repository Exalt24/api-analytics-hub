"""Cloud Storage landing step: write a batch of events as NDJSON under a dated prefix and read it back.

Layout: gs://<bucket>/events/dt=YYYY-MM-DD/<batch id>.ndjson. A landed file is never rewritten (a batch id is written once, a repeat write of the same id
is refused), so a later step can always re-read exactly what arrived. Runs against a Cloud Storage endpoint chosen by the environment:
STORAGE_EMULATOR_HOST points the client at the fake-gcs-server emulator (what the tests use); with nothing set it would talk to the real service,
which needs a project with billing and was not used here.
"""
from __future__ import annotations

import json
from datetime import date


def blob_name(day: date, batch_id: str, prefix: str = "events") -> str:
    return f"{prefix}/dt={day.isoformat()}/{batch_id}.ndjson"


def land_batch(client, bucket: str, day: date, batch_id: str, rows: list[dict]) -> str:
    from google.api_core.exceptions import PreconditionFailed
    blob = client.bucket(bucket).blob(blob_name(day, batch_id))
    body = "\n".join(json.dumps(r, sort_keys=True) for r in rows) + "\n"
    try:
        blob.upload_from_string(body, content_type="application/x-ndjson", if_generation_match=0)  # 0: only if the object does not exist yet
    except PreconditionFailed as e:
        raise FileExistsError(f"batch {batch_id} for {day} is already landed") from e
    return f"gs://{bucket}/{blob.name}"


def read_day(client, bucket: str, day: date, prefix: str = "events") -> list[str]:
    """All NDJSON lines landed for a day, in blob name order."""
    out = []
    for blob in sorted(client.list_blobs(bucket, prefix=f"{prefix}/dt={day.isoformat()}/"), key=lambda b: b.name):
        out += [ln for ln in blob.download_as_text().splitlines() if ln.strip()]
    return out
