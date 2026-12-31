"""A stand-in for the Graph API's Page feed and comment edges, written from the pages saved in docs/vendor-contract/meta-marketing (read 2026-12-10). It is not Meta.

It speaks what those pages describe, under `/v26.0`: `GET /{page}/feed` (limit up to 100, an `after` cursor), `GET /{object}/comments` (`filter` toplevel or stream, `limit`, `after`; the object is a
post or a comment), `GET /{comment}`, `POST /{object}/comments` with `message` (answers `{"id"}`), `POST /{comment}` with `is_hidden` (answers `{"success": true}`) and `DELETE /{comment}`
(answers `{"success": true}`). A throttle (`throttle(n, minutes, code)`) answers a throttle code with an `X-Business-Use-Case-Usage` header naming `estimated_time_to_regain_access`; code 80001 is the
Page-level one the comment page lists. `webhook_body` builds a Page `feed` notification and `webhook_headers` signs it the way the webhook page says (`X-Hub-Signature-256: sha256=` and the HMAC-SHA256 of
the raw body with the app secret).

INVENTED by this stand-in, because the saved pages do not say: the HTTP status of an error (400), the shape of a `feed` change's `value` (`item`, `verb`, `comment_id`, `post_id`, `parent_id`, `message`,
`from`, `created_time`), the read fields `message`, `from`, `created_time` and `is_hidden` of a comment, the cursor format, the message texts and id numbers, that the second DELETE of a comment answers
error 100, and that a replayed reply makes a second comment (the pages name no idempotency key).
"""
from __future__ import annotations

import itertools
import json
import re
from typing import Any
from urllib.parse import parse_qs

from .fake_http import Answer, FakeHTTP, Seen

TOKEN = "stand-in-page-token"
PAGE_ID = "100200300400"
APP_SECRET = "stand-in-app-secret"
VERIFY_TOKEN = "stand-in-verify-token"
VERSION = "v26.0"


