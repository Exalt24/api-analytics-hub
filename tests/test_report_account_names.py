"""An ad account with no name of its own is named with its platform in a report, and one day is not called "1 days"."""
import pytest

from app.report.service import _account_name, _days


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
