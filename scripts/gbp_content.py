"""Posts and review replies for several Google Business Profiles.

    python scripts/gbp_content.py demo --out DIR                                 made-up businesses and reviews against a stand-in on 127.0.0.1
    python scripts/gbp_content.py plan --db gbp.db --config businesses.json --start 2027-01-04 [--days 30]
    python scripts/gbp_content.py calendar --db gbp.db [--business KEY]
    python scripts/gbp_content.py approve --db gbp.db --by "Name" 1 2 3          also: reject --by "Name" ID, edit --by "Name" ID --text "..."
    python scripts/gbp_content.py run --db gbp.db                                publish what is due, then read and answer reviews
    python scripts/gbp_content.py queue --db gbp.db                              the reviews waiting for a person, and the notification record
    python scripts/gbp_content.py reply --db gbp.db --by "Name" --review accounts/1/locations/2/reviews/x [--text "..."]
    python scripts/gbp_content.py page --db gbp.db --out calendar.html

`run` and `reply` call Google and need the business.manage scope. Give GBP_CLIENT_ID, GBP_CLIENT_SECRET and GBP_REFRESH_TOKEN (or GBP_TOKEN_FILE) and each
run makes its own access token, which is what a run on a clock needs; GBP_ACCESS_TOKEN still works for the hour it lasts. GBP_API_BASE_URL points them
at a stand-in instead. Nothing here has been run against Google (docs/GBP_CONTENT_SOURCES.md).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import tempfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.connectors import env_access  # noqa: E402
from app.connectors.base import ConnectorError  # noqa: E402
from app.connectors.renewal import GOOGLE, Grant  # noqa: E402
from app.gbp_content import citations, health, posts, render, reviews  # noqa: E402
from app.gbp_content.drafting import Business, Offering, TemplateDrafter  # noqa: E402
from app.gbp_content.fakes import FakeBusinessProfile  # noqa: E402
from app.gbp_content.posts_client import LocalPostsClient  # noqa: E402
from app.gbp_content.store import Store  # noqa: E402
from app.support.google_reviews import BASE_URL, GoogleReviewsClient  # noqa: E402

EXAMPLE = ROOT / "examples" / "gbp_content" / "businesses.json"


def load_businesses(path: Path) -> list[Business]:
    rows = json.loads(path.read_text(encoding="utf-8-sig"))["businesses"]
    return [Business(**dict(row, offerings=tuple(Offering(*o) for o in row["offerings"]))) for row in rows]


def clients(token: str, base_url: str, renewing: Grant | None = None):
    def signed(client):
        if renewing is not None:
            client.sign_with(renewing)
        return client

    def posts_for(business: Business) -> LocalPostsClient:
        return signed(LocalPostsClient(location=business.location, access_token=token, base_url=base_url))

    def reviews_for(business: Business) -> GoogleReviewsClient:
        return signed(GoogleReviewsClient(location=business.location, access_token=token, base_url=base_url))

    return posts_for, reviews_for


async def run_once(store: Store, token: str, base_url: str, now: datetime, renewing: Grant | None = None) -> None:
    posts_for, reviews_for = clients(token, base_url, renewing)
    published = await posts.publish_due(store, posts_for, now=now)
    print("posts: %d published, %d already there, %d unconfirmed, %d held, %d missed" % (
        len(published.published), len(published.adopted), len(published.unconfirmed), len(published.held), len(published.missed)))
    answered = await reviews.sync_reviews(store, reviews_for, TemplateDrafter(), now=now)
    print("reviews: %d replied to, %d queued, %d escalated" % (len(answered.sent), len(answered.queued), len(answered.escalated)))
    for problem in published.errors + answered.errors:
        print("problem: " + problem, file=sys.stderr)
    # Replace this print with an email or chat webhook: a record stays undelivered until the call returns.
    store.deliver(now, lambda n: print("notify: %s %s %s (%s)" % (n["business"], n["kind"], n["ref"], n["reason"])))


def demo(out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    database = out / "gbp_demo.db"
    database.unlink(missing_ok=True)
    start = date(2027, 1, 4)
    clock = [datetime(2027, 1, 4, 9, 0, tzinfo=timezone.utc)]
    businesses = load_businesses(EXAMPLE)

    def stored(location: str, ident: str, stars: str, comment: str) -> dict:
        row = {"name": "%s/reviews/%s" % (location, ident), "starRating": stars, "createTime": "2027-01-03T12:00:00Z",
               "reviewer": {"displayName": "Made Up Reviewer " + ident}}
        if comment:
            row["comment"] = comment
        return row

    with Store(database) as store, FakeBusinessProfile([b.location for b in businesses], now=lambda: clock[0]) as server:
        bakery, cycles, garden = (b.location for b in businesses)
        server.review_sets[bakery] += [stored(bakery, "r1", "FIVE", "Lovely bread and friendly staff."),
                                       stored(bakery, "r2", "THREE", "Fine, though the queue was long."),
                                       stored(bakery, "r3", "FIVE", "Great cake but it gave my son an allergic reaction.")]
        server.review_sets[cycles] += [stored(cycles, "r4", "FIVE", "Brilliant, quick repair."),
                                       stored(cycles, "r5", "ONE", "I was charged twice and want a refund.")]
        server.review_sets[garden] += [stored(garden, "r6", "FIVE", ""),
                                       stored(garden, "r7", "TWO", "I will be speaking to my solicitor about the fence panel.")]
        for business in businesses:
            store.add_business(business)
            made, gaps = posts.plan(store, TemplateDrafter(), business.key, start)
            print("planned %d drafts for %s, %d dates left empty" % (len(made), business.name, len(gaps)))

        print("\n== publish before anybody approves ==")
        asyncio.run(run_once(store, server.token, server.url, clock[0]))
        print("posts on the stand-in profile: %d" % sum(len(v) for v in server.posts.values()))

        for row in store.rows("SELECT id FROM post WHERE day <= ?", (start + timedelta(days=2)).isoformat()):
            posts.approve(store, row["id"], "Demo Approver", now=clock[0])
        print("\n== first three days approved; the answer to the first send is lost ==")
        server.after_create.append("drop")
        asyncio.run(run_once(store, server.token, server.url, clock[0]))

        print("\n== run again twenty minutes later ==")
        clock[0] += timedelta(minutes=20)
        asyncio.run(run_once(store, server.token, server.url, clock[0]))
        print("posts on the stand-in profile: %d (three businesses, one date due)" % sum(len(v) for v in server.posts.values()))

        print("\n== calendar (first 4 dates) ==")
        print(render.calendar_text(store, limit=4))
        print("\n== waiting for a person ==")
        print(render.queue_text(store))
        print("\n== listing check (a made up location record with no description or services) ==")
        record = {"title": businesses[0].name, "categories": {"primaryCategory": {"name": "categories/gcid:bakery"}}, "phoneNumbers": {"primaryPhone": "000"},
                  "websiteUri": "https://example.com", "regularHours": {"periods": [{}]}}
        for gap in health.listing_gaps(store, businesses[0].key, record, today=clock[0].date()):
            print("%s: %s" % (businesses[0].name, gap))
        print("\n== citations (two made up directory rows) ==")
        master = {"name": businesses[0].name, "address": "12 North Street", "phone": "020 7946 0000"}
        rows = [dict(master, directory="Yell", status="live", phone="020 7946 0001"), dict(master, directory="Bing", status="submitted")]
        print("\n".join(citations.citation_problems(master, rows)))
        print(citations.status_counts(rows))
        print("\n== notification record ==")
        print(render.notifications_text(store))
        page = out / "calendar.html"
        page.write_text(render.page_html(store), encoding="utf-8")
        print("\npage: %s\ndatabase: %s" % (page, database))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("demo").add_argument("--out", type=Path, default=Path(tempfile.gettempdir()) / "gbp_content_demo")
    for name in ("plan", "calendar", "approve", "reject", "edit", "run", "queue", "reply", "page"):
        command = sub.add_parser(name)
        command.add_argument("--db", type=Path, required=True)
        if name == "plan":
            command.add_argument("--config", type=Path, required=True)
            command.add_argument("--start", type=date.fromisoformat, required=True)
            command.add_argument("--days", type=int, default=30)
        if name == "calendar":
            command.add_argument("--business")
        if name in ("approve", "reject", "edit", "reply"):
            command.add_argument("--by", required=True)
        if name == "approve":
            command.add_argument("ids", type=int, nargs="+")
        if name in ("reject", "edit"):
            command.add_argument("id", type=int)
        if name == "edit":
            command.add_argument("--text", required=True)
        if name == "reply":
            command.add_argument("--review", required=True)
            command.add_argument("--text")
        if name == "page":
            command.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)

    if args.command == "demo":
        demo(args.out)
        return 0
    if args.command != "plan" and not args.db.exists():
        parser.error("%s does not exist; make it with plan" % args.db)
    now = datetime.now(timezone.utc)
    env = os.environ
    with Store(args.db) as store:
        try:
            if args.command == "plan":
                for business in load_businesses(args.config):
                    store.add_business(business)
                    made, gaps = posts.plan(store, TemplateDrafter(), business.key, args.start, days=args.days)
                    print("%s: %d new drafts%s" % (business.key, len(made), "".join(", no draft for %s" % d for d in gaps)))
            elif args.command == "calendar":
                print(render.calendar_text(store, args.business))
            elif args.command == "approve":
                for post_id in args.ids:
                    posts.approve(store, post_id, args.by, now=now)
                    print("approved %d" % post_id)
            elif args.command == "reject":
                posts.reject(store, args.id, args.by, now=now)
                print("rejected %d" % args.id)
            elif args.command == "edit":
                posts.edit(store, args.id, args.text, args.by, now=now)
                print("post %d changed; it is a draft until approved" % args.id)
            elif args.command == "queue":
                print(render.queue_text(store))
                print("\n" + render.notifications_text(store))
            elif args.command == "page":
                args.out.write_text(render.page_html(store), encoding="utf-8")
                print("wrote %s" % args.out)
            else:
                renewing = env_access.grant(GOOGLE, "GBP", env)
                token = renewing.current() if renewing else env.get("GBP_ACCESS_TOKEN")
                if not token:
                    parser.error("set GBP_ACCESS_TOKEN, or %s" % env_access.ways(GOOGLE, "GBP"))
                base_url = env.get("GBP_API_BASE_URL") or BASE_URL
                if args.command == "run":
                    asyncio.run(run_once(store, token, base_url, now, renewing))
                else:
                    row = store.one("SELECT business FROM review WHERE name = ?", args.review)
                    if row is None:
                        raise ValueError("%r is not held" % args.review)
                    client = clients(token, base_url, renewing)[1](store.business(row["business"]))

                    async def send() -> None:
                        try:
                            await reviews.approve_reply(store, client, args.review, args.by, now=now, text=args.text)
                        finally:
                            await client.aclose()

                    asyncio.run(send())
                    print("reply sent")
        except (ValueError, ConnectorError) as exc:
            print("refused: %s" % exc, file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