class FakeMetaPage(FakeHTTP):
    def __init__(self, token: str = TOKEN, page_id: str = PAGE_ID):
        super().__init__()
        self.token, self.page_id = token, page_id
        self._ids = itertools.count(500000000000001)
        self.posts: dict[str, dict[str, Any]] = {}
        self.comments: dict[str, dict[str, Any]] = {}
        self._throttle: list[tuple[int, float]] = []
        #: Comment ids whose hide is refused with a permissions error (200).
        self.deny_hide: set[str] = set()
        #: Post ids whose comment list is refused: with a permissions error (200), or with the Page rate limit (80001).
        self.deny_read: set[str] = set()
        self.throttle_read: set[str] = set()
        #: The next n writes are APPLIED and then their answer is dropped.
        self.lose_answers = 0
        #: (call_count percent, minutes to regain) sent in the usage header of every success; None sends no header.
        self.usage: tuple[float, float] | None = None
        self.created_replies: list[str] = []

    # -- world
    def add_post(self, message: str = "A post") -> str:
        pid = "%s_%d" % (self.page_id, next(self._ids))
        self.posts[pid] = {"id": pid, "message": message, "created_time": "2026-12-01T00:00:00+0000"}
        return pid

    def add_comment(self, object_id: str, message: str, from_id: str = "9001", *, hidden: bool = False) -> str:
        parent = object_id if object_id in self.comments else None
        post_id = self.comments[object_id]["post_id"] if parent else object_id
        cid = "%s_%d" % (post_id.split("_")[-1], next(self._ids))
        self.comments[cid] = {"id": cid, "post_id": post_id, "parent": parent, "message": message, "from_id": from_id, "is_hidden": hidden,
                              "created_time": "2026-12-02T00:00:00+0000"}
        return cid

    def throttle(self, times: int = 1, minutes: float = 1.0, code: int = 17) -> None:
        self._throttle.extend([(code, minutes)] * times)

    def replies_by_page(self, comment_id: str) -> list[dict[str, Any]]:
        return [c for c in self.comments.values() if c["parent"] == comment_id and c["from_id"] == self.page_id]

    # -- webhook helpers
    def webhook_body(self, *comment_ids: str, verb: str = "add") -> bytes:
        changes = []
        for cid in comment_ids:
            c = self.comments[cid]
            changes.append({"field": "feed", "value": {"item": "comment", "verb": verb, "comment_id": cid, "post_id": c["post_id"], "parent_id": c["parent"] or c["post_id"],
                                                         "message": c["message"], "from": {"id": c["from_id"], "name": "Someone"}, "created_time": 1764633600}})
        return json.dumps({"object": "page", "entry": [{"id": self.page_id, "time": 1764633600, "changes": changes}]}, separators=(",", ":")).encode("utf-8")

    # -- plumbing
    def _handle(self, seen: Seen):
        result = super()._handle(seen)
        if self.lose_answers and seen.method in ("POST", "DELETE") and result[0] == 200:
            self.lose_answers -= 1
            return 0, {}, b"", True
        if result[0] == 200 and self.usage and not result[1]:
            usage = {"1234": [{"type": "pages", "call_count": self.usage[0], "total_cputime": 1, "total_time": 1, "estimated_time_to_regain_access": self.usage[1]}]}
            return result[0], {"X-Business-Use-Case-Usage": json.dumps(usage)}, result[2], result[3]
        return result

    @staticmethod
    def _error(code: int, message: str, headers: dict[str, str] | None = None) -> Answer:
        err = {"message": message, "type": "OAuthException" if code in (190, 200) else "GraphMethodException", "code": code, "fbtrace_id": "STANDIN"}
        return 400, headers or {}, {"error": err}

    def _shape(self, c: dict[str, Any]) -> dict[str, Any]:
        out: dict[str, Any] = {"id": c["id"], "message": c["message"], "created_time": c["created_time"], "from": {"id": c["from_id"], "name": "Someone"}, "is_hidden": c["is_hidden"],
                               "can_comment": True}
        out["permalink_url"] = "https://www.facebook.com/%s" % c["id"]
        if c["parent"]:
            out["parent"] = {"id": c["parent"]}
        return out

    def answer(self, seen: Seen) -> Answer:
        form = {k: v[0] for k, v in parse_qs(seen.body.decode("utf-8"), keep_blank_values=True).items()} if seen.body else {}
        if (seen.query.get("access_token") or form.get("access_token")) != self.token:
            return self._error(190, "Invalid OAuth access token.")
        if self._throttle:
            code, minutes = self._throttle.pop(0)
            usage = {"1234": [{"type": "pages", "call_count": 100, "total_cputime": 25, "total_time": 25, "estimated_time_to_regain_access": minutes}]}
            return self._error(code, "(#%d) Calls to this api have exceeded the rate limit." % code, {"X-Business-Use-Case-Usage": json.dumps(usage)})
        prefix = "/" + VERSION
        if not seen.path.startswith(prefix + "/"):
            return self._error(100, "Unknown path components: %s" % seen.path)
        path = seen.path[len(prefix):]
        if path == "/%s/feed" % self.page_id and seen.method == "GET":
            return self._paged(list(self.posts.values()), seen, lambda p: p)
        m = re.fullmatch(r"/([\w]+)/comments", path)
        if m and seen.method == "GET":
            return self._list_comments(m.group(1), seen)
        if m and seen.method == "POST":
            return self._create(m.group(1), form)
        m = re.fullmatch(r"/([\w]+)", path)
        if m and seen.method == "GET" and m.group(1) in self.comments:
            return 200, {}, self._shape(self.comments[m.group(1)])
        if m and seen.method == "POST":
            return self._update(m.group(1), form)
        if m and seen.method == "DELETE":
            return self._delete(m.group(1))
        return self._error(100, "Unsupported request")

    def _paged(self, rows: list[dict[str, Any]], seen: Seen, shape) -> Answer:
        limit = int(seen.query.get("limit", "25"))
        if limit > 100:
            return self._error(100, "Please reduce the amount of data you're asking for (limit must not exceed 100).")
        start = int(seen.query.get("after", "0") or 0)
        page = rows[start:start + max(limit, 1)]
        out: dict[str, Any] = {"data": [shape(r) for r in page]}
        end = start + len(page)
        out["paging"] = {"cursors": {"before": str(start), "after": str(end)}}
        if end < len(rows):
            out["paging"]["next"] = "https://graph.facebook.com/%s%s?after=%d" % (VERSION, seen.path[len(VERSION) + 1:], end)
        return 200, {}, out

    def _list_comments(self, object_id: str, seen: Seen) -> Answer:
        if object_id in self.deny_read:
            return self._error(200, "(#200) Requires pages_read_user_content permission to read the object")
        if object_id in self.throttle_read:
            return self._error(80001, "(#80001) Calls to this api have exceeded the rate limit.")
        if object_id in self.posts:
            rows = [c for c in self.comments.values() if c["post_id"] == object_id and (seen.query.get("filter") == "stream" or c["parent"] is None)]
        elif object_id in self.comments:
            rows = [c for c in self.comments.values() if c["parent"] == object_id]
        else:
            return self._error(100, "Unsupported get request. Object with ID '%s' does not exist." % object_id)
        return self._paged(rows, seen, self._shape)

    def _create(self, object_id: str, form: dict[str, str]) -> Answer:
        if object_id not in self.posts and object_id not in self.comments:
            return self._error(100, "Unsupported post request. Object with ID '%s' does not exist." % object_id)
        if not form.get("message"):
            return self._error(100, "(#100) One of the following parameters is required: message, attachment_id, attachment_url, attachment_share_url, source")
        cid = self.add_comment(object_id, form["message"], self.page_id)
        self.created_replies.append(cid)
        return 200, {}, {"id": cid}

    def _update(self, cid: str, form: dict[str, str]) -> Answer:
        if cid not in self.comments:
            return self._error(100, "Unsupported post request. Object with ID '%s' does not exist." % cid)
        if cid in self.deny_hide:
            return self._error(200, "(#200) Requires pages_manage_engagement permission to manage the object")
        if form.get("is_hidden") not in ("true", "false"):
            return self._error(100, "Invalid parameter")
        self.comments[cid]["is_hidden"] = form["is_hidden"] == "true"
        return 200, {}, {"success": True}

    def _delete(self, cid: str) -> Answer:
        if cid not in self.comments:
            return self._error(100, "Unsupported delete request. Object with ID '%s' does not exist." % cid)
        for child in [c["id"] for c in self.comments.values() if c["parent"] == cid]:
            self.comments.pop(child, None)
        del self.comments[cid]
        return 200, {}, {"success": True}
