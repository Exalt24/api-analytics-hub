"""A Shopify connection keeps working after its access token ends, and a script that reads a token from its environment can renew it.

The token endpoint is a stand-in (app/connectors/oauth_fake.py) and the Admin API is answered in the process, taking only a token the stand-in issued.
"""
from __future__ import annotations

import asyncio
import json
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import unquote

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.connectors import shopify_access, stored  # noqa: E402
from app.connectors.base import AuthExpired, AuthRevoked  # noqa: E402
from app.connectors.fake_http import Fault  # noqa: E402
from app.connectors.oauth_fake import FakeTokens  # noqa: E402
from app.connectors.registry import registry  # noqa: E402
from vendor_helpers import run  # noqa: E402

SHOP = "acme-test.myshopify.com"
SECRET = "shpss_the-secret-SECRET"
CLIENT = {"client_id": "the-client", "client_secret": SECRET}
OFFLINE = {**CLIENT, "refresh_token": "rt-1"}


class Admin:
    """The Admin API: takes the tokens named here, answers the shop query, and keeps what it was sent."""

    def __init__(self, tokens: FakeTokens | None = None, *also: str):
        self.tokens, self.also, self.sent, self.ended = tokens, set(also), [], set()
        self.refusal: tuple[int, dict] | None = None

    def handle(self, request: httpx.Request) -> httpx.Response:
        given = request.headers.get("x-shopify-access-token", "")
        self.sent.append(given)
        issued = set() if self.tokens is None else self.tokens.access_issued
        if self.refusal:
            return httpx.Response(self.refusal[0], json=self.refusal[1])
        if given in self.ended or given not in issued | self.also:
            return httpx.Response(401, json={"errors": "[API] Invalid API key or access token (unrecognized login or wrong password)"})
        return httpx.Response(200, json={"data": {"shop": {"name": "Acme", "myshopifyDomain": SHOP}}})

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self.handle))


@pytest.fixture()
def tokens(monkeypatch):
    with FakeTokens("shopify", client_secret=SECRET) as fake:
        monkeypatch.setenv("SHOPIFY_TOKEN_URL", fake.token_url)
        yield fake


def built(admin: Admin, **fields):
    return registry.get("shopify").factory(shop_domain=SHOP, client=admin.client(), **fields)


async def reads(connector, times: int = 1):
    try:
        for _ in range(times):
            await connector.verify()
    finally:
        await connector.aclose()


def test_a_client_id_and_secret_are_enough_and_one_token_serves_the_run(tokens):
    admin = Admin(tokens)
    connector = built(admin, **CLIENT)
    run(reads(connector, 3))
    assert tokens.grants == ["client_credentials"] and admin.sent == ["access-1"] * 3
    assert connector.rotated_credentials() == {}


def test_a_refresh_token_renews_and_the_replacement_is_handed_back_to_be_stored(tokens):
    admin = Admin(tokens)
    connector = built(admin, **OFFLINE)
    run(reads(connector))
    assert tokens.grants == ["refresh_token"] and connector.rotated_credentials() == {"refresh_token": "rt-2"}


@pytest.mark.parametrize("fields", [CLIENT, OFFLINE], ids=["client credentials", "refresh token"])
def test_a_refused_access_token_is_renewed_once_and_the_call_sent_again(tokens, fields):
    admin = Admin(tokens)

    async def twice():
        connector = built(admin, **fields)
        try:
            await connector.verify()
            admin.ended.add("access-1")
            await connector.verify()
        finally:
            await connector.aclose()

    run(twice())
    assert admin.sent == ["access-1", "access-1", "access-2"]


def test_a_token_near_its_end_is_renewed_before_it_is_sent(tokens):
    now = [0.0]
    admin = Admin(tokens)
    connector = built(admin, **CLIENT)
    connector.grant._clock = lambda: now[0]

    async def over_a_day():
        try:
            await connector.verify()
            now[0] = 86399 - 60
            await connector.verify()
        finally:
            await connector.aclose()

    run(over_a_day())
    assert admin.sent == ["access-1", "access-2"]


