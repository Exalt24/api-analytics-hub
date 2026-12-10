#!/usr/bin/env python
# LIFESPAN: permanent
"""Run app/orchestration/google_docs.py against the REAL Google Docs and Drive APIs with a scratch document in the account whose token file GOOGLE_TOKEN_FILE names, and write what happened to a dated file.

    python scripts/google_docs_live_check.py --out docs/test-runs/2026-12-10-google-docs-live.txt

It makes one document with a time-stamped title, appends a heading and two paragraphs (one with an emoji and a CJK word, so the UTF-16 index arithmetic is exercised for real), appends again to a document that
now ends in a half-closed paragraph, reads the document back and compares it with what was written, exports it to PDF, then moves it to the Drive trash and reads `trashed` back. The trash step runs even
when an earlier step fails. The access token is made from the refresh token by one POST to the token endpoint and is never printed; the file records counts, styles and sizes, not the account or the document id.
"""
from __future__ import annotations

import argparse
import json
import platform
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import httpx  # noqa: E402

from app.orchestration.google_docs import GoogleDocsClient, Heading, Paragraph, full_text, u16len  # noqa: E402
from app.secret_files import GOOGLE_TOKEN  # noqa: E402


def access_token() -> str:
    data = json.loads(GOOGLE_TOKEN.read())
    response = httpx.post(data.get("token_uri") or "https://oauth2.googleapis.com/token", timeout=30.0, data={
        "grant_type": "refresh_token", "refresh_token": data["refresh_token"], "client_id": data["client_id"], "client_secret": data["client_secret"]})
    response.raise_for_status()
    return response.json()["access_token"]


def main(out: Path) -> int:
    stamp = datetime.now(timezone.utc)
    lines = ["Google Docs client against the real Google Docs and Drive APIs", "run on %s, python %s, a scratch document in a personal Google account (moved to the trash at the end)" % (stamp.strftime("%Y-%m-%d %H:%M UTC"), platform.python_version()), ""]
    client = GoogleDocsClient(access_token())
    doc_id = None
    ok = True
    try:
        ref = client.create("api-analytics-hub scratch %s" % stamp.strftime("%Y%m%d-%H%M%S"))
        doc_id = ref.id
        lines.append("create: ok, title kept as sent: %s" % (ref.title.startswith("api-analytics-hub scratch ")))
        empty = client.read(doc_id)
        lines.append("a new document reads back as %r (one empty paragraph expected)" % (empty,))
        first = [Heading("Quarterly check", 1), Paragraph("Orders 😄 shipped: 日本語 and café."), Heading("Next steps", 2)]
        r1 = client.append(doc_id, first)
        second = [Paragraph("Second append after a closed paragraph."), Heading("Last", 3), Paragraph("end 🎉")]
        r2 = client.append(doc_id, second)
        want = [("HEADING_1", "Quarterly check"), ("NORMAL_TEXT", "Orders 😄 shipped: 日本語 and café."), ("HEADING_2", "Next steps"), ("NORMAL_TEXT", "Second append after a closed paragraph."),
                ("HEADING_3", "Last"), ("NORMAL_TEXT", "end 🎉")]
        got = client.read(doc_id)
        same = got[:len(want)] == want
        lines += ["append 1: attempts %d, indexes %d to %d (UTF-16 units; the emoji line is %d units for %d characters)" % (r1.attempts, r1.start, r1.end, u16len(first[1].text), len(first[1].text)),
                  "append 2: attempts %d, indexes %d to %d" % (r2.attempts, r2.start, r2.end),
                  "read back: %d paragraphs, the %d written ones equal what was sent, styles included: %s" % (len(got), len(want), same),
                  "text units %d, the body's end index %d" % (u16len(full_text(client.get(doc_id))), client.get(doc_id)["body"]["content"][-1]["endIndex"]),
                  "trailing paragraph after the last append: %r" % (got[len(want):],)]
        ok = ok and same
        pdf = client.export_pdf(doc_id)
        lines.append("PDF export: %d bytes, starts with %%PDF-: %s" % (len(pdf), pdf.startswith(b"%PDF-")))
    except Exception as err:  # noqa: BLE001 - recorded, and the trash step below still runs
        ok = False
        lines.append("FAILED: %s: %s" % (type(err).__name__, str(err)[:300]))
    finally:
        if doc_id:
            try:
                lines.append("moved to the Drive trash, `trashed` read back as true: %s" % client.trash(doc_id))
            except Exception as err:  # noqa: BLE001
                ok = False
                lines.append("TRASH FAILED: %s: %s" % (type(err).__name__, str(err)[:300]))
    lines += ["", "RESULT: %s" % ("every step ran on the real Google APIs and matched" if ok else "a step failed, see above")]
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    return 0 if ok else 1


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True, type=Path)
    sys.exit(main(ap.parse_args().out))
