# LIFESPAN: permanent
"""A local SEO audit from files: Business Profile fields, the business's page, a citations list and review dates.

    python scripts/local_seo_audit.py --profile profile.json [--page site.html | --url https://example.com/] [--citations citations.csv] [--reviews reviews.csv]
                                      [--competitor-reviews rival.csv] [--as-of 2026-11-30] [--format text|json]

Checks (app/seo/local_audit.py): GBP completeness against a weighted checklist, name/address/phone consistency between the profile, the page and every citation row (a formatting difference is
separated from a real mismatch), review velocity over 30, 90 and 365 days with the last 90 days against the 90 before, and a "fix first" list. It reads the files it is given. `--url` loads one
public page politely (robots.txt first, one page, no crawling). Nothing here calls Google.

Exit 0: done. Exit 2: it could not run, with the reason on stderr.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.seo import local_audit  # noqa: E402
from app.seo.teardown import FetchRefused, fetch  # noqa: E402


def read(path: str | None) -> str | None:
    return Path(path).read_text(encoding="utf-8-sig") if path else None


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    p.add_argument("--profile", required=True)
    p.add_argument("--page")
    p.add_argument("--url")
    p.add_argument("--citations")
    p.add_argument("--reviews")
    p.add_argument("--competitor-reviews")
    p.add_argument("--as-of", default=date.today().isoformat())
    p.add_argument("--format", choices=("text", "json"), default="text")
    a = p.parse_args(argv)
    try:
        profile = json.loads(Path(a.profile).read_text(encoding="utf-8-sig"))
        html = read(a.page) if a.page else (fetch(a.url) if a.url else None)
        as_of = datetime.strptime(a.as_of, "%Y-%m-%d").date()
        result = local_audit.audit(profile, html, read(a.citations), read(a.reviews), as_of, read(a.competitor_reviews))
    except (OSError, ValueError, FetchRefused) as e:
        print("cannot run: %s" % e, file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2, default=str) if a.format == "json" else local_audit.render(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