def test_a_lost_answer_to_a_renewal_is_asked_again(tokens):
    tokens.faults.append(Fault(503, {}))
    run(reads(built(Admin(tokens), **OFFLINE)))
    assert tokens.grants == ["refresh_token"]


@pytest.mark.parametrize("fields, set_up, words", [
    ({"client_id": "the-client", "client_secret": "shpss_wrong-SECRET"}, None, "client ID or client secret"),
    ({"client_id": "nobody", "client_secret": SECRET}, None, "no app has that client ID"),
    (CLIENT, "shop_not_permitted", "same Shopify organisation"),
    (CLIENT, "app_not_installed", "not installed on this store"),
    ({**CLIENT, "refresh_token": "rt-dead"}, None, "refresh token"),
])
def test_a_refused_renewal_says_why_and_carries_no_secret(tokens, fields, set_up, words):
    tokens.shop_refusal = set_up or ""
    with pytest.raises(AuthRevoked) as refused:
        run(reads(built(Admin(tokens), **fields)))
    said = str(refused.value)
    assert words in said and "SECRET" not in said and "rt-dead" not in said


def test_a_store_address_nobody_answers_at_is_said(tokens):
    tokens.faults.append(Fault(404, {"errors": "Not Found"}))
    with pytest.raises(AuthRevoked, match="no store at that address"):
        run(reads(built(Admin(tokens), **CLIENT)))


@pytest.mark.parametrize("shop", ["evil.example.com", "acme.myshopify.com.evil.example.com", "evil.example.com/?x=.myshopify.com", ""])
def test_the_client_secret_is_only_ever_sent_to_a_myshopify_address(tokens, shop):
    with pytest.raises(ValueError):
        registry.get("shopify").factory(shop_domain=shop, **CLIENT)


def test_a_token_that_does_not_end_is_used_as_it_is(tokens):
    admin = Admin(None, "shpat_forever")
    connector = built(admin, access_token="shpat_forever")
    run(reads(connector, 2))
    assert admin.sent == ["shpat_forever"] * 2 and tokens.grants == [] and connector.grant is None


def test_a_refused_pasted_token_says_which_kind_ends_and_what_renews(tokens):
    with pytest.raises(AuthExpired) as refused:
        run(reads(built(Admin(None), access_token="shpat_ended")))
    said = str(refused.value)
    assert "Dev Dashboard" in said and "24 hours" in said and "client ID and client secret" in said and "shpat_ended" not in said


def test_a_store_that_no_longer_takes_non_expiring_tokens_is_told_apart_from_a_missing_scope(tokens):
    admin = Admin(None, "shpat_old")
    admin.refusal = (403, {"errors": "[API] Non-expiring access tokens are no longer accepted for the Admin API. https://shopify.dev/migrate"})
    with pytest.raises(AuthRevoked) as refused:
        run(reads(built(admin, access_token="shpat_old")))
    assert "no longer takes a token that never ends" in str(refused.value) and "client ID" in str(refused.value)


def test_a_connector_still_needs_something_to_sign_in_with():
    with pytest.raises(ValueError, match="access_token"):
        registry.build("shopify", shop_domain=SHOP)
    assert registry.secret_keys("shopify") == {"access_token", "client_secret", "refresh_token"}


# ------------------------------------------------------------------ what a person typed

@pytest.mark.parametrize("typed, kept, kind", [
    ({"access_token": " shpat_abcdefgh "}, {"access_token": "shpat_abcdefgh"}, "token"),
    (CLIENT, CLIENT, "client"),
    (OFFLINE, OFFLINE, "refresh"),
    ({**CLIENT, "access_token": "shpat_abcdefgh"}, CLIENT, "client"),
])
def test_what_is_typed_is_kept_as_one_kind(typed, kept, kind):
    values = shopify_access.typed(typed)
    assert values == kept and shopify_access.kind(values) == kind
    assert shopify_access.KEPT[kind]


