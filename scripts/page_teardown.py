# LIFESPAN: permanent
"""Tear down one public landing page: headline, calls to act, forms and fields, capture steps and tracking tags.

    python scripts/page_teardown.py (--url https://example.com/offer | --file page.html) [--format text|json]

`--url` loads ONE page the polite way: robots.txt first (a disallowed page is refused), a plain user agent, a size cap, no crawling and no JavaScript. `--file` reads a saved page.
The report (app/seo/teardown.py) names the headline and its ad copy style, every button and link that asks for something, each form with its fields, hidden attribution fields and friction,
how a lead can be captured (form, phone, email, booking widget, chat), the tags found in the source, and notes on where the funnel is thin. A form or pixel added by JavaScript is not seen.

Exit 0: done. Exit 2: it could not run, with the reason on stderr.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.seo import teardown  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    src = p.add_mutually_exclusive_group(required=True)
    src.add_argument("--url")
    src.add_argument("--file")
    p.add_argument("--format", choices=("text", "json"), default="text")
    a = p.parse_args(argv)
    try:
        html = teardown.fetch(a.url) if a.url else Path(a.file).read_text(encoding="utf-8-sig")
        result = teardown.teardown(html, a.url or a.file)
    except (OSError, teardown.FetchRefused) as e:
        print("cannot run: %s" % e, file=sys.stderr)
        return 2
    result["notes"] = teardown.prescribe(result)
    print(json.dumps(result, indent=2) if a.format == "json" else teardown.render(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
