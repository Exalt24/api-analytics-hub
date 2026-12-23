"""Stand-in Help Scout and Google reviews servers on 127.0.0.1, for tests and the demo.

Written from the documentation pages named in `helpscout.py` and `google_reviews.py`, not recordings of either vendor. Their own choices, which the
pages do not give: the cursor and page token formats, the error bodies, and how small a page is (`page_size`, so paging is exercised).
"""
from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import parse_qs, urlencode

from app.connectors.fake_http import Answer, FakeHTTP, Seen

_CONVERSATION_TAGS = re.compile(r"^/v2/conversations/([0-9]+)/tags$")
_CUSTOMER = re.compile(r"^/v2/customers/([0-9]+)$")
_V3_PARAMS = {"status", "createdSince", "cursor"}


class FakeHelpScout(FakeHTTP):
    def __init__(self, *, app_id: str = "app", app_secret: str = "secret", page_size: int = 2):
        super().__init__()
        self.app_id, self.app_secret, self.page_size = app_id, app_secret, page_size
        self.issued: list[str] = []
        self.valid: set[str] = set()
        self.conversations: list[dict] = []
        self.customers: dict[int, dict] = {}
        self.tag_names: list[str] = []

    def answer(self, seen: Seen) -> Answer:
        if seen.path == "/v2/oauth2/token" and seen.method == "POST":
            form = {k: v[0] for k, v in parse_qs(seen.body.decode()).items()}
            if form != {"grant_type": "client_credentials", "client_id": self.app_id, "client_secret": self.app_secret}:
                return 401, {}, {"error": "invalid_client"}
            token = "token-%d" % (len(self.issued) + 1)
            self.issued.append(token)
            self.valid.add(token)
            return 200, {}, {"token_type": "bearer", "access_token": token, "expires_in": 172800}
        if seen.headers.get("authorization", "")[len("Bearer "):] not in self.valid:
            return 401, {}, {}
        if seen.method == "GET" and seen.path == "/v3/conversations":
            return self._conversations(seen)
        if seen.method == "GET" and seen.path == "/v2/tags":
            page, size = int(seen.query.get("page", "1")), self.page_size
            rows = [{"name": n} for n in self.tag_names[(page - 1) * size:page * size]]
            total = -(-len(self.tag_names) // size)
            return 200, {}, {"_embedded": {"tags": rows}, "page": {"number": page, "totalPages": total}}
        match = _CUSTOMER.match(seen.path)
        if seen.method == "GET" and match and int(match.group(1)) in self.customers:
            return 200, {}, self.customers[int(match.group(1))]
        match = _CONVERSATION_TAGS.match(seen.path)
        if seen.method == "PUT" and match:
            for row in self.conversations:
                if row["id"] == int(match.group(1)):
                    row["tags"] = [{"tag": t} for t in json.loads(seen.body)["tags"]]
                    return 204, {}, b""
        return 404, {}, {"message": "Not found"}

    def _conversations(self, seen: Seen) -> Answer:
        if set(seen.query) - _V3_PARAMS:  # v3 rejects a v2 name such as page or mailbox
            return 400, {}, {"message": "Bad request"}
        status = seen.query.get("status", "active")
        wanted = {"all": None, "open": {"active", "pending"}}.get(status, {status})
        since = seen.query.get("createdSince", "")
        rows = [r for r in self.conversations if (wanted is None or r["status"] in wanted) and r["createdAt"] > since]
        start = int(seen.query.get("cursor", "0"))
        links: dict[str, Any] = {}
        if start + self.page_size < len(rows):
            query = dict(seen.query, cursor=str(start + self.page_size))
            links["next"] = {"href": "%s/v3/conversations?%s" % (self.url, urlencode(query))}
        body: dict[str, Any] = {"_links": links}
        if rows:
            body["_embedded"] = {"conversations": rows[start:start + self.page_size]}
        return 200, {}, body


class FakeReviews(FakeHTTP):
    def __init__(self, *, token: str = "google-token", location: str = "accounts/1/locations/2", page_size: int = 2):
        super().__init__()
        self.token, self.location, self.page_size = token, location, page_size
        self.reviews: list[dict] = []

    def answer(self, seen: Seen) -> Answer:
        def error(code: int, status: str) -> Answer:
            return code, {}, {"error": {"code": code, "message": "stand-in", "status": status}}

        if seen.headers.get("authorization") != "Bearer " + self.token:
            return error(401, "UNAUTHENTICATED")
        base = "/v4/%s/reviews" % self.location
        if seen.method == "GET" and seen.path == base:
            start = int(seen.query.get("pageToken", "0"))
            size = min(int(seen.query.get("pageSize", "50")), self.page_size)
            body: dict[str, Any] = {}
            if self.reviews:
                body["reviews"] = self.reviews[start:start + size]
                body["totalReviewCount"] = len(self.reviews)
            if start + size < len(self.reviews):
                body["nextPageToken"] = str(start + size)
            return 200, {}, body
        if seen.method == "PUT" and seen.path.startswith(base + "/") and seen.path.endswith("/reply"):
            name = seen.path[len("/v4/"):-len("/reply")]
            for review in self.reviews:
                if review["name"] == name:
                    review["reviewReply"] = {"comment": json.loads(seen.body)["comment"], "reviewReplyState": "PENDING"}
                    return 200, {}, review["reviewReply"]
        return error(404, "NOT_FOUND")