@pytest.mark.parametrize("typed, words", [
    ({}, "client ID and client secret"),
    ({"client_id": "c"}, "client secret"),
    ({"refresh_token": "shprt_abc"}, "client ID"),
    ({"access_token": "shpss_0123456789"}, "client secret, not an access token"),
    ({"access_token": "shprt_0123456789"}, "refresh token, not an access token"),
    ({"access_token": "atkn_0123456789"}, "Shopify CLI token"),
    ({"client_id": "c", "client_secret": "shpat_0123456789"}, "access token, not the client secret"),
    ({**CLIENT, "refresh_token": "shpat_0123456789"}, "access token, not a refresh token"),
])
def test_the_wrong_thing_in_a_box_is_named(typed, words):
    with pytest.raises(stored.BadCredentials) as refused:
        shopify_access.typed(typed)
    assert words in str(refused.value) and "0123456789" not in str(refused.value)


# ------------------------------------------------------------------ scripts that read the environment

def test_the_price_watch_adapter_renews_from_the_client_id_and_secret(tokens):
    from app.price_watch.adapters import ShopifyPriceAdapter
    from app.price_watch.adapters import PriceTarget

    seen = []

    def answer(request):
        seen.append(request.headers.get("x-shopify-access-token"))
        if len(seen) == 1:
            return httpx.Response(401, json={"errors": "Invalid API key or access token"})
        sent = json.loads(request.content)["variables"]["variants"][0]
        return httpx.Response(200, json={"data": {"productVariantsBulkUpdate": {"productVariants": [sent], "userErrors": []}}})

    async def change():
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            adapter = ShopifyPriceAdapter.from_env(client, {"SHOPIFY_SHOP_DOMAIN": SHOP, "SHOPIFY_CLIENT_ID": "the-client", "SHOPIFY_CLIENT_SECRET": SECRET})
            target = PriceTarget.__new__(PriceTarget)
            object.__setattr__(target, "shopify_product_gid", "gid://shopify/Product/1")
            object.__setattr__(target, "shopify_variant_gid", "gid://shopify/ProductVariant/2")
            return await adapter.set_price(target, 1999, "USD", "key-1")

    assert run(change()).detail == "price set to 19.99"
    assert seen == ["access-1", "access-2"] and tokens.grants == ["client_credentials"] * 2


def test_the_affiliate_fetch_asks_for_a_token_with_the_client_id_and_secret(tokens, monkeypatch, tmp_path):
    from app.affiliate import reconcile

    sent = []

    def fetch_orders(shop, token, since, client):
        sent.append(token)
        return []

    monkeypatch.setattr(reconcile, "fetch_orders", fetch_orders)
    monkeypatch.delenv("SHOPIFY_ACCESS_TOKEN", raising=False)
    monkeypatch.setenv("SHOPIFY_CLIENT_ID", "the-client")
    monkeypatch.setenv("SHOPIFY_CLIENT_SECRET", SECRET)
    assert reconcile.main(["fetch", "--shop", SHOP, "--since", "2026-12-01", "--out", str(tmp_path / "orders.json")]) == 0
    assert sent == ["access-1"]


def test_the_webhook_subscription_asks_for_a_token_with_the_client_id_and_secret(tokens, monkeypatch, capsys):
    import subscribe_shopify_webhooks as script

    sent = []

    def graphql(shop, token):
        sent.append((shop, token))
        return lambda query, variables=None: ({"webhookSubscriptions": {"nodes": []}} if query == script.LIST else {"webhookSubscriptionCreate": {"userErrors": []}})

    monkeypatch.setattr(script, "graphql", graphql)
    monkeypatch.delenv("SHOPIFY_ADMIN_TOKEN", raising=False)
    monkeypatch.setenv("SHOPIFY_CLIENT_ID", "the-client")
    monkeypatch.setenv("SHOPIFY_CLIENT_SECRET", SECRET)
    assert script.main(["--shop", SHOP, "--url", "https://hub.example.test/api/webhooks/shopify"]) == 0
    assert sent == [(SHOP, "access-1")]
    capsys.readouterr()


