"""The promotion clients against the stand-ins in app/connectors/promo_fake.py."""
from __future__ import annotations

import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.connectors.fake_http import Fault  # noqa: E402
from app.connectors.klaviyo_fake import API_KEY  # noqa: E402
from app.connectors.promo_fake import FakeKlaviyoMarketing, FakeNotionCalendar, FakeShopBlog  # noqa: E402
from app.orchestration.errors import ApiError, OutcomeUnknown  # noqa: E402
from app.orchestration.promo_campaign import KlaviyoMarketing, NotionCalendar, ShopifyBlog, launch_plan, review  # noqa: E402

GROUPS = [{"conditions": [{"type": "profile-group-membership", "is_member": True, "group_ids": ["L1"]}]}]


def test_segment_flow_campaign_and_report():
    with FakeKlaviyoMarketing() as server:
        client = KlaviyoMarketing(API_KEY, server.url)
        client.create_segment("Lapsed", GROUPS)
        client.create_flow("Win back", [{"type": "list", "id": "L1"}], [{"temporary_id": "email-1", "type": "send-email"}])
        campaign = client.create_campaign("Offer", ["S1"])
        sent = server.created["campaign"][0]
        assert sent["audiences"][0]["included"] == ["S1"]
        assert sent["messages"][0]["audience_temporary_id"] == sent["audiences"][0]["temporary_id"]
        client.add_campaign_email(campaign, subject="Hello", preview_text="Soon", from_email="a@example.com", from_label="Store", template_id="T1")
        assert "template_id" not in server.created["campaign-variation"][0]["definition"]["details"]
        assert server.patched[0]["definition"]["details"]["template_id"] == "T1"
        assert server.created["flow"][0]["definition"]["entry_action_id"] == "email-1"
        assert client.campaign_values(campaign, "metric") == {}
        server.report = {"open_rate": 0.5, "click_rate": 0.04, "conversion_value": 120.0}
        assert client.campaign_values(campaign, "metric") == server.report


def test_a_create_with_a_lost_answer_is_not_sent_again():
    with FakeKlaviyoMarketing() as server:
        server.faults.append(Fault(200, drop=True))
        with pytest.raises(OutcomeUnknown):
            KlaviyoMarketing(API_KEY, server.url, sleep=lambda s: None).create_campaign("Offer", ["S1"])
        assert len(server.requests) == 1


def test_a_campaign_with_no_audience_is_refused_before_it_is_sent():
    with FakeKlaviyoMarketing() as server:
        with pytest.raises(ValueError):
            KlaviyoMarketing(API_KEY, server.url).create_campaign("Offer", [])
        assert server.requests == []


def test_an_article_is_a_hidden_draft_with_its_seo_fields():
    with FakeShopBlog() as server:
        blog = ShopifyBlog(server.token, server.url)
        kw = dict(handle="a", seo_title="Title", seo_description="Description")
        blog.create_article(server.blog_id, "A", "<p>a</p>", "Team", **kw)
        saved = server.articles[0]
        assert saved["isPublished"] is False
        assert [(m["key"], m["value"]) for m in saved["metafields"]] == [("title_tag", "Title"), ("description_tag", "Description")]
        with pytest.raises(ApiError):
            blog.create_article(server.blog_id, "A again", "<p>a</p>", "Team", **kw)
        with pytest.raises(ValueError):
            blog.create_article(server.blog_id, "B", "<p>b</p>", "Team", handle="b", seo_title="x" * 61, seo_description="y")


def test_the_campaign_calendar_holds_every_step_in_date_order():
    with FakeNotionCalendar() as server:
        NotionCalendar(server.token, "ds", base_url=server.url).add_plan("Offer", date(2027, 1, 15))
        dates = [p["Due"]["date"]["start"] for p in server.pages]
        assert len(dates) == len(launch_plan(date(2027, 1, 15))) == 7 and dates == sorted(dates)


def test_review_names_what_is_under_target():
    assert review({"open_rate": 0.5, "click_rate": 0.05, "conversion_value": 10}) == []
    assert len(review({"open_rate": 0.1, "click_rate": 0.01, "conversion_value": 0})) == 3


def test_the_command_in_the_replit_file_runs():
    root = Path(__file__).resolve().parents[1]
    assert "scripts/promo_demo.py" in (root / ".replit").read_text(encoding="utf-8")
    out = subprocess.run([sys.executable, "scripts/promo_demo.py"], cwd=root, capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert out.returncode == 0, out.stderr
    assert "7 calendar tasks" in out.stdout
