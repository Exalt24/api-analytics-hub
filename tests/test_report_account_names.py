"""An ad account with no name of its own is named with its platform in a report, and one day is not called "1 days"."""
from datetime import date, timedelta

import pytest

from app.report.service import ReportInputs, _account_name, _days, combine_ads


@pytest.mark.parametrize("platform,stored,shown", [
    ("google_ads", "1234567890", "Google Ads account 1234567890"),
    ("google_ads", "customers/123-456-7890", "Google Ads account customers/123-456-7890"),
    ("meta", "act_99887766", "Meta account act_99887766"),
    ("tiktok", "7012345678901", "TikTok account 7012345678901"),
    ("meta", "Shop ads", "Shop ads"),
    ("google_ads", "google_ads", "google_ads"),
])
def test_a_bare_number_is_named_with_its_platform(platform, stored, shown):
    assert _account_name(platform, stored) == shown


def test_one_day_is_singular():
    assert (_days(1), _days(2), _days(0)) == ("1 day", "2 days", "0 days")


def test_a_month_before_that_is_not_compared_is_said_once_and_about_the_ad_figures():
    def account(label, first):
        days = [date(2026, 9, 1) + timedelta(days=i) for i in range(61)]
        return ReportInputs(label=label, rows=[{"observed_on": d, "metric_key": "ad_spend", "value_numeric": 100, "currency": "USD"} for d in days if d >= first], covered=[])

    parts = [("meta", account("Meta", date(2026, 9, 1))), ("google_ads", account("Google", date(2026, 9, 30))), ("tiktok", account("TikTok", date(2026, 9, 30)))]
    _, note = combine_ads(parts, date(2026, 9, 1), date(2026, 11, 1))
    assert note.count("not compared") == 1
    assert "Ad figures are not compared with September: Google has figures for only 1 day of it, TikTok has figures for only 1 day of it." in note