def test_a_rotating_shopify_refresh_token_is_kept_in_a_file(tokens, tmp_path):
    from app.connectors import env_access

    held = tmp_path / "shopify_token.json"
    held.write_text(json.dumps({**OFFLINE, "note": "kept"}), encoding="utf-8")

    async def one_run():
        grant = env_access.grant(shopify_access.vendor(SHOP), "SHOPIFY", {"SHOPIFY_TOKEN_FILE": str(held)})
        return await grant.access()

    assert run(one_run()) == "access-1"
    assert json.loads(held.read_text(encoding="utf-8")) == {**OFFLINE, "refresh_token": "rt-2", "note": "kept"}
    assert run(one_run()) == "access-2" and tokens.refused == 0
    assert json.loads(held.read_text(encoding="utf-8"))["refresh_token"] == "rt-3"


def test_two_runs_sharing_a_token_file_never_spend_one_refresh_token_twice(tokens, tmp_path):
    from app.connectors import env_access

    held = tmp_path / "shopify_token.json"
    held.write_text(json.dumps(OFFLINE), encoding="utf-8")

    async def together():
        made = [env_access.grant(shopify_access.vendor(SHOP), "SHOPIFY", {"SHOPIFY_TOKEN_FILE": str(held)}) for _ in range(5)]
        return await asyncio.gather(*(g.access() for g in made))

    assert sorted(run(together())) == ["access-%d" % n for n in range(1, 6)] and tokens.refused == 0


def test_a_refresh_token_that_is_replaced_on_use_is_not_taken_from_a_variable():
    from app.connectors import env_access
    from app.connectors.renewal import INTUIT, XERO

    for vendor, prefix in ((shopify_access.vendor(SHOP), "SHOPIFY"), (XERO, "XERO"), (INTUIT, "QUICKBOOKS")):
        env = {prefix + "_CLIENT_ID": "c", prefix + "_CLIENT_SECRET": "s", prefix + "_REFRESH_TOKEN": "r"}
        with pytest.raises(ValueError, match=prefix + "_TOKEN_FILE"):
            env_access.grant(vendor, prefix, env)


@pytest.mark.parametrize("held, words", [("not json", "could not be read"), ('{"client_id": "c"}', "client_secret")])
def test_a_token_file_that_cannot_be_used_is_said(tmp_path, held, words):
    from app.connectors import env_access
    from app.connectors.renewal import GOOGLE

    path = tmp_path / "token.json"
    path.write_text(held, encoding="utf-8")
    with pytest.raises(ValueError, match=words):
        env_access.grant(GOOGLE, "GBP", {"GBP_TOKEN_FILE": str(path)})


# ------------------------------------------------------------------ Google, QuickBooks and Xero from the environment

def test_the_hourly_publish_renews_its_google_token(monkeypatch, tmp_path, capsys):
    import gbp_content
    from app.gbp_content.fakes import FakeBusinessProfile
    from app.gbp_content.store import Store
    from test_gbp_content import LOC_A, add_post, business, stored as stored_review

    db = tmp_path / "run.db"
    with Store(db) as store:
        store.add_business(business())
        add_post(store, day=datetime.now(timezone.utc).date())
    with FakeBusinessProfile([business().location]) as server, FakeTokens("google", client_secret=SECRET) as google:
        google.issued_to = lambda access: setattr(server, "token", access)
        server.token = "nothing issued yet"
        stored_review(server, "bad", 1, "Awful.")
        monkeypatch.delenv("GBP_ACCESS_TOKEN", raising=False)
        monkeypatch.setenv("GOOGLE_TOKEN_URL", google.token_url)
        monkeypatch.setenv("GBP_API_BASE_URL", server.url)
        monkeypatch.setenv("GBP_CLIENT_ID", "the-client")
        monkeypatch.setenv("GBP_CLIENT_SECRET", SECRET)
        monkeypatch.setenv("GBP_REFRESH_TOKEN", "rt-1")
        assert gbp_content.main(["run", "--db", str(db)]) == 0
        assert gbp_content.main(["reply", "--db", str(db), "--by", "Pat", "--review", "%s/reviews/bad" % LOC_A, "--text", "We are sorry."]) == 0
        assert len(server.summaries(LOC_A)) == 1 and server.reply_to(LOC_A, "bad")["comment"] == "We are sorry."
        assert google.grants == ["refresh_token", "refresh_token"]
    assert "1 published" in capsys.readouterr().out


