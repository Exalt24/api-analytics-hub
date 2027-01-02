# LIFESPAN: permanent (the repo's own breakage check for the post calendar and review queue)
"""Breaks app/gbp_content/ one hand-made fault at a time and requires tests/test_gbp_content.py to go red for each.

THIS EDITS the files IN PLACE and writes the original bytes back after each fault. Run it in a copy of the repository, never in a tree a sync
might commit, and check `git diff` afterwards.

    python tests/mutation_check_gbp_content.py --check-targets      only confirm every fault finds its text
    python tests/mutation_check_gbp_content.py                      every fault
    python tests/mutation_check_gbp_content.py --only 0:20          a slice of the list, to run it in pieces
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SUITE = "tests/test_gbp_content.py"

# (name, file under app, old text, new text)
FAULTS = [
    # -- publishing once
    ("create retried after a server error", "gbp_content/posts_client.py", "        if http != 200:\n            raise OutcomeUnknown",
     "        if http != 200:\n            response = await self._client.post(self._url, json=payload, headers=self._headers())\n            raise OutcomeUnknown"),
    ("server error read as a refusal", "gbp_content/posts_client.py", "if 400 <= http < 500 and http != 408:", "if 400 <= http and http != 408:"),
    ("only the first page of posts read", "gbp_content/posts_client.py", 'token = body.get("nextPageToken") or ""', 'token = ""'),
    ("claim not saved before sending", "gbp_content/posts.py", "SET status = 'publishing', attempt_at", "SET status = 'approved', attempt_at"),
    ("claim not conditional", "gbp_content/posts.py", "attempt_token = ? WHERE id = ? AND status = 'approved' AND text = ?",
     "attempt_token = ? WHERE id = ? AND text = ?"),
    ("claim ignores a changed text", "gbp_content/posts.py", "attempt_token = ? WHERE id = ? AND status = 'approved' AND text = ?",
     "attempt_token = ? WHERE id = ? AND status = 'approved' AND ? IS NOT NULL"),
    ("resent without waiting", "gbp_content/posts.py", "SETTLE = timedelta(minutes=15)", "SETTLE = timedelta(0)"),
    ("never resent", "gbp_content/posts.py", "run.now - datetime.fromisoformat(row[\"attempt_at\"]) >= settle", "False"),
    ("profile not consulted", "gbp_content/posts.py", "        others = self.unclaimed()\n", "        others = []\n"),
    ("similar post on the profile ignored", "gbp_content/posts.py", 'if too_close(row["text"], [p.summary', 'if False and too_close(row["text"], [p.summary'),
    ("sent before its date", "gbp_content/posts.py", "status = 'approved' AND day <= ? ORDER BY", "status = 'approved' AND ? IS NOT NULL ORDER BY"),
    ("old posts sent late", "gbp_content/posts.py", "if (today - date.fromisoformat(row[\"day\"])).days > grace_days:", "if False:"),
    ("UTC date for every business", "gbp_content/posts.py", "today = now.astimezone(ZoneInfo(business.timezone)).date()", "today = now.date()"),
    ("throttled send left unconfirmed", "gbp_content/posts.py", 'store.change(release, "not sent: %s" % exc.code, row["id"], token)', "pass"),
    ("rejected post counted as published", "gbp_content/posts.py", 'status = "failed" if remote.state == "REJECTED" else "published"', 'status = "published"'),
    ("later rejection missed", "gbp_content/posts.py", 'if state.get(row["remote_name"]) == "REJECTED":', "if False:"),
    # -- approval and duplicates
    ("anonymous approval", "gbp_content/posts.py", "if not by or not by.strip():\n        raise ValueError(\"name the person doing this\")", "if False:\n        pass"),
    ("edit keeps the approval", "gbp_content/posts.py", "SET text = ?, status = 'draft'", "SET text = ?, status = status"),
    ("published post editable", "gbp_content/posts.py", 'if row["status"] in ("publishing", "published", "rejected"):', "if False:"),
    # Widening the publisher's row query to drafts is not listed: the claim repeats `status = 'approved'`, so that change alone sends nothing.
    ("anything can be approved", "gbp_content/posts.py", 'if row["status"] != "draft":', "if False:"),
    ("duplicates accepted", "gbp_content/guard.py", "SIMILARITY_LIMIT = 0.5", "SIMILARITY_LIMIT = 1.01"),
    ("business names counted", "gbp_content/guard.py", 'low = low.replace(term, " ")', "pass"),
    ("phone numbers allowed", "gbp_content/guard.py", "if _PHONE.search(", "if False and _PHONE.search("),
    ("email allowed", "gbp_content/guard.py", "if _EMAIL.search(text):", "if False:"),
    ("rejected draft proposed again", "gbp_content/posts.py", 'store.rows("SELECT text FROM post")]', "store.rows(\"SELECT text FROM post WHERE status <> 'rejected'\")]"),
    # -- reviews
    ("low stars not escalated", "gbp_content/reviews.py", "if stars <= 2:", "if stars <= 0:"),
    ("legal words ignored", "gbp_content/reviews.py", 'escalate = ["%s wording" % label for label, pattern in ESCALATE.items() if',
     'escalate = ["%s wording" % label for label, pattern in ESCALATE.items() if label != "legal" and'),
    ("safety words ignored", "gbp_content/reviews.py", 'escalate = ["%s wording" % label for label, pattern in ESCALATE.items() if',
     'escalate = ["%s wording" % label for label, pattern in ESCALATE.items() if label != "safety" and'),
    ("complaint words ignored", "gbp_content/reviews.py", 'escalate = ["%s wording" % label for label, pattern in ESCALATE.items() if',
     'escalate = ["%s wording" % label for label, pattern in ESCALATE.items() if label != "complaint" and'),
    ("3 stars sent", "gbp_content/reviews.py", "if stars == 3:", "if False:"),
    ("reservations ignored", "gbp_content/reviews.py", 'if _matches(HEDGE, text) or "n\'t" in text:', "if False:"),
    ("no positive word needed", "gbp_content/reviews.py", "if not _matches(POSITIVE, text):", "if False:"),
    ("old reviews answered", "gbp_content/reviews.py", "elif now - review.created_at > MAX_AUTO_AGE:", "elif False:"),
    ("second refusal not recorded", "gbp_content/posts.py", 'dedupe="%s %s" % (words, reason))', "dedupe=reason)"),
    ("opening hours read as a phone number", "gbp_content/guard.py", '_PHONE.search(_DATE_OR_HOURS.sub(" ", text))', "_PHONE.search(text)"),
    ("once escalated forgotten", "gbp_content/reviews.py", 'if row["ever_escalated"]:', "if False:"),
    ("escalation not sticky in the store", "gbp_content/reviews.py", "ever_escalated = 1", "ever_escalated = 0"),
    ("no record of an escalation", "gbp_content/reviews.py", 'store.notify(now, business.key, "escalation"', '(lambda *a, **k: None)(now, business.key, "escalation"'),
    ("sent with no consent", "gbp_content/reviews.py", "elif not business.auto_reply_consent_by.strip():", "elif False:"),
    ("model draft sent alone", "gbp_content/reviews.py", "elif not draft.auto_safe:", "elif False:"),
    ("earlier reply overwritten", "gbp_content/reviews.py", 'elif review.answered or row["replied_by"]:', "elif False:"),
    ("rewrite not noticed", "gbp_content/reviews.py", 'elif row["version"] != seen:', "elif False:"),
    ("rejected reply not escalated", "gbp_content/reviews.py", 'if review.reply_state == "REJECTED":  # never', "if False:  # never"),
    ("reply state not read", "support/google_reviews.py", 'reply_state=str((reply or {}).get("reviewReplyState") or ""),', 'reply_state="",'),
    ("sending retried for ever", "gbp_content/reviews.py", 'if row["failures"] + 1 >= MAX_SEND_FAILURES:', "if False:"),
    ("content kept past the limit", "gbp_content/reviews.py", "RETENTION = timedelta(days=29)", "RETENTION = timedelta(days=60)"),
    ("approval of a changed review", "gbp_content/reviews.py", ' or version(current.stars, current.comment) != row["version"]', ""),
    ("approval over a hand reply", "gbp_content/reviews.py", 'if current.answered and not row["replied_by"]:', "if False:"),
    ("undelivered record dropped", "gbp_content/store.py", "            except Exception:  # noqa: BLE001 - a broken notifier must not stop the other records\n                continue",
     "            except Exception:  # noqa: BLE001 - a broken notifier must not stop the other records\n                pass"),
    ("page not escaped", "gbp_content/render.py", '"<td>%s</td>" % escape(cell)', '"<td>%s</td>" % cell'),
]


def run_suite() -> int:
    return subprocess.run([sys.executable, "-B", "-m", "pytest", SUITE, "-q", "-x", "-p", "no:cacheprovider"], cwd=ROOT,
                          capture_output=True, timeout=300).returncode


def main() -> int:
    originals = {name: (ROOT / "app" / name).read_bytes() for _, name, _, _ in FAULTS}
    texts = {name: raw.decode("utf-8").replace("\r\n", "\n") for name, raw in originals.items()}
    missing = [fault for fault, name, old, new in FAULTS if texts[name].count(old) != 1 or old == new]
    if missing:
        print("faults whose text was not found exactly once:", missing)
        return 2
    if "--check-targets" in sys.argv:
        print("every one of %d faults found its text" % len(FAULTS))
        return 0
    chosen = FAULTS
    if "--only" in sys.argv:
        first, last = sys.argv[sys.argv.index("--only") + 1].split(":")
        chosen = FAULTS[int(first):int(last)]
    if run_suite() != 0:
        print("the tests do not pass before any fault is made")
        return 2
    survived = []
    for fault, name, old, new in chosen:
        target = ROOT / "app" / name
        try:
            target.write_bytes(texts[name].replace(old, new).encode("utf-8"))
            # pytest exit 1 is "tests failed"; a collection or syntax error (2 and up) would not show that a test catches anything.
            caught = run_suite() == 1
        finally:
            target.write_bytes(originals[name])
        print("%s  %s" % ("caught  " if caught else "SURVIVED", fault), flush=True)
        if not caught:
            survived.append(fault)
    print("%d of %d faults caught" % (len(chosen) - len(survived), len(chosen)))
    return 1 if survived else 0


if __name__ == "__main__":
    import mutation_tree
    sys.exit(mutation_tree.run(main, __file__))
