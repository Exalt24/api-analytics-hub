"""Stand-ins for the calls in app/orchestration/promo_campaign.py. They are written from the vendors' reference pages and are not the vendors.

INVENTED here: the ids, the error wording, and the report numbers (set by the test). The `global.title_tag` and `global.description_tag` metafield keys are Shopify's usual SEO
convention, which the articleCreate page does not spell out.
"""
from __future__ import annotations

import itertools
import json
from typing import Any

from .fake_http import Answer, FakeHTTP, Seen
from .klaviyo_fake import FakeKlaviyo

CREATE_PATHS = {"/api/segments": ("segment", ("name", "definition")), "/api/flows": ("flow", ("name", "definition")),
                "/api/campaigns": ("campaign", ("definition", "audiences", "messages")), "/api/campaign-variations": ("campaign-variation", ("definition",))}


class FakeKlaviyoMarketing(FakeKlaviyo):
    def __init__(self, **kw: Any):
        super().__init__(**kw)
        self.created: dict[str, list[dict[str, Any]]] = {"segment": [], "flow": [], "campaign": [], "campaign-variation": []}
        self.patched: list[dict[str, Any]] = []
        self.report: dict[str, float] = {}
        self._made = itertools.count(1)

    def answer(self, seen: Seen) -> Answer:
        authorised = seen.headers.get("authorization") == "Klaviyo-API-Key " + self.key and seen.headers.get("revision")
        if authorised and seen.method == "POST" and seen.path in CREATE_PATHS:
            kind, needed = CREATE_PATHS[seen.path]
            data = json.loads(seen.body or b"{}").get("data") or {}
            attributes = data.get("attributes") or {}
            if data.get("type") != kind or any(not attributes.get(n) for n in needed):
                return self._errors(400, "Invalid input.", "%s needs %s." % (kind, ", ".join(needed)))
            new_id = "%s-%d" % (kind, next(self._made))
            self.created[kind].append(attributes)
            return 201, {}, {"data": {"type": kind, "id": new_id}}
        if authorised and seen.method == "GET" and seen.path.startswith("/api/campaigns/") and seen.path.endswith("/campaign-messages"):
            return 200, {}, {"data": [{"type": "campaign-message", "id": "message-1"}]}
        if authorised and seen.method == "PATCH" and seen.path.startswith("/api/campaign-variations/"):
            self.patched.append(json.loads(seen.body)["data"]["attributes"])
            return 200, {}, {"data": {"type": "campaign-variation", "id": seen.path.rsplit("/", 1)[1]}}
        if authorised and seen.method == "POST" and seen.path == "/api/campaign-values-reports":
            attributes = json.loads(seen.body)["data"]["attributes"]
            if not all(attributes.get(n) for n in ("statistics", "timeframe", "conversion_metric_id")):
                return self._errors(400, "Invalid input.", "statistics, timeframe and conversion_metric_id are required.")
            rows = [{"statistics": {n: self.report[n] for n in attributes["statistics"] if n in self.report}}] if self.report else []
            return 200, {}, {"data": {"type": "campaign-values-report", "attributes": {"results": rows}}}
        return super().answer(seen)


class FakeShopBlog(FakeHTTP):
    def __init__(self, token: str = "stand-in-shop-token", blog_id: str = "gid://shopify/Blog/1"):
        super().__init__()
        self.token, self.blog_id, self.articles = token, blog_id, []

    def answer(self, seen: Seen) -> Answer:
        if seen.headers.get("x-shopify-access-token") != self.token:
            return 401, {}, {"errors": "Invalid API key or access token"}
        article = json.loads(seen.body)["variables"]["article"]
        error = None
        if article.get("blogId") != self.blog_id:
            error = {"code": "NOT_FOUND", "field": ["article", "blogId"], "message": "Blog not found"}
        elif any(a["handle"] == article.get("handle") for a in self.articles):
            error = {"code": "TAKEN", "field": ["article", "handle"], "message": "Handle has already been taken"}
        if error:
            return 200, {}, {"data": {"articleCreate": {"article": None, "userErrors": [error]}}}
        self.articles.append(article)
        made = {"id": "gid://shopify/Article/%d" % len(self.articles), "handle": article["handle"], "isPublished": article["isPublished"]}
        return 200, {}, {"data": {"articleCreate": {"article": made, "userErrors": []}}}


class FakeNotionCalendar(FakeHTTP):
    def __init__(self, token: str = "stand-in-notion-token"):
        super().__init__()
        self.token, self.pages = token, []

    def answer(self, seen: Seen) -> Answer:
        if seen.headers.get("authorization") != "Bearer " + self.token or not seen.headers.get("notion-version"):
            return 401, {}, {"object": "error", "code": "unauthorized"}
        body = json.loads(seen.body)
        if seen.path != "/v1/pages" or body.get("parent", {}).get("type") != "data_source_id":
            return 400, {}, {"object": "error", "code": "validation_error"}
        self.pages.append(body["properties"])
        return 200, {}, {"object": "page", "id": "page-%d" % len(self.pages)}
