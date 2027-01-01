"""A connection to Google, QuickBooks or Xero keeps working after its access token ends.

The token endpoints are a stand-in written from the vendors' pages (app/connectors/oauth_fake.py), and the data calls go to each connector's own stand-in.
"""
from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.connectors import stored  # noqa: E402
from app.connectors.base import AuthExpired, AuthRevoked  # noqa: E402
from app.connectors.fake_http import Fault  # noqa: E402
from app.connectors.ga4_fake import FakeGA4  # noqa: E402
from app.connectors.gbp_fake import FakeGBP  # noqa: E402
from app.connectors.google_ads_fake import FakeGoogleAds  # noqa: E402
from app.connectors.gsc_fake import FakeGSC  # noqa: E402
from app.connectors.oauth_fake import FakeTokens  # noqa: E402
from app.connectors.quickbooks_fake import FakeQuickBooks  # noqa: E402
from app.connectors.registry import registry  # noqa: E402
from app.connectors.square_fake import FakeSquare  # noqa: E402
from app.connectors.xero_fake import FakeXero  # noqa: E402
from vendor_helpers import run  # noqa: E402

PLATFORMS = {
    "ga4": (FakeGA4, "google", "GOOGLE_TOKEN_URL", {"property_id": "123456789"}),
    "gsc": (FakeGSC, "google", "GOOGLE_TOKEN_URL", {"site_url": "sc-domain:example.com"}),
    "gbp": (FakeGBP, "google", "GOOGLE_TOKEN_URL", {"location_id": "123456789"}),
    "google_ads": (FakeGoogleAds, "google", "GOOGLE_TOKEN_URL", {"customer_id": "1234567890"}),
    "quickbooks": (FakeQuickBooks, "intuit", "INTUIT_TOKEN_URL", {"realm_id": "1234567890"}),
    "xero": (FakeXero, "xero", "XERO_TOKEN_URL", {"tenant_id": "45e4708e-d862-4111-ab3a-dd8cd03913e1"}),
}
GRANT = {"client_id": "the-client", "client_secret": "the-secret-SECRET", "refresh_token": "rt-1"}
#: what each stand-in data server is given to hold, so the one harmless read at connect answers
HOLD = {"ga4": lambda api: api.set_days("123456789", {}), "gsc": lambda api: api.set_site("sc-domain:example.com", {}), "gbp": lambda api: api.set_location("123456789"),
        "google_ads": lambda api: api.set_customer("1234567890", {}), "quickbooks": lambda api: api.set_company("1234567890"), "xero": lambda api: None}


@pytest.fixture(params=sorted(PLATFORMS))
def world(request, monkeypatch):
    platform = request.param
    api_class, vendor, variable, account = PLATFORMS[platform]
    with api_class(token="not issued yet") as api, FakeTokens(vendor, client_secret=GRANT["client_secret"]) as tokens:
        monkeypatch.setenv(variable, tokens.token_url)
        tokens.issued_to = lambda access: setattr(api, "token", access)
        HOLD[platform](api)
        yield platform, api, tokens, account


def built(world, **fields):
    platform, api, _, account = world
    return registry.get(platform).factory(base_url=api.url, **{**account, **(fields or GRANT)})


async def check(connector):
    """One harmless read, the one made at connect."""
    try:
        return await connector.verify()
    finally:
        await connector.aclose()


def test_a_refresh_token_is_enough_and_the_access_token_is_asked_for_when_first_needed(world):
    _, api, tokens, _ = world
    run(check(built(world)))
    assert tokens.grants == ["refresh_token"]
    assert api.requests[-1] is not None


def test_a_refused_access_token_is_renewed_once_and_the_call_sent_again(world):
    platform, api, tokens, _ = world
    connector = built(world)
    ended = []

    async def twice():
        try:
            await connector.verify()
            api.token = "that one has ended"
            ended.append(True)
            await connector.verify()
        finally:
            await connector.aclose()

    run(twice())
    assert ended and tokens.grants == ["refresh_token", "refresh_token"]


def test_a_revoked_refresh_token_stops_the_read_and_says_what_to_do(world):
    platform, _, tokens, _ = world
    tokens.revoke()
    with pytest.raises(AuthRevoked) as refused:
        run(check(built(world)))
    said = str(refused.value)
    assert "credentials" in said and "code" in said.lower() or "refresh token" in said
    assert "the-secret-SECRET" not in said and "rt-1" not in said


def test_only_a_replaced_refresh_token_is_handed_back_to_be_stored(world):
    platform, _, tokens, _ = world
    connector = built(world)
    run(check(connector))
    if platform in ("quickbooks", "xero"):
        assert connector.rotated_credentials() == {"refresh_token": "rt-2"}
    else:
        assert connector.rotated_credentials() == {}, "Google keeps the refresh token it gave"


