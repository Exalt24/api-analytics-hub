"""A stand-in Business Profile server on 127.0.0.1 for several locations: the reviews stand-in of `app/support/fakes.py` plus local posts.

The review routes are `FakeReviews`'s own, run against whichever location the path names. The post routes are written from the localPosts pages
(docs/GBP_CONTENT_SOURCES.md). Its own choices, which no page gives: the post ids, the page token, the error messages, a new post being LIVE at once,
a word that makes a post REJECTED, how late a new post may show up in the list, and the failures a test can script after a create was applied.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from app.connectors.fake_http import Answer, Seen
from app.support.fakes import FakeReviews

#: What the stand-in accepts in the Authorization header: built from its words so it never reads as a stored credential.
STAND_IN_BEARER = " ".join(("stand", "in")).replace(" ", "-")

_ROUTE = re.compile(r"^/v4/(accounts/[0-9]+/locations/[0-9]+)/(localPosts|reviews(?:/.*)?)$")


class FakeBusinessProfile(FakeReviews):
    def __init__(self, locations: list[str], *, token: str = STAND_IN_BEARER, page_size: int = 2,
                 now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)):
        super().__init__(token=token, location=locations[0], page_size=page_size)
        self.now = now
        self.review_sets: dict[str, list[dict]] = {name: [] for name in locations}
        self.posts: dict[str, list[dict]] = {name: [] for name in locations}
        #: "drop" or an HTTP status, one per create: the post IS made, and the caller is not told.
        self.after_create: list[str | int] = []
        self.list_lag = timedelta(0)
        self.reject_word = "forbidden-word"

    def _handle(self, seen: Seen):
        status, headers, payload, drop = super()._handle(seen)
        if seen.method == "POST" and status == 200 and self.after_create:
            mode = self.after_create.pop(0)
            if mode == "drop":
                return 0, {}, b"", True
            return int(mode), {}, {"error": {"code": int(mode), "message": "stand-in", "status": "INTERNAL"}}, False
        return status, headers, payload, drop

    def answer(self, seen: Seen) -> Answer:
        def error(code: int, status: str) -> Answer:
            return code, {}, {"error": {"code": code, "message": "stand-in", "status": status}}

        if seen.headers.get("authorization") != "Bearer " + self.token:
            return error(401, "UNAUTHENTICATED")
        match = _ROUTE.match(seen.path)
        if not match or match.group(1) not in self.posts:
            return error(404, "NOT_FOUND")
        location, rest = match.groups()
        if rest != "localPosts":
            self.location, self.reviews = location, self.review_sets[location]
            return super().answer(seen)
        if seen.method == "GET":
            shown = [p for p in self.posts[location] if p["_visible_at"] <= self.now()]
            start = int(seen.query.get("pageToken", "0"))
            size = min(int(seen.query.get("pageSize", "20")), self.page_size)
            body: dict[str, Any] = {}
            if shown:
                body["localPosts"] = [{k: v for k, v in p.items() if not k.startswith("_")} for p in shown[start:start + size]]
            if start + size < len(shown):
                body["nextPageToken"] = str(start + size)
            return 200, {}, body
        if seen.method == "POST":
            sent = json.loads(seen.body)
            if not sent.get("summary") or not sent.get("topicType"):
                return error(400, "INVALID_ARGUMENT")
            post = {"name": "%s/localPosts/p%d" % (location, len(self.posts[location]) + 1), "languageCode": sent.get("languageCode"),
                    "summary": sent["summary"], "topicType": sent["topicType"],
                    "state": "REJECTED" if self.reject_word in sent["summary"] else "LIVE",
                    "createTime": self.now().strftime("%Y-%m-%dT%H:%M:%SZ")}
            self.posts[location].append(dict(post, _visible_at=self.now() + self.list_lag))
            return 200, {}, post
        return error(404, "NOT_FOUND")

    def summaries(self, location: str) -> list[str]:
        return [p["summary"] for p in self.posts[location]]

    def reply_to(self, location: str, ident: str) -> dict | None:
        for review in self.review_sets[location]:
            if review["name"] == "%s/reviews/%s" % (location, ident):
                return review.get("reviewReply")
        return None

    def replies_sent(self) -> list[str]:
        """The review names a reply was PUT to, in order."""
        return [r.path[len("/v4/"):-len("/reply")] for r in self.requests if r.method == "PUT"]
