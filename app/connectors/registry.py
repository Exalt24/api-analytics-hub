"""The connector registry: what makes this a platform rather than a Shopify project.

WHY THIS FILE IS THE ACTUAL ASSET. A single connector is a script. The reusable
thing is the CONTRACT plus the machinery around it, so that adding a platform
means writing one class and registering it, and touching nothing else. That claim
is easy to make and only becomes true when the second connector lands, because
the second one is what reveals where the first one's assumptions leaked into the
core.

So this file exists to make the claim testable:

  * A connector declares which canonical metrics it can produce, and the registry
    REFUSES a request for a metric a platform cannot supply. Returning an empty
    series instead is the failure mode that matters: an empty chart is
    indistinguishable from a genuine zero, and a client reads it as "no sales"
    rather than "we never asked".

  * Credentials are described per platform (what fields, which are secret, how it
    authenticates) so the storage and redaction layers stay generic. The moment
    one platform's field names appear in the credential code, every future
    platform inherits them.

  * Capability is introspectable, so a dashboard can render only what a tenant's
    connected platforms can actually answer.

DESIGNED FOR THE PLATFORMS AHEAD, not just the one behind. The listing that
prompted this names Shopify, Meta/Instagram, TikTok, Amazon, Pinterest and
Google, and they differ in ways the contract has to absorb rather than special
case: cost-based rate limits versus request-based, cursor versus page-token
pagination, offline tokens versus short-lived ones with refresh, per-day metrics
versus point-in-time gauges.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Callable, Iterable
from urllib.parse import quote

from .base import Connector
from .renewal import GOOGLE, INTUIT, XERO, Grant, Pasted, Vendor


class AuthKind(str, Enum):
    """How a platform expects to be authenticated.

    Kept as an enum rather than free text because the credential UI, the refresh
    scheduler and the reconnect flow all branch on it, and a typo in a string
    would silently route a token through the wrong path.
    """

    #: A long-lived token pasted once. Shopify custom distribution, GitHub PATs.
    STATIC_TOKEN = "static_token"
    #: OAuth 2.0 with a refresh token. Meta, Google, TikTok, Pinterest.
    OAUTH_REFRESH = "oauth_refresh"
    #: Signed requests, no bearer token at all. Amazon SP-API's older sibling.
    REQUEST_SIGNING = "request_signing"
    #: A service account key file. Google's server-to-server flow.
    SERVICE_ACCOUNT = "service_account"


class RateLimitStyle(str, Enum):
    """The shape of the platform's limiter, which decides how pacing works.

    This is the field that most repays being explicit. A request-per-second
    limiter and a cost-based bucket need completely different pacing, and code
    that assumes one will quietly over- or under-throttle on the other.
    """

    #: Requests per window, usually with X-RateLimit-* headers. Most REST APIs.
    REQUEST_COUNT = "request_count"
    #: A points bucket charged by computed query cost. Shopify Admin GraphQL.
    QUERY_COST_BUCKET = "query_cost_bucket"
    #: A quota per day rather than per second. Google's Data APIs.
    DAILY_QUOTA = "daily_quota"
    #: Undocumented, discovered only by being throttled. More common than vendors admit.
    UNDOCUMENTED = "undocumented"


@dataclass(frozen=True)
class CredentialField:
    key: str
    label: str
    #: Secret fields are encrypted at rest with app/crypto.py and carried in a
    #: Secret wrapper whose repr is redacted and whose __format__ raises, because
    #: the realistic leak is an f-string in a log line rather than a broken
    #: cipher. This line used to make the same promise with nothing behind it.
    secret: bool = True
    #: Shown in a connect form so a human knows where to find the value.
    hint: str = ""
    #: The platform works without it.
    optional: bool = False


@dataclass(frozen=True)
class ConnectorSpec:
    """Everything the platform-agnostic layers need to know about a connector."""

    platform: str
    label: str
    auth_kind: AuthKind
    rate_limit_style: RateLimitStyle
    supported_metrics: frozenset[str]
    credential_fields: tuple[CredentialField, ...]
    #: Builds the connector from decrypted credentials. A factory rather than a
    #: class so a platform needing a session, a signer or a token manager can
    #: assemble it without the registry knowing how.
    factory: Callable[..., Connector]
    #: How far back the platform will serve, or None for unlimited. Shopify caps
    #: orders at 60 days without an approved scope, and a backfill request beyond
    #: a platform's reach must be refused rather than returning an empty range
    #: that charts as zero.
    max_history_days: int | None = None
    #: Whether the platform can serve history at all. Some only ever return the
    #: current value, which is precisely why the store keeps dated snapshots.
    supports_backfill: bool = True
    notes: str = ""
    #: The vendor whose access tokens end within the hour, for a connection that keeps a refresh token and renews by itself.
    renews: Vendor | None = None
    #: The field holding the account's id, which an approval can fill by itself and a replaced credential takes over from the connection.
    account_field: str = ""
    #: What a person does at the vendor before there is anything to paste, a step a line.
    steps: tuple[str, ...] = ()
    #: A page at the vendor to open: its words, its address, and the field whose value the address holds as {value}.
    link: tuple[str, str, str] | None = None


class UnknownPlatform(KeyError):
    pass


class MetricNotSupported(ValueError):
    """Asked a platform for something it cannot produce.

    Raised rather than returning nothing, because an empty series renders as a
    genuine zero and a client cannot tell the difference.
    """


@dataclass
class ConnectorRegistry:
    _specs: dict[str, ConnectorSpec] = field(default_factory=dict)

    def register(self, spec: ConnectorSpec) -> None:
        if spec.platform in self._specs:
            raise ValueError(f"{spec.platform} is already registered")
        if not spec.supported_metrics:
            # A connector that supports nothing is a configuration mistake that
            # would otherwise present as a platform with a permanently empty
            # dashboard.
            raise ValueError(f"{spec.platform} declares no supported metrics")
        self._specs[spec.platform] = spec

    def get(self, platform: str) -> ConnectorSpec:
        try:
            return self._specs[platform]
        except KeyError as exc:
            raise UnknownPlatform(
                f"no connector for {platform!r}; registered: {sorted(self._specs)}"
            ) from exc

    def platforms(self) -> list[str]:
        return sorted(self._specs)

    def build(self, platform: str, **credentials) -> Connector:
        spec = self.get(platform)
        missing = [f.key for f in spec.credential_fields if f.key not in credentials and not f.optional]
        if spec.renews is not None and not (credentials.get("access_token") or credentials.get("refresh_token")):
            missing.append("access_token")  # or the refresh token that makes one
        if missing:
            raise ValueError(f"{platform} is missing credentials: {missing}")
        return spec.factory(**credentials)

    def assert_supports(self, platform: str, metric_key: str) -> None:
        spec = self.get(platform)
        if metric_key not in spec.supported_metrics:
            raise MetricNotSupported(
                f"{platform} cannot produce {metric_key!r}; it supports "
                f"{sorted(spec.supported_metrics)}"
            )

    def platforms_supporting(self, metric_key: str) -> list[str]:
        """Which connected platforms can answer this metric.

        Lets a dashboard render only what is answerable instead of showing a card
        that is permanently blank for one tenant.
        """
        return sorted(p for p, s in self._specs.items() if metric_key in s.supported_metrics)

    def max_backfill_days(self, platform: str) -> int | None:
        return self.get(platform).max_history_days

    def secret_keys(self, platform: str) -> frozenset[str]:
        """Credential keys that must never be logged or returned.

        Centralised so redaction is a property of the registry rather than
        something each platform's code remembers to do.
        """
        return frozenset(f.key for f in self.get(platform).credential_fields if f.secret)

    def redact(self, platform: str, credentials: dict) -> dict:
        secrets = self.secret_keys(platform)
        return {k: ("***" if k in secrets else v) for k, v in credentials.items()}


registry = ConnectorRegistry()


def _renewing(connector: Callable[..., Connector], vendor: Vendor) -> Callable[..., Connector]:
    """The factory of a platform whose access token ends within the hour: with a refresh token the connection renews itself, without one it lasts as long as the token."""

    def build(*, client_id: str = "", client_secret: str = "", refresh_token: str = "", access_token: str | None = None, **fields) -> Connector:
        if not refresh_token:
            made = connector(access_token=access_token, **fields)
            made.sign_with(Pasted(vendor))
            return made
        grant = Grant(vendor, client_id=client_id, client_secret=client_secret, refresh_token=refresh_token)
        made = connector(token_provider=grant.current, **fields)
        made.grant = grant
        made.sign_with(grant)
        return made

    return build


def _trial(vendor: Vendor, label: str = "OAuth 2.0 access token") -> CredentialField:
    return CredentialField("access_token", label, optional=True,
                           hint="for a short trial only: it stops working %s after %s makes it, so leave this empty for a connection that lasts" % (vendor.lasts, vendor.name))


#: Google's approval page for a Desktop app client. `access_type=offline` is what makes the code worth a refresh token, and `prompt=consent` gets one every time.
_GOOGLE_APPROVAL = (GOOGLE.approve_url + "?client_id={value}&redirect_uri=" + GOOGLE.redirect_uri + "&response_type=code&access_type=offline&prompt=consent&scope=%s")


def _google(account: CredentialField, scope: str, api: str) -> dict:
    """What the four Google platforms share: the fields, the steps and the approval page, for one scope and one API."""
    address = _GOOGLE_APPROVAL % scope
    return {
        "credential_fields": (
            account,
            CredentialField("client_id", "Client ID", secret=False, optional=True,
                            hint="of your own OAuth client of type Desktop app, in Google Cloud under Google Auth Platform, Clients"),
            CredentialField("client_secret", "Client secret", optional=True, hint="shown with the client ID"),
            CredentialField("code", "Code from Google", optional=True,
                            hint="open the approval page with your client ID, press Allow, and paste the whole address of the page that then does not load; "
                                 "a code works once"),
            CredentialField("refresh_token", "Refresh token", optional=True, hint="only if you already made one with this client; then leave the code empty"),
            _trial(GOOGLE),
        ),
        "renews": GOOGLE,
        "steps": (
            "In Google Cloud (console.cloud.google.com) turn on the %s. Under Google Auth Platform, set the app's publishing status to In production: the refresh "
            "token of an app in Testing ends after seven days." % api,
            "Under Clients make a client of type Desktop app, and copy its client ID and client secret into the boxes below.",
            "Open the approval page, sign in and press Allow. The browser then shows a page it cannot load at 127.0.0.1: copy that page's whole address into "
            "Code from Google.",
        ),
        "link": ("Open the approval page", address, "client_id"),
    }


#: The last two are read by the reconciliation check alone (BankTransactions and Payments).
_XERO_SCOPES = "offline_access accounting.invoices.read accounting.settings.read accounting.banktransactions.read accounting.payments.read"
_XERO_APPROVAL = XERO.approve_url + "?response_type=code&client_id={value}&redirect_uri=" + XERO.redirect_uri + "&scope=" + quote(_XERO_SCOPES)


def _register_builtin() -> None:
    """Registered here rather than at import of each module, so the set of
    available platforms is one readable list instead of scattered side effects."""
    from .ga4 import GA4Connector
    from .google_ads import MAX_MONTHS_BACK as GOOGLE_ADS_MONTHS
    from .google_ads import GoogleAdsConnector
    from .gsc import GSCConnector
    from .meta import MetaConnector
    from .gbp import GBPConnector
    from .autotask import AutotaskConnector
    from .connectwise import ConnectWiseConnector
    from .harvest import HarvestConnector
    from .ninjaone import NinjaOneConnector
    from .msgraph import MicrosoftGraphConnector
    from .amazon_sp_api import AmazonSpApiConnector
    from .odoo import OdooConnector
    from .quickbooks import QuickBooksConnector
    from .salesforce import SalesforceConnector
    from .shopee import ShopeeConnector
    from .lazada import LazadaConnector
    from .tiktok_shop import TikTokShopConnector
    from .shopify import ShopifyConnector
    from .shopify_access import connect as connect_shopify
    from .shopmonkey import ShopmonkeyConnector
    from .servicem8 import ServiceM8Connector
    from .servicetitan import ServiceTitanConnector
    from .square import SquareConnector
    from .tiktok import TikTokConnector
    from .xero import XeroConnector
    from .shopify_scopes import DEFAULT_ORDER_HISTORY_DAYS

    registry.register(
        ConnectorSpec(
            platform="shopify",
            label="Shopify",
            auth_kind=AuthKind.STATIC_TOKEN,
            rate_limit_style=RateLimitStyle.QUERY_COST_BUCKET,
            supported_metrics=ShopifyConnector.supported_metrics,
            credential_fields=(
                CredentialField("shop_domain", "Shop domain", secret=False,
                                hint="the *.myshopify.com domain, not a custom domain"),
                CredentialField("access_token", "Admin API access token", optional=True,
                                hint="from an app made in the store admin, which does not end; or leave empty and give a Dev Dashboard app's client ID and secret"),
                CredentialField("client_id", "Client ID", secret=False, optional=True, hint="of a Dev Dashboard app installed on the store"),
                CredentialField("client_secret", "Client secret", optional=True, hint="shown with the client ID"),
                CredentialField("refresh_token", "Refresh token", optional=True, hint="only for an expiring offline token"),
            ),
            factory=connect_shopify,
            max_history_days=DEFAULT_ORDER_HISTORY_DAYS,
            supports_backfill=True,
            notes=(
                "Orders beyond 60 days need the approval-gated read_all_orders scope. "
                "Pacing is read from extensions.cost.throttleStatus per response, so the "
                "connector adapts to standard (1000/50) and Plus (2000/100) buckets alike."
            ),
        )
    )
    registry.register(
        ConnectorSpec(
            platform="ga4",
            label="Google Analytics 4",
            auth_kind=AuthKind.OAUTH_REFRESH,
            rate_limit_style=RateLimitStyle.DAILY_QUOTA,
            supported_metrics=GA4Connector.supported_metrics,
            **_google(
                CredentialField("property_id", "GA4 property id", secret=False,
                                hint="the numeric PROPERTY ID under Admin, Property Settings"),
                "https://www.googleapis.com/auth/analytics.readonly",
                "Google Analytics Data API",
            ),
            factory=_renewing(GA4Connector, GOOGLE),
            # No history limit is declared on the pages read, which is a gap in what was read and not a
            # promise that there is none (docs/GA4_SOURCES.md, UNVERIFIED).
            max_history_days=None,
            supports_backfill=True,
            notes=(
                "Daily rows from runReport. Per property quotas (tokens per hour and per day, 10 concurrent "
                "requests) answer 429, and 500 and 503 count against a server error quota, so retries are "
                "bounded. Keeps a refresh token and renews its access token by itself."
            ),
        )
    )
    registry.register(
        ConnectorSpec(
            platform="meta",
            label="Meta Ads",
            auth_kind=AuthKind.OAUTH_REFRESH,
            rate_limit_style=RateLimitStyle.REQUEST_COUNT,
            supported_metrics=MetaConnector.supported_metrics,
            credential_fields=(
                CredentialField("ad_account_id", "Ad account id", secret=False,
                                hint="the number after act= in the Ads Manager address, with or without the act_ prefix"),
                CredentialField("access_token", "Marketing API access token",
                                hint="a system user token with the ads_read permission (Business settings, System users, Generate token), which can be "
                                     "set never to expire. A user token lasts hours, or about 60 days once extended"),
            ),
            factory=MetaConnector,
            # Insights older than 37 months are refused with error 3018, which is on the page read.
            max_history_days=37 * 30,
            supports_backfill=True,
            notes=(
                "Account level insights, one row a day, in the ad account's currency and time zone. Purchases use "
                "the 7 day click window named in every request. Utilisation headers (a percent of the app and the "
                "ad account limit) pace the pages, and errors 4, 17, 32, 341 and 613 are retried with a bound. "
                "Never run against a live account: no account is held."
            ),
        )
    )
    registry.register(
        ConnectorSpec(
            platform="gsc",
            label="Google Search Console",
            auth_kind=AuthKind.OAUTH_REFRESH,
            rate_limit_style=RateLimitStyle.REQUEST_COUNT,
            supported_metrics=GSCConnector.supported_metrics,
            **_google(
                CredentialField("site_url", "Property", secret=False,
                                hint="sc-domain:example.com for a Domain property, or the full URL of a URL-prefix property"),
                "https://www.googleapis.com/auth/webmasters.readonly",
                "Google Search Console API",
            ),
            factory=_renewing(GSCConnector, GOOGLE),
            # The pages read give no history limit; the 16 months of the Search Console UI are not on them.
            max_history_days=None,
            supports_backfill=True,
            notes=(
                "Daily clicks, impressions and average position from searchAnalytics.query, plus the top queries "
                "and pages of each day in their own table. Dates are Pacific time. The newest days are "
                "provisional (dataState all, first_incomplete_date) and are rewritten by the next sync. "
                "Never run against a live property: none is held."
            ),
        )
    )

    registry.register(
        ConnectorSpec(
            platform="google_ads",
            label="Google Ads",
            auth_kind=AuthKind.OAUTH_REFRESH,
            rate_limit_style=RateLimitStyle.REQUEST_COUNT,
            supported_metrics=GoogleAdsConnector.supported_metrics,
            **_google(
                CredentialField("customer_id", "Customer id", secret=False,
                                hint="the ten digit Google Ads customer id, with or without hyphens"),
                "https://www.googleapis.com/auth/adwords",
                "Google Ads API",
            ),
            factory=_renewing(GoogleAdsConnector, GOOGLE),
            max_history_days=GOOGLE_ADS_MONTHS * 30,
            supports_backfill=True,
            notes=(
                "Account level daily rows from googleAds:search (GAQL, FROM customer, segments.date): cost, impressions, clicks, conversions "
                "and conversion value, in the account's currency. Local Services Ads leads are an option. No developer token is sent. "
                "Never run against a live account: none is held."
            ),
        )
    )
    registry.register(
        ConnectorSpec(
            platform="tiktok",
            label="TikTok Ads",
            auth_kind=AuthKind.STATIC_TOKEN,
            rate_limit_style=RateLimitStyle.REQUEST_COUNT,
            supported_metrics=TikTokConnector.supported_metrics,
            credential_fields=(
                CredentialField("advertiser_id", "Advertiser id", secret=False, hint="the numeric TikTok advertiser (ad account) id"),
                CredentialField("access_token", "Marketing API access token", hint="a long term access token for the advertiser"),
            ),
            factory=TikTokConnector,
            max_history_days=None,
            supports_backfill=True,
            notes=(
                "Daily advertiser rows from the synchronous basic report, cut into runs of at most 30 days: spend, impressions, clicks and "
                "conversions in the advertiser's currency. Rate limit return codes 40016, 40100 and 40133 are retried with a bound. "
                "Never run against a live advertiser: none is held."
            ),
        )
    )
    registry.register(
        ConnectorSpec(
            platform="gbp",
            label="Google Business Profile",
            auth_kind=AuthKind.OAUTH_REFRESH,
            rate_limit_style=RateLimitStyle.REQUEST_COUNT,
            supported_metrics=GBPConnector.supported_metrics,
            **_google(
                CredentialField("location_id", "Location id", secret=False, hint="the numeric Business Profile location id, one connection per location"),
                "https://www.googleapis.com/auth/business.manage",
                "Business Profile Performance API (Google grants access to it on request)",
            ),
            factory=_renewing(GBPConnector, GOOGLE),
            max_history_days=None,
            supports_backfill=True,
            notes=(
                "Daily counts for one local listing from the Performance API: impressions on Search and Maps, calls, website clicks, direction "
                "requests, messages and bookings. A zero is an absent value on the API, so a missing value is read as zero. Google documents "
                "300 queries a minute for the Performance API and a quota of 0 until basic API access is granted. Never run against a live "
                "listing: none is held."
            ),
        )
    )
    registry.register(
        ConnectorSpec(
            platform="salesforce",
            label="Salesforce",
            auth_kind=AuthKind.OAUTH_REFRESH,
            rate_limit_style=RateLimitStyle.DAILY_QUOTA,
            supported_metrics=SalesforceConnector.supported_metrics,
            credential_fields=(
                CredentialField("instance_url", "Org address", secret=False, hint="the My Domain address, such as https://yourname.my.salesforce.com"),
                CredentialField("currency", "Currency", secret=False, hint="the org's ISO 4217 code, such as USD: a single currency org does not say it in the rows"),
                CredentialField("client_id", "Consumer key", secret=False, hint="of the external client app or connected app that holds the refresh token"),
                CredentialField("client_secret", "Consumer secret"),
                CredentialField("refresh_token", "Refresh token", hint="from the web server flow with the refresh_token and api scopes"),
            ),
            factory=SalesforceConnector,
            max_history_days=None,
            supports_backfill=True,
            notes=(
                "Leads and opportunities per day from SOQL queries on the REST API, paged by nextRecordsUrl: leads created and converted, opportunities created "
                "and won, and the won amount. Refreshes its access token on a 401, once, behind a lock; stops before a call when fewer than 50 of the org's daily "
                "calls are left (Sforce-Limit-Info); a 403 REQUEST_LIMIT_EXCEEDED is handed to the runner. Never run against a live org: none is held."
            ),
        )
    )
    registry.register(
        ConnectorSpec(
            platform="ninjaone",
            label="NinjaOne (RMM)",
            # An app signing in as itself with a client secret (client credentials), the same server to server shape as the Microsoft Graph connector.
            auth_kind=AuthKind.SERVICE_ACCOUNT,
            rate_limit_style=RateLimitStyle.UNDOCUMENTED,
            supported_metrics=NinjaOneConnector.supported_metrics,
            credential_fields=(
                CredentialField("client_id", "Client app id", secret=False, hint="of an API Services (machine to machine) client app with the Client Credentials grant and the monitoring scope"),
                CredentialField("client_secret", "Client secret", hint="shown once, when the client app is made"),
                CredentialField("epoch_unit", "Timestamp unit", secret=False, hint="seconds or milliseconds: the NinjaOne pages do not say, so check one alert's createTime"),
                CredentialField("base_url", "API address", secret=False, hint="https://app.ninjarmm.com, or the host of the tenant's region"),
            ),
            factory=NinjaOneConnector,
            max_history_days=None,
            supports_backfill=False,
            notes=(
                "Devices (read in id order until a page is empty) and active alerts. Device, offline and active alert counts are the state when the sync ran, written on the window's last "
                "day; alerts created are the active alerts raised each day, so an alert reset before the sync is not seen. Names no rate limit. Written from NinjaOne's public API "
                "documentation and tested against a stand-in server. Never run against a live tenant: none is held."
            ),
        )
    )
    registry.register(
        ConnectorSpec(
            platform="autotask",
            label="Autotask PSA",
            auth_kind=AuthKind.STATIC_TOKEN,
            rate_limit_style=RateLimitStyle.REQUEST_COUNT,
            supported_metrics=AutotaskConnector.supported_metrics,
            credential_fields=(
                CredentialField("username", "API user", secret=False, hint="the email address of the API User (API-only) resource; its zone is looked up from it"),
                CredentialField("secret", "API user secret", hint="the API user's password"),
                CredentialField("integration_code", "API tracking identifier", hint="the integration code on the API user's Security tab (27 characters)"),
            ),
            factory=AutotaskConnector,
            max_history_days=None,
            supports_backfill=True,
            notes=(
                "Tickets opened and completed per day, resolution goals missed, and technician time in seconds, from the Tickets and TimeEntries queries (500 a page, paged by nextPageUrl). "
                "Looks up the user's zone first, serialises its requests, and stops before a call when fewer than 200 of the hour's 10,000 external requests are left "
                "(ThresholdInformation). Written from Autotask's public developer help and tested against a stand-in server. Never run against a live database: none is held."
            ),
        )
    )
    registry.register(
        ConnectorSpec(
            platform="connectwise",
            label="ConnectWise Manage (PSA)",
            auth_kind=AuthKind.STATIC_TOKEN,
            # No saved page states a limit (the third party figures disagree), so the style is the honest word for it.
            rate_limit_style=RateLimitStyle.UNDOCUMENTED,
            supported_metrics=ConnectWiseConnector.supported_metrics,
            credential_fields=(
                CredentialField("api_url", "API address", secret=False, hint="up to and including /apis/3.0, such as https://na.myconnectwise.net/v4_6_release/apis/3.0 (the host depends on the tenant's region)"),
                CredentialField("company_id", "Company id", secret=False, hint="the company id typed at the ConnectWise login"),
                CredentialField("public_key", "API member public key", hint="from the API member's API Keys tab"),
                CredentialField("private_key", "API member private key", hint="shown once, when the key pair is made"),
                CredentialField("client_id", "clientId", secret=False, hint="the integration clientId (a GUID) from the ConnectWise developer network"),
            ),
            factory=ConnectWiseConnector,
            max_history_days=None,
            supports_backfill=True,
            notes=(
                "Service tickets opened and closed per day, resolution goals missed, and technician time in seconds, from forward-only paged lists cut to the window here (the condition grammar "
                "is on no saved page). Written from third party descriptions (an OpenAPI file in an open source client and a blog post), because the developer portal needs a login that refuses a "
                "free mailbox address. Names no rate limit. Never run against a live tenant: none is held."
            ),
        )
    )
    registry.register(
        ConnectorSpec(
            platform="harvest",
            label="Harvest",
            auth_kind=AuthKind.STATIC_TOKEN,
            rate_limit_style=RateLimitStyle.REQUEST_COUNT,
            supported_metrics=HarvestConnector.supported_metrics,
            credential_fields=(
                CredentialField("account_id", "Account id", secret=False, hint="the numeric Harvest account id, shown beside the token in Harvest ID"),
                CredentialField("currency", "Currency", secret=False, hint="the ISO 4217 code of the account's projects: a connection sums one currency"),
                CredentialField("contact", "Contact", secret=False, hint="an email address or web address, which Harvest asks every request to carry in its User-Agent"),
                CredentialField("access_token", "Personal access token", hint="from the Developers section of Harvest ID; it reads what its user may read"),
            ),
            factory=HarvestConnector,
            max_history_days=None,
            supports_backfill=True,
            notes=(
                "Daily time tracked, billable time, entries logged and the billable amount from the v2 time entries, plus the projects' budgets in hours for a budget check. "
                "Pages follow links.next as given and never leave the Harvest host; the connector counts its own requests and stops before the 101st in 15 seconds. A key that "
                "may not read projects still gets the hour counts, without the amount. Never run against a live account: none is held."
            ),
        )
    )
    registry.register(
        ConnectorSpec(
            platform="msgraph",
            label="Microsoft 365 (SharePoint, Teams)",
            # An app signing in as itself with a client secret (client credentials), the same server to server shape as a Google service account.
            auth_kind=AuthKind.SERVICE_ACCOUNT,
            rate_limit_style=RateLimitStyle.REQUEST_COUNT,
            supported_metrics=MicrosoftGraphConnector.supported_metrics,
            credential_fields=(
                CredentialField("tenant_id", "Tenant id", secret=False, hint="the Microsoft Entra directory (tenant) id or its domain name"),
                CredentialField("client_id", "Application (client) id", secret=False, hint="of the app registration that holds the application permissions"),
                CredentialField("client_secret", "Client secret", hint="a secret of that app registration"),
                CredentialField("site_id", "SharePoint site id", secret=False, hint="ask Microsoft Graph for /sites/your-host:/sites/your-site and copy the id it answers with"),
                CredentialField("list_id", "SharePoint list id", secret=False, hint="the list that holds the project register: its id follows List= in the address of its settings page"),
            ),
            factory=MicrosoftGraphConnector,
            max_history_days=None,
            supports_backfill=True,
            notes=(
                "Daily rows created and modified in a SharePoint list (the register), and top level messages in one Teams channel when a team and channel are given. Signs in as the app "
                "(client credentials, Sites.Read.All and ChannelMessage.Read.All) and renews the token before it expires and on a 401. Also reads an Excel register by downloading the "
                "workbook with Files.Read.All, since the workbook endpoints do not take application permissions. Never run against a live tenant: none is held."
            ),
        )
    )
    registry.register(
        ConnectorSpec(
            platform="square",
            label="Square",
            auth_kind=AuthKind.OAUTH_REFRESH,
            rate_limit_style=RateLimitStyle.UNDOCUMENTED,
            supported_metrics=SquareConnector.supported_metrics,
            credential_fields=(
                CredentialField("location_id", "Location id", secret=False, hint="under Locations for your application in the Square Developer Console, one connection per location"),
                CredentialField("access_token", "Access token",
                                hint="the personal access token under your application's Credentials in the Developer Console (Production access token). "
                                     "An access token made through OAuth ends after 30 days; one with PAYMENTS_READ and MERCHANT_PROFILE_READ is enough"),
            ),
            factory=SquareConnector,
            max_history_days=None,
            supports_backfill=True,
            notes=(
                "Completed payments per location day from the Payments API: how many, their total and the refunded part. A day is cut at the "
                "location's local midnight. Square names no numeric rate limit on the pages read, so 429 RATE_LIMITED is retried with a bound. "
                "Never run against a live account: none is held."
            ),
        )
    )
    registry.register(
        ConnectorSpec(
            platform="quickbooks",
            label="QuickBooks Online",
            auth_kind=AuthKind.OAUTH_REFRESH,
            rate_limit_style=RateLimitStyle.REQUEST_COUNT,
            supported_metrics=QuickBooksConnector.supported_metrics,
            credential_fields=(
                CredentialField("realm_id", "Company (realm) id", secret=False, hint="the numeric realm id of the QuickBooks company"),
                CredentialField("client_id", "Client ID", secret=False, optional=True, hint="of your own app at developer.intuit.com, under Keys and credentials"),
                CredentialField("client_secret", "Client secret", optional=True, hint="shown with the client ID, for the same environment"),
                CredentialField("refresh_token", "Refresh token", optional=True,
                                hint="made with that app for the com.intuit.quickbooks.accounting scope, for instance in Intuit's OAuth 2.0 Playground"),
                _trial(INTUIT),
            ),
            renews=INTUIT,
            account_field="realm_id",
            steps=(
                "At developer.intuit.com make an app with the Accounting scope. Intuit gives its production client ID and client secret once the app details and "
                "the assessment questionnaire are filled in: copy them from Keys and credentials into the boxes below.",
                "Add https://developer.intuit.com/v2/OAuth2Playground/RedirectUrl to the app's production redirect URIs. Then open the OAuth 2.0 Playground, choose "
                "that app and the com.intuit.quickbooks.accounting scope, connect your company, and exchange the code for tokens.",
                "Copy the refresh token and the realm ID shown there into the boxes below.",
            ),
            link=("Open the OAuth 2.0 Playground", "https://developer.intuit.com/app/developer/playground", "client_id"),
            factory=_renewing(QuickBooksConnector, INTUIT),
            max_history_days=None,
            supports_backfill=True,
            notes=(
                "Invoices by invoice date from the query endpoint: count, total and open balance (restated by each sync). 500 requests a minute "
                "per realm, 10 a second; a 429 means wait 60 seconds, which is handed to the runner. Keeps a refresh token and stores the one Intuit answers with. Never run against a live company: none is held."
            ),
        )
    )
    registry.register(
        ConnectorSpec(
            platform="amazon_sp_api",
            label="Amazon Selling Partner API",
            auth_kind=AuthKind.OAUTH_REFRESH,
            rate_limit_style=RateLimitStyle.REQUEST_COUNT,
            supported_metrics=AmazonSpApiConnector.supported_metrics,
            credential_fields=(
                CredentialField("marketplace_ids", "Marketplace ids", secret=False, hint="comma separated, such as ATVPDKIKX0DER for amazon.com"),
                CredentialField("client_id", "LWA client id", secret=False, hint="Developer Console, the application's Login with Amazon credentials"),
                CredentialField("client_secret", "LWA client secret", hint="shown with the client id in the Developer Console"),
                CredentialField("refresh_token", "Seller refresh token", hint="given when the seller authorizes the application, or self authorized by a private developer"),
            ),
            factory=AmazonSpApiConnector,
            max_history_days=None,
            supports_backfill=True,
            notes=(
                "Orders per UTC day from getOrders (Orders API v0): how many, cancelled ones left out, and their total. An access token is asked "
                "from Login with Amazon and kept for its hour. getOrders allows one request a minute once its burst of 20 is spent, so a 429 is "
                "handed to the runner. Never run against a live seller account: none is held."
            ),
        )
    )
    registry.register(
        ConnectorSpec(
            platform="shopee",
            label="Shopee Open Platform",
            auth_kind=AuthKind.OAUTH_REFRESH,
            rate_limit_style=RateLimitStyle.REQUEST_COUNT,
            supported_metrics=ShopeeConnector.supported_metrics,
            credential_fields=(
                CredentialField("partner_id", "Partner id", secret=False, hint="the Open Platform console, the app's Partner_ID"),
                CredentialField("partner_key", "Partner key", hint="shown with the partner id; signs every request"),
                CredentialField("shop_id", "Shop id", secret=False, hint="given with the shop's authorization"),
                CredentialField("access_token", "Access token", hint="from the shop's authorization; lasts four hours"),
                CredentialField("refresh_token", "Refresh token", hint="from the same authorization; good for 30 days and once only, so the new one is stored on each renewal"),
            ),
            factory=ShopeeConnector,
            max_history_days=None,
            supports_backfill=True,
            notes=(
                "Orders per UTC creation day from get_order_list (15 day pieces, cursor paging) and get_order_detail (50 at a time): orders, cancelled "
                "orders, units, gross sales, refunds from returned items, net sales. Every request is signed with HMAC-SHA256. A refused access token is "
                "renewed once with the single use refresh token. Built and tested against a stand-in server written from the documentation: no Shopee "
                "partner app or seller account is held."
            ),
        )
    )
    registry.register(
        ConnectorSpec(
            platform="lazada",
            label="Lazada Open Platform",
            auth_kind=AuthKind.OAUTH_REFRESH,
            rate_limit_style=RateLimitStyle.REQUEST_COUNT,
            supported_metrics=LazadaConnector.supported_metrics,
            credential_fields=(
                CredentialField("app_key", "App key", secret=False, hint="the Lazada Open Platform console, the app's AppKey"),
                CredentialField("app_secret", "App secret", hint="shown with the app key; signs every request"),
                CredentialField("country", "Seller country", secret=False, hint="one of sg, th, my, vn, ph, id; picks the API host"),
                CredentialField("access_token", "Access token", hint="from the seller's authorization"),
                CredentialField("refresh_token", "Refresh token", hint="from the same authorization; a new one comes with each renewal"),
            ),
            factory=LazadaConnector,
            max_history_days=None,
            supports_backfill=True,
            notes=(
                "Orders per UTC creation day from GetOrders (offset paging) and GetMultipleOrderItems (50 orders at a time): orders, cancelled orders, "
                "units, gross sales, refunds from returned items, net sales. The signature is an uppercase HMAC-SHA256 over the sorted parameters. A "
                "refused access token is renewed once. Built and tested against a stand-in server written from the documentation: no Lazada app or seller "
                "account is held."
            ),
        )
    )
    registry.register(
        ConnectorSpec(
            platform="tiktok_shop",
            label="TikTok Shop Partner API",
            auth_kind=AuthKind.OAUTH_REFRESH,
            rate_limit_style=RateLimitStyle.REQUEST_COUNT,
            supported_metrics=TikTokShopConnector.supported_metrics,
            credential_fields=(
                CredentialField("app_key", "App key", secret=False, hint="Partner Center, the app's page"),
                CredentialField("app_secret", "App secret", hint="shown with the app key; signs every request"),
                CredentialField("shop_cipher", "Shop cipher", secret=False, hint="from Get Authorized Shops"),
                CredentialField("access_token", "Access token", hint="from the seller's authorization; lasts 7 days"),
                CredentialField("refresh_token", "Refresh token", hint="from the same authorization; a new one comes with each renewal"),
            ),
            factory=TikTokShopConnector,
            max_history_days=None,
            supports_backfill=True,
            notes=(
                "Orders per UTC creation day from Get Order List (page_token paging): orders, cancelled orders, units and gross sales. The saved order pages "
                "hold no refunded amount, so refunds and net sales are not written. The signature covers the path, the sorted query and the exact body. "
                "Built and tested against a stand-in server written from the documentation: no TikTok Shop partner app or seller account is held."
            ),
        )
    )
    registry.register(
        ConnectorSpec(
            platform="xero",
            label="Xero",
            auth_kind=AuthKind.OAUTH_REFRESH,
            rate_limit_style=RateLimitStyle.REQUEST_COUNT,
            supported_metrics=XeroConnector.supported_metrics,
            credential_fields=(
                CredentialField("tenant_id", "Organisation id", secret=False, optional=True,
                                hint="leave it empty when pasting a code; otherwise the tenantId GUID from the connections endpoint"),
                CredentialField("client_id", "Client id", secret=False, optional=True, hint="of your own Web app at developer.xero.com/app/manage"),
                CredentialField("client_secret", "Client secret", optional=True, hint="generated on the same page"),
                CredentialField("code", "Code from Xero", optional=True,
                                hint="open the approval page with your client id, press Allow access, and paste the whole address of the page that then does not "
                                     "load; a code works once"),
                CredentialField("refresh_token", "Refresh token", optional=True, hint="only if you already made one with this app; then leave the code empty"),
                _trial(XERO),
            ),
            renews=XERO,
            account_field="tenant_id",
            steps=(
                "At developer.xero.com/app/manage make an app of type Web app, with %s as its redirect URI." % XERO.redirect_uri,
                "Copy its client id, generate a client secret, and paste both into the boxes below.",
                "Open the approval page, sign in, choose the organisation and press Allow access. The browser then shows a page it cannot load at localhost: copy "
                "that page's whole address into Code from Xero.",
            ),
            link=("Open the approval page", _XERO_APPROVAL, "client_id"),
            factory=_renewing(XeroConnector, XERO),
            max_history_days=None,
            supports_backfill=True,
            notes=(
                "Sales invoices per day: count, total and open balance. Keeps a refresh token, which Xero replaces at every renewal, and stores the new one. "
                "Written from Xero's public pages and tested against a stand-in server."
            ),
        )
    )
    registry.register(
        ConnectorSpec(
            platform="odoo",
            label="Odoo",
            auth_kind=AuthKind.STATIC_TOKEN,
            rate_limit_style=RateLimitStyle.REQUEST_COUNT,
            supported_metrics=OdooConnector.supported_metrics,
            credential_fields=(
                CredentialField("base_url", "Server address", secret=False, hint="such as https://mycompany.example.com; the External JSON-2 API needs Odoo 19"),
                CredentialField("database", "Database", secret=False, hint="needed when the server hosts several databases", optional=True),
                CredentialField("api_key", "API key", hint="Preferences, Account Security, New API Key (or a dedicated bot user's); it lasts three months at most"),
            ),
            factory=OdooConnector,
            max_history_days=None,
            supports_backfill=True,
            notes=(
                "Confirmed sales orders per UTC order day from sale.order search_read through the External JSON-2 API: how many and their total. "
                "Run against a stand-in and against a real Odoo 19 Community server in Docker. Odoo names no rate limit on the page read, so 429 and 5xx are retried with a bound."
            ),
        )
    )
    registry.register(
        ConnectorSpec(
            platform="shopmonkey",
            label="Shopmonkey",
            auth_kind=AuthKind.STATIC_TOKEN,
            rate_limit_style=RateLimitStyle.REQUEST_COUNT,
            supported_metrics=ShopmonkeyConnector.supported_metrics,
            credential_fields=(
                CredentialField("currency", "Currency", secret=False, hint="the shop's ISO 4217 code, such as USD: the pages do not give it"),
                CredentialField("access_token", "API key", hint="Settings, Integration, API Keys in Shopmonkey; shown once"),
            ),
            factory=ShopmonkeyConnector,
            max_history_days=None,
            supports_backfill=True,
            notes=(
                "Work orders created per day and the cost of work orders invoiced per day, from the v3 orders list, cut into shop days. The list is "
                "scanned and filtered here because the pages give no filter syntax. 429 carries Retry-After and the per minute figures. "
                "Never run against a live shop: none is held."
            ),
        )
    )
    registry.register(
        ConnectorSpec(
            platform="servicem8",
            label="ServiceM8",
            auth_kind=AuthKind.STATIC_TOKEN,
            rate_limit_style=RateLimitStyle.REQUEST_COUNT,
            supported_metrics=ServiceM8Connector.supported_metrics,
            credential_fields=(
                CredentialField("api_key", "API key", hint="Settings, API Keys in ServiceM8, for your own account"),
                CredentialField("account_name", "Account name", secret=False, hint="only to tell two accounts apart", optional=True),
            ),
            factory=ServiceM8Connector,
            max_history_days=None,
            supports_backfill=True,
            notes="Jobs opened and completed per day from job.json. Built and tested against a stand-in server written from developer.servicem8.com.",
        )
    )
    registry.register(
        ConnectorSpec(
            platform="servicetitan",
            label="ServiceTitan",
            auth_kind=AuthKind.OAUTH_REFRESH,
            rate_limit_style=RateLimitStyle.UNDOCUMENTED,
            supported_metrics=ServiceTitanConnector.supported_metrics,
            credential_fields=(
                CredentialField("tenant_id", "Tenant id", secret=False, hint="shown at developer.servicetitan.io when signed in as a production environment user"),
                CredentialField("client_id", "Client id", secret=False, hint="in ServiceTitan under Settings, Integrations, API Application Access, where the client secret is generated too"),
                CredentialField("client_secret", "Client secret"),
                CredentialField("app_key", "App key", hint="the key of the app in the developer portal"),
                CredentialField("time_zone", "Time zone", secret=False, hint="such as America/New_York; UTC when empty", optional=True),
            ),
            factory=ServiceTitanConnector,
            max_history_days=None,
            supports_backfill=True,
            notes="Jobs opened and completed per day from the jpm jobs list. Built and tested against a stand-in server written from the vendor's developer pages.",
        )
    )


_register_builtin()
