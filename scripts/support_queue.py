"""Print the support queue, most urgent first.

    python scripts/support_queue.py --demo                       stand-in servers on 127.0.0.1 with sample tickets and reviews
    python scripts/support_queue.py --weights weights.json       HELPSCOUT_APP_ID and HELPSCOUT_APP_SECRET; add
                                                                 GBP_REVIEWS_LOCATION (accounts/1/locations/2) for reviews, with GBP_ACCESS_TOKEN or
                                                                 GBP_CLIENT_ID, GBP_CLIENT_SECRET and GBP_REFRESH_TOKEN (or GBP_TOKEN_FILE)

`weights.json` is an object of tag name to points, for example {"site-down": 100, "billing": 30}. It only reads: no tag is changed, no reply posted.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.connectors import env_access  # noqa: E402
from app.connectors.renewal import GOOGLE  # noqa: E402
from app.support.fakes import FakeHelpScout, FakeReviews  # noqa: E402
from app.support.google_reviews import GoogleReviewsClient  # noqa: E402
from app.support.helpscout import HelpScoutClient  # noqa: E402
from app.support.priority import build_queue, unknown_tags  # noqa: E402

DEMO_WEIGHTS = {"site-down": 100, "checkout": 60, "billing": 30}


async def show(helpscout: HelpScoutClient, reviews: GoogleReviewsClient | None, weights: dict[str, int]) -> None:
    try:
        for tag in unknown_tags(weights, await helpscout.tags()):
            print("warning: no tag named %r in this account" % tag, file=sys.stderr)
        for item in await build_queue(helpscout, reviews, tag_weights=weights, now=datetime.now(timezone.utc)):
            ref = "#" + item.ref if item.kind == "conversation" else "review " + item.ref.rsplit("/", 1)[-1]
            print("%4d  %-14s %s  [%s]" % (item.score, ref, item.title[:60], ", ".join(item.reasons)))
    finally:
        await helpscout.aclose()
        if reviews is not None:
            await reviews.aclose()


def demo() -> None:
    def ago(hours: int) -> str:
        return (datetime.now(timezone.utc) - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")

    def ticket(ident: int, subject: str, customer: int, tags: list[str], hours: int, status: str = "active") -> dict:
        return {"id": ident, "number": 100 + ident, "subject": subject, "status": status, "createdAt": ago(hours),
                "primaryCustomer": {"id": customer}, "tags": [{"tag": t} for t in tags],
                "customerWaitingSince": {"time": ago(hours)}}

    with FakeHelpScout() as hs, FakeReviews() as gr:
        hs.tag_names = list(DEMO_WEIGHTS)
        hs.conversations = [
            ticket(1, "Header colour looks off", 11, [], 50),
            ticket(2, "Site is showing a white screen", 12, ["site-down"], 2),
            ticket(3, "Card payments failing at checkout", 13, ["checkout", "billing"], 5),
            ticket(4, "Invoice question", 11, ["billing"], 20),
            ticket(5, "Old ticket, solved", 11, ["billing"], 200, status="closed"),
        ]
        gr.reviews = [
            {"name": gr.location + "/reviews/abc", "starRating": "ONE", "comment": "Nobody has replied to my email", "createTime": ago(30),
             "reviewer": {"displayName": "Sample Reviewer"}},
            {"name": gr.location + "/reviews/def", "starRating": "FIVE", "createTime": ago(10), "reviewer": {"isAnonymous": True}},
        ]
        asyncio.run(show(HelpScoutClient(app_id="app", app_secret="secret", base_url=hs.url),
                         GoogleReviewsClient(location=gr.location, access_token=gr.token, base_url=gr.url), DEMO_WEIGHTS))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--demo", action="store_true")
    parser.add_argument("--weights", type=Path)
    args = parser.parse_args()
    if args.demo:
        demo()
        return 0
    if args.weights is None:
        parser.error("give --weights or --demo")
    env = os.environ
    reviews = None
    if env.get("GBP_REVIEWS_LOCATION"):
        renewing = env_access.grant(GOOGLE, "GBP", env)
        reviews = GoogleReviewsClient(location=env["GBP_REVIEWS_LOCATION"], access_token=renewing.current() if renewing else env["GBP_ACCESS_TOKEN"])
        if renewing:
            reviews.sign_with(renewing)
    helpscout = HelpScoutClient(app_id=env["HELPSCOUT_APP_ID"], app_secret=env["HELPSCOUT_APP_SECRET"])
    asyncio.run(show(helpscout, reviews, json.loads(args.weights.read_text(encoding="utf-8-sig"))))
    return 0


if __name__ == "__main__":
    sys.exit(main())