def test_a_lost_answer_to_a_renewal_is_asked_again(world):
    _, _, tokens, _ = world
    tokens.faults.append(Fault(503, {}))
    run(check(built(world)))
    assert tokens.grants == ["refresh_token"]


def test_a_pasted_access_token_still_reads_and_is_said_to_run_out(world):
    platform, api, tokens, _ = world
    api.token = "pasted"
    run(check(built(world, access_token="pasted")))
    with pytest.raises(AuthExpired) as refused:
        run(check(built(world, access_token="ended")))
    said = str(refused.value)
    lasts = "30 minutes" if platform == "xero" else "an hour"
    assert lasts in said and "renews by itself" in said and "ended" not in said.split()
    assert tokens.grants == []


@pytest.mark.parametrize("platform", sorted(PLATFORMS))
def test_the_form_asks_for_what_a_person_can_get_and_says_the_access_token_runs_out(platform):
    fields = {f.key: f for f in registry.get(platform).credential_fields}
    assert {"client_id", "client_secret", "refresh_token", "access_token"} <= set(fields)
    assert "short trial" in fields["access_token"].hint and "stops working" in fields["access_token"].hint
    assert registry.get(platform).steps


def fields_of(platform, **typed):
    return stored.clean_fields(platform, {**PLATFORMS[platform][3], **typed})


def test_a_code_or_a_refresh_token_replaces_a_pasted_access_token():
    assert fields_of("ga4", client_id="c", client_secret="s", refresh_token="r", access_token="a") == {
        "property_id": "123456789", "client_id": "c", "client_secret": "s", "refresh_token": "r"}
    assert "refresh_token" not in fields_of("ga4", client_id="c", client_secret="s", code="k", refresh_token="r")
    assert fields_of("ga4", access_token="a") == {"property_id": "123456789", "access_token": "a"}


@pytest.mark.parametrize("typed, named", [
    ({}, "Client ID"),
    ({"refresh_token": "r"}, "Client ID"),
    ({"code": "k", "client_id": "c"}, "Client secret"),
    ({"client_id": "c", "client_secret": "s"}, "Code from Google"),
])
def test_what_cannot_renew_and_is_no_trial_is_refused(typed, named):
    with pytest.raises(stored.BadCredentials) as refused:
        fields_of("ga4", **typed)
    assert named in str(refused.value)


@pytest.mark.parametrize("platform, key, words", [
    ("meta", "access_token", ("system user", "60 days")),
    ("square", "access_token", ("personal access token", "30 days")),
])
def test_the_long_lived_kind_of_token_is_named(platform, key, words):
    hint = next(f.hint for f in registry.get(platform).credential_fields if f.key == key)
    assert all(word in hint for word in words), hint


def test_a_refused_square_token_says_which_to_paste():
    with FakeSquare(token="good") as api:
        connector = registry.get("square").factory(base_url=api.url, location_id="LOC123", access_token="ended")
        with pytest.raises(AuthExpired) as refused:
            run(check(connector))
    assert "personal access token" in str(refused.value) and "30 days" in str(refused.value)


def test_a_refused_meta_token_says_which_to_paste():
    from app.connectors.meta_fake import FakeMeta

    with FakeMeta(token="good") as api:
        connector = registry.get("meta").factory(base_url=api.url, ad_account_id="1234567890", access_token="ended")
        with pytest.raises(AuthExpired) as refused:
            run(check(connector))
    assert "system user" in str(refused.value) and "60 days" in str(refused.value)


@pytest.mark.parametrize("tool, key, words", [
    ("meta_ads", "access_token", ("system user", "60 days")),
    ("meta_page", "page_token", ("Page access token", "long-lived", "does not expire")),
])
def test_the_meta_tools_say_which_token_to_paste(tool, key, words):
    from app.automations.tools import TOOLS

    hint = next(f.hint for f in TOOLS[tool].fields if f.key == key)
    assert all(word in hint for word in words), hint


@pytest.mark.parametrize("pasted, code, realm", [
    ("4/0AbCd-ef", "4/0AbCd-ef", None),
    ("4%2F0AbCd-ef", "4/0AbCd-ef", None),
    (" http://127.0.0.1/?code=4%2F0AbCd-ef&scope=x ", "4/0AbCd-ef", None),
    ("http://localhost/callback?code=abc&realmId=42", "abc", "42"),
])
def test_the_code_is_read_from_what_a_person_copies(pasted, code, realm):
    from app.connectors.renewal import read_pasted

    assert read_pasted(pasted) == (code, realm)


def test_a_refused_approval_is_said():
    from app.connectors.renewal import BadCode, read_pasted

    with pytest.raises(BadCode) as refused:
        read_pasted("http://127.0.0.1/?error=access_denied")
    assert "access_denied" in str(refused.value)
