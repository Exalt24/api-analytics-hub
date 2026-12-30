"""Run a 72 hour promotion from plan to report against the stand-in servers. No account or key is needed."""
from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.connectors.klaviyo_fake import API_KEY  # noqa: E402
from app.connectors.promo_fake import FakeKlaviyoMarketing, FakeNotionCalendar, FakeShopBlog  # noqa: E402
from app.orchestration.promo_campaign import KlaviyoMarketing, NotionCalendar, ShopifyBlog, review  # noqa: E402


def main() -> None:
    with FakeKlaviyoMarketing() as klaviyo, FakeShopBlog() as shop, FakeNotionCalendar() as notion:
        marketing = KlaviyoMarketing(API_KEY, klaviyo.url)
        segment = marketing.create_segment("Lapsed clients", [{"conditions": [{"type": "profile-group-membership", "is_member": True, "group_ids": ["L1"]}]}])
        flow = marketing.create_flow("Win back", [{"type": "segment", "id": segment}], [{"temporary_id": "email-1", "type": "send-email"}])
        campaign = marketing.create_campaign("72 hour offer", [segment])
        marketing.add_campaign_email(campaign, subject="72 hours only", preview_text="The offer closes on Sunday", from_email="team@example.com",
                                     from_label="Store team", template_id="template-1")
        klaviyo.report = {"open_rate": 0.22, "click_rate": 0.031, "conversion_value": 0}
        article = ShopifyBlog(shop.token, shop.url).create_article(
            shop.blog_id, "Winter skin care", "<p>Three habits for dry weather.</p>", "Store team", handle="winter-skin-care",
            seo_title="Winter skin care: three habits", seo_description="What to change when the air turns dry.")
        tasks = NotionCalendar(notion.token, "calendar", base_url=notion.url).add_plan("72 hour offer", date(2027, 1, 15))
        print("segment %s, flow %s, campaign %s, article %s, %d calendar tasks" % (segment, flow, campaign, article, len(tasks)))
        for note in review(marketing.campaign_values(campaign, "placed-order")):
            print("- " + note)
        marketing.close()


if __name__ == "__main__":
    main()
