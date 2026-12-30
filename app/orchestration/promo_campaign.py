"""A timed store promotion: a Klaviyo segment, flow and campaign, the campaign's numbers read back, a Shopify blog article with its SEO fields, and the team's campaign calendar in Notion.

Written from the Klaviyo reference pages for Create Segment, Create Flow, Create Campaign and Query Campaign Values, Shopify's `articleCreate` mutation and Notion's Create a page, and
tested against app/connectors/promo_fake.py, a stand-in that follows those pages. The segment, flow and campaign shapes were then run against a free Klaviyo test account
(docs/klaviyo-test-account.md); the campaign's audience, message and variation fields follow what that account accepted.
"""
from __future__ import annotations

from datetime import date, timedelta
from typing import Any

import httpx

from .errors import ApiError
from .klaviyo import KlaviyoClient

#: Lengths search results usually show before cutting. A house rule of this module, not a Shopify limit.
MAX_SEO_TITLE, MAX_SEO_DESCRIPTION = 60, 160

ARTICLE_CREATE = """mutation CreateArticle($article: ArticleCreateInput!) {
  articleCreate(article: $article) { article { id handle isPublished } userErrors { code field message } }
}"""


class KlaviyoMarketing(KlaviyoClient):
    """Creates are sent once: a lost answer raises OutcomeUnknown, so a segment, flow or campaign is never made twice by a retry."""

    def _create(self, path: str, kind: str, attributes: dict[str, Any]) -> str:
        response = self._send("POST", path, body={"data": {"type": kind, "attributes": attributes}})
        try:
            return str(response.json()["data"]["id"])
        except (ValueError, KeyError, TypeError) as exc:
            raise ApiError(response.status_code, ["the answer holds no %s id" % kind]) from exc

    def create_segment(self, name: str, condition_groups: list[dict[str, Any]]) -> str:
        if not name or not condition_groups:
            raise ValueError("a segment needs a name and at least one condition group")
        return self._create("/api/segments", "segment", {"name": name, "definition": {"condition_groups": condition_groups}})

    def create_flow(self, name: str, triggers: list[dict[str, Any]], actions: list[dict[str, Any]]) -> str:
        if not triggers or not actions:
            raise ValueError("a flow needs a trigger and at least one action")
        entry = actions[0].get("temporary_id") or actions[0].get("id")
        return self._create("/api/flows", "flow", {"name": name, "definition": {"triggers": triggers, "actions": actions, "entry_action_id": entry}})

    def create_campaign(self, name: str, segment_ids: list[str]) -> str:
        """A draft. The API refuses a campaign with no audience, and the message has to name the audience it belongs to."""
        if not name or not segment_ids:
            raise ValueError("a campaign needs a name and at least one audience")
        return self._create("/api/campaigns", "campaign", {
            "definition": {"name": name},
            "audiences": [{"temporary_id": "audience-1", "name": name, "included": list(segment_ids)}],
            "messages": [{"audience_temporary_id": "audience-1"}]})

    def add_campaign_email(self, campaign_id: str, *, subject: str, preview_text: str, from_email: str, from_label: str, template_id: str) -> str:
        """The subject, sender and template sit on a variation of the campaign's message. The template is set by an update after the variation exists."""
        messages = self._send("GET", "/api/campaigns/%s/campaign-messages" % campaign_id, idempotent=True)
        try:
            message_id = messages.json()["data"][0]["id"]
        except (ValueError, KeyError, TypeError, IndexError) as exc:
            raise ApiError(messages.status_code, ["the campaign holds no message"]) from exc
        definition = {"name": "Variation A", "details": {"channel": "email", "subject": subject, "preview_text": preview_text,
                                                         "from_email": from_email, "from_label": from_label}}
        response = self._send("POST", "/api/campaign-variations", body={"data": {
            "type": "campaign-variation", "attributes": {"definition": definition},
            "relationships": {"campaign-message": {"data": {"type": "campaign-message", "id": message_id}}}}})
        try:
            variation_id = str(response.json()["data"]["id"])
        except (ValueError, KeyError, TypeError) as exc:
            raise ApiError(response.status_code, ["the answer holds no campaign-variation id"]) from exc
        definition["details"]["template_id"] = template_id
        self._send("PATCH", "/api/campaign-variations/%s" % variation_id, body={"data": {
            "type": "campaign-variation", "id": variation_id, "attributes": {"definition": definition}}}, idempotent=True)
        return variation_id

    def campaign_values(self, campaign_id: str, conversion_metric_id: str, *, timeframe: str = "last_30_days",
                        statistics: tuple[str, ...] = ("open_rate", "click_rate", "conversion_value")) -> dict[str, float]:
        body = {"data": {"type": "campaign-values-report", "attributes": {
            "statistics": list(statistics), "timeframe": {"key": timeframe}, "conversion_metric_id": conversion_metric_id,
            "filter": 'equals(campaign_id,"%s")' % campaign_id}}}
        response = self._send("POST", "/api/campaign-values-reports", body=body, idempotent=True)
        try:
            results = response.json()["data"]["attributes"]["results"]
            return dict(results[0]["statistics"]) if results else {}
        except (ValueError, KeyError, TypeError, IndexError) as exc:
            raise ApiError(response.status_code, ["the report holds no results"]) from exc


