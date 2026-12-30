"""Apache Beam pipeline over landed event files: validate, dead letter the bad lines, keep the newest row per event id, write NDJSON.

Run with the DirectRunner (in process, on this machine). It is a Beam pipeline in the shape Dataflow runs, but it has NOT been submitted to Dataflow:
that needs a Google Cloud project with billing. The validation is the same `stream_consumer.parse` the Pub/Sub consumer uses, so the batch path and the
stream path accept and reject exactly the same messages.

    python gcp/beam_pipeline.py --input "landed/*.ndjson" --output out/events
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path

import apache_beam as beam
from apache_beam.io import ReadFromText, WriteToText
from apache_beam.pvalue import TaggedOutput

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from stream_consumer import parse  # noqa: E402


class Validate(beam.DoFn):
    def process(self, line: str):
        row, why = parse(line.encode())
        if row is None:
            yield TaggedOutput("dead", json.dumps({"raw": line, "reason": why}, sort_keys=True))
        else:
            row["event_ts"] = row["event_ts"].isoformat()
            yield row


def newest(rows):
    return max(rows, key=lambda r: r["event_ts"])


def build(p, input_glob: str, output_prefix: str):
    parsed = p | "read" >> ReadFromText(input_glob) | "validate" >> beam.ParDo(Validate()).with_outputs("dead", main="good")
    (parsed.good
     | "key" >> beam.Map(lambda r: (r["event_id"], r))
     | "newest per id" >> beam.CombinePerKey(newest)
     | "values" >> beam.Values()
     | "json" >> beam.Map(lambda r: json.dumps(r, sort_keys=True))
     | "write good" >> WriteToText(output_prefix + "_good", file_name_suffix=".ndjson", shard_name_template=""))
    parsed.dead | "write dead" >> WriteToText(output_prefix + "_dead", file_name_suffix=".ndjson", shard_name_template="")


def run(input_glob: str, output_prefix: str) -> None:
    if not output_prefix.startswith("gs://"):
        with beam.Pipeline(runner="DirectRunner") as p:
            build(p, input_glob, output_prefix)
        return
    # In process, Beam finishes a Cloud Storage write by renaming in one batch request, which the storage emulator does not serve: write here, then upload.
    from google.cloud import storage
    bucket, _, prefix = output_prefix[len("gs://"):].partition("/")
    with tempfile.TemporaryDirectory() as tmp:
        local = os.path.join(tmp, "events")
        with beam.Pipeline(runner="DirectRunner") as p:
            build(p, input_glob, local)
        target = storage.Client().bucket(bucket)
        for part in ("_good.ndjson", "_dead.ndjson"):
            target.blob(prefix + part).upload_from_filename(local + part)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", required=True)
    ap.add_argument("--output", required=True)
    a = ap.parse_args()
    run(a.input, a.output)
