# LIFESPAN: permanent (the repo's own breakage check for the support clients and queue, run in CI)
"""Breaks app/support/ one hand-made fault at a time and requires tests/test_support_queue.py to go red for each.

THIS EDITS the files IN PLACE and writes the original bytes back after each fault. Run it in a copy of the repository, never in a tree a sync
might commit, and check `git diff` afterwards.

    python tests/mutation_check_support.py --check-targets      only confirm every fault finds its text
    python tests/mutation_check_support.py                      every fault
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SUITE = "tests/test_support_queue.py"

# (name, file under app/support, old text, new text)
FAULTS = [
    ("only the first conversation page read", "helpscout.py", 'url = ((body.get("_links") or {}).get("next") or {}).get("href")', "url = None"),
    ("token sent to another host", "helpscout.py", "if urlsplit(url)[:2] != urlsplit(self._base)[:2]:", "if False:"),
    ("expired token not renewed", "helpscout.py", "            if not fresh:\n                await self._sign_in()", "            pass"),
    ("rate limit header ignored", "helpscout.py", '"X-RateLimit-Retry-After"', '"Retry-After"'),
    ("only the first tag page read", "helpscout.py", "if page >= min(total, MAX_PAGES):", "if True:"),
    ("old tags dropped on add", "helpscout.py", "merged = list(conversation.tags)", "merged = []"),
    ("history window not sent", "helpscout.py", 'params["createdSince"]', 'params["ignored"]'),
    ("only the first review page read", "google_reviews.py", 'token = body.get("nextPageToken") or ""', 'token = ""'),
    ("rejected reply counts as answered", "google_reviews.py", ' and reply.get("reviewReplyState") != "REJECTED"', ""),
    ("reply to another location allowed", "google_reviews.py", ' or not review_name.startswith(self.location + "/reviews/")', ""),
    ("long reply allowed", "google_reviews.py", "MAX_REPLY_BYTES = 4096", "MAX_REPLY_BYTES = 999999"),
    ("closed tickets queued", "priority.py", "if c.status not in OPEN_STATUSES:", "if False:"),
    ("waiting not capped", "priority.py", "HOUR_CAP = 72", "HOUR_CAP = 100000"),
    ("history not capped", "priority.py", "HISTORY_CAP = 5, 25", "HISTORY_CAP = 5, 9999"),
    ("ticket counted in its own history", "priority.py", " - {c.id}", ""),
    ("spam counted as history", "priority.py", ' and past.status != "spam"', ""),
    ("old tickets counted as history", "priority.py", " and past.created_at >= earliest", ""),
    ("answered review queued", "priority.py", "if r.answered or", "if"),
    ("lowest score first", "priority.py", "(-i.score, i.since", "(i.score, i.since"),
    ("newest wins a tie", "priority.py", "i.since, i.kind", "-i.since.timestamp(), i.kind"),
    ("tag case matters", "priority.py", "tag.casefold(): weight", "tag: weight"),
]


def run_suite() -> int:
    return subprocess.run([sys.executable, "-B", "-m", "pytest", SUITE, "-q", "-x", "-p", "no:cacheprovider"], cwd=ROOT,
                          capture_output=True, timeout=120).returncode


def main() -> int:
    originals = {name: (ROOT / "app" / "support" / name).read_bytes() for _, name, _, _ in FAULTS}
    texts = {name: raw.decode("utf-8").replace("\r\n", "\n") for name, raw in originals.items()}
    missing = [fault for fault, name, old, _ in FAULTS if texts[name].count(old) != 1]
    if missing:
        print("faults whose text was not found exactly once:", missing)
        return 2
    if "--check-targets" in sys.argv:
        print("every fault found its text")
        return 0
    if run_suite() != 0:
        print("the tests do not pass before any fault is made")
        return 2
    survived = []
    for fault, name, old, new in FAULTS:
        target = ROOT / "app" / "support" / name
        try:
            target.write_bytes(texts[name].replace(old, new).encode("utf-8"))
            # pytest exit 1 is "tests failed"; a collection or syntax error (2 and up) would not show that a test catches anything.
            caught = run_suite() == 1
        finally:
            target.write_bytes(originals[name])
        print("%s  %s" % ("caught  " if caught else "SURVIVED", fault))
        if not caught:
            survived.append(fault)
    print("%d of %d faults caught" % (len(FAULTS) - len(survived), len(FAULTS)))
    return 1 if survived else 0


if __name__ == "__main__":
    import mutation_tree
    sys.exit(mutation_tree.run(main, __file__))