def review(stats: dict[str, float], *, open_floor: float = 0.30, click_floor: float = 0.02) -> list[str]:
    """What to change before the next send. The floors are this module's defaults; set them from the store's own history."""
    if not stats:
        return ["no numbers yet: check that the campaign was sent"]
    notes = []
    if stats.get("open_rate", 0) < open_floor:
        notes.append("open rate under target: test a new subject line and check the segment")
    if stats.get("click_rate", 0) < click_floor:
        notes.append("click rate under target: move the offer and its button higher in the email")
    if not stats.get("conversion_value"):
        notes.append("no revenue attributed: check the discount code and the landing page link")
    return notes


class ShopifyBlog:
    def __init__(self, token: str, endpoint: str, *, transport: httpx.BaseTransport | None = None):
        self._endpoint = endpoint
        self._client = httpx.Client(transport=transport, timeout=20, headers={"X-Shopify-Access-Token": token})

    def create_article(self, blog_id: str, title: str, body_html: str, author: str, *, handle: str, seo_title: str, seo_description: str, publish: bool = False) -> str:
        """Creates a hidden draft unless `publish` is true. The SEO title and description go in the `global` metafields a theme reads for the page head."""
        if len(seo_title) > MAX_SEO_TITLE or len(seo_description) > MAX_SEO_DESCRIPTION:
            raise ValueError("the SEO title or description is longer than a search result shows")
        article = {"blogId": blog_id, "title": title, "body": body_html, "author": {"name": author}, "handle": handle, "isPublished": publish,
                   "metafields": [{"namespace": "global", "key": "title_tag", "type": "single_line_text_field", "value": seo_title},
                                  {"namespace": "global", "key": "description_tag", "type": "single_line_text_field", "value": seo_description}]}
        response = self._client.post(self._endpoint, json={"query": ARTICLE_CREATE, "variables": {"article": article}})
        if response.status_code != 200:
            raise ApiError(response.status_code, [response.text[:200]])
        payload = response.json()
        result = (payload.get("data") or {}).get("articleCreate") or {}
        errors = [e.get("message", "") for e in (result.get("userErrors") or []) + (payload.get("errors") or [])]
        if errors or not result.get("article"):
            raise ApiError(response.status_code, errors or ["no article in the answer"])
        return str(result["article"]["id"])


def launch_plan(start: date) -> list[tuple[str, date]]:
    """The preparation calendar for a 72 hour promotion that opens on `start`."""
    return [(name, start + timedelta(days=offset)) for name, offset in (
        ("Offer, discount code and segment agreed", -7), ("Landing page and emails built", -5), ("Test links, code, flow and checkout", -2),
        ("Hand the live URL to the ads owner", -1), ("Launch", 0), ("Last day reminder", 2), ("Close the offer and read the numbers", 3))]


class NotionCalendar:
    def __init__(self, token: str, data_source_id: str, *, base_url: str = "https://api.notion.com", transport: httpx.BaseTransport | None = None):
        self._data_source = data_source_id
        self._client = httpx.Client(base_url=base_url, transport=transport, timeout=20, headers={"Authorization": "Bearer " + token, "Notion-Version": "2026-03-11"})

    def add_task(self, name: str, due: date, campaign: str) -> str:
        response = self._client.post("/v1/pages", json={"parent": {"type": "data_source_id", "data_source_id": self._data_source}, "properties": {
            "Name": {"title": [{"type": "text", "text": {"content": name}}]}, "Due": {"date": {"start": due.isoformat()}},
            "Campaign": {"rich_text": [{"type": "text", "text": {"content": campaign}}]}}})
        if response.status_code != 200:
            raise ApiError(response.status_code, [response.text[:200]])
        return str(response.json()["id"])

    def add_plan(self, campaign: str, start: date) -> list[str]:
        return [self.add_task(name, due, campaign) for name, due in launch_plan(start)]