def test_a_publish_with_nothing_to_sign_in_with_names_both_ways(monkeypatch, tmp_path, capsys):
    import gbp_content
    from app.gbp_content.store import Store

    db = tmp_path / "run.db"
    Store(db).close()
    for name in ("GBP_ACCESS_TOKEN", "GBP_CLIENT_ID", "GBP_CLIENT_SECRET", "GBP_REFRESH_TOKEN", "GBP_TOKEN_FILE"):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(SystemExit):
        gbp_content.main(["run", "--db", str(db)])
    said = capsys.readouterr().err
    assert "GBP_REFRESH_TOKEN" in said and "GBP_ACCESS_TOKEN" in said


SOURCES = [
    ("GA4Connector", "app.connectors.ga4", "GA4", "google", {"GA4_PROPERTY_ID": "123456789"}),
    ("GSCConnector", "app.connectors.gsc", "GSC", "google", {"GSC_SITE_URL": "sc-domain:example.com"}),
    ("GBPConnector", "app.connectors.gbp", "GBP", "google", {"GBP_LOCATION_ID": "123456789"}),
    ("GoogleAdsConnector", "app.connectors.google_ads", "GOOGLE_ADS", "google", {"GOOGLE_ADS_CUSTOMER_ID": "1234567890"}),
    ("QuickBooksConnector", "app.connectors.quickbooks", "QUICKBOOKS", "intuit", {"QUICKBOOKS_REALM_ID": "1234567890"}),
    ("XeroConnector", "app.connectors.xero", "XERO", "xero", {"XERO_TENANT_ID": "45e4708e-d862-4111-ab3a-dd8cd03913e1"}),
]


@pytest.mark.parametrize("name, module, prefix, vendor, account", SOURCES, ids=[s[2] for s in SOURCES])
def test_a_sync_script_can_sign_in_with_what_renews(monkeypatch, tmp_path, name, module, prefix, vendor, account):
    connector_class = getattr(__import__(module, fromlist=[name]), name)
    held = tmp_path / "token.json"
    held.write_text(json.dumps({"client_id": "the-client", "client_secret": SECRET, "refresh_token": "rt-1"}), encoding="utf-8")
    seen = []

    def answer(request):
        seen.append(unquote(request.headers.get("authorization", "")))
        return httpx.Response(418)

    with FakeTokens(vendor, client_secret=SECRET) as fake:
        monkeypatch.setenv({"google": "GOOGLE_TOKEN_URL", "intuit": "INTUIT_TOKEN_URL", "xero": "XERO_TOKEN_URL"}[vendor], fake.token_url)

        async def ask():
            connector = connector_class.from_env({**account, prefix + "_TOKEN_FILE": str(held)}, client=httpx.AsyncClient(transport=httpx.MockTransport(answer)))
            try:
                await connector.verify()
            except Exception:  # noqa: BLE001  the answer is a teapot: only what was sent matters here
                pass
            finally:
                await connector.aclose()

        run(ask())
        assert seen and seen[0] == "Bearer access-1" and fake.grants == ["refresh_token"]
    if vendor != "google":
        assert json.loads(held.read_text(encoding="utf-8"))["refresh_token"] == "rt-2"


def test_the_xero_approval_asks_for_what_the_reconciliation_check_reads():
    address = registry.get("xero").link[1]
    asked = unquote(address.split("scope=")[1]).split()
    assert asked == ["offline_access", "accounting.invoices.read", "accounting.settings.read", "accounting.banktransactions.read", "accounting.payments.read"]


def test_a_half_written_token_file_from_a_stopped_run_is_cleared_by_the_next_write(tmp_path):
    import asyncio

    from app.connectors import env_access

    path = tmp_path / "token.json"
    path.write_text("{}", encoding="utf-8")
    left, other = tmp_path / "token.jsonab12cd34.new", tmp_path / "token.json.kept.new"
    left.write_text("half", encoding="utf-8")
    other.write_text("not ours", encoding="utf-8")

    async def go():
        async with env_access._held(path) as held:
            await held.write({"refresh_token": "made-up"})

    asyncio.run(go())
    assert not left.exists() and other.exists() and "made-up" in path.read_text(encoding="utf-8")
