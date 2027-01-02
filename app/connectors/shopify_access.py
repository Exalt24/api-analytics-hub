"""What a Shopify store connection signs in with, and which of the three a person gave.

1. An Admin API access token on its own. One from an app made in the store admin never ends; one from a Dev Dashboard app ends within 24 hours. Shopify
   writes both the same way and no answer of the Admin API tells them apart, so the token is kept and used as it is, and that is what the person is told.
2. A Dev Dashboard app's client ID and client secret (the client credentials grant): a token for 24 hours is asked for whenever one is needed. Shopify
   gives it only when the app and the store are in the same organisation.
3. The same two with an expiring offline token's refresh token: a token for an hour, and a new refresh token each time, stored over the old one.

Written from Shopify's pages, and the refusals from what a development store answered: docs/TOKEN_SOURCES.md.
"""
from __future__ import annotations

import dataclasses
import os
import re
from typing import Mapping

import httpx

from app.pasted import pasted
from . import env_access
from .renewal import BadCredentials, Grant, Vendor
from .shopify import ShopifyConnector
from .shopify_oauth import OAuthError, validate_shop_domain


def _says(response: httpx.Response) -> str | None:
    """Shopify's refusals of a token request, in words for the person who can act on them. invalid_grant is left to the refresh token's own message."""
    if response.status_code == 404:
        return "Shopify has no store at that address."
    try:
        body = response.json()
        error, said = str(body.get("error") or ""), str(body.get("error_description") or "")
    except (ValueError, AttributeError):
        # some refusals come as a page that reads "Oauth error <name>: ..."
        found = re.search(r"Oauth error (\w+)", response.text)
        error, said = (found.group(1) if found else ""), ""
    if error == "application_cannot_be_found":
        return "Shopify did not take the client ID: no app has that client ID."
    if error == "invalid_request" and "client secret" in said:
        return "Shopify did not take the client ID or client secret."
    if error == "shop_not_permitted":
        return ("Shopify gives a token for a client ID and secret only when the app and the store are in the same Shopify organisation. For a store in "
                "another one, give a refresh token or an access token.")
    if error == "app_not_installed":
        return "This app is not installed on this store. Install it, then try again."
    return None


SHOPIFY = Vendor(
    "Shopify", "https://{shop}/admin/oauth/access_token", "SHOPIFY_TOKEN_URL", False, "", "", "24 hours",
    "the app was removed from the store, the token was not used for 90 days, or a newer one took its place",
    header="X-Shopify-Access-Token", scheme="", client_credentials=True, says=_says)


def vendor(shop: str) -> Vendor:
    """Shopify's token endpoint is the store's own. The address is checked first, because the client secret is sent to it."""
    try:
        address = validate_shop_domain(shop)
    except OAuthError as exc:
        raise ValueError(str(exc)) from None
    return dataclasses.replace(SHOPIFY, token_url=SHOPIFY.token_url.format(shop=address))


#: What a person is told about the kind that was kept.
KEPT = {
    "token": "Kept as an access token on its own. Shopify's tokens do not say when they end: one from an app made in the store admin never does, one from a "
             "Dev Dashboard app stops within 24 hours. For a Dev Dashboard app, give its client ID and client secret instead.",
    "client": "Kept as a client ID and client secret. The connection asks Shopify for a new 24-hour token whenever it needs one.",
    "refresh": "Kept as an expiring offline token. It renews every hour and the refresh token is replaced each time. Shopify ends it after 90 days "
               "without a renewal.",
}
#: The same, in a few words beside a store.
SHORT = {"token": "access token", "client": "renews itself (client ID and secret)", "refresh": "renews itself (refresh token)"}

_PREFIX = {"shpss_": "That is the app's client secret, not an access token.", "shprt_": "That is a refresh token, not an access token.",
           "atkn_": "That is a Shopify CLI token, not an access token of the store."}


def from_env(shop: str, env: Mapping[str, str] | None = None) -> Grant | None:
    """What renews for a script (SHOPIFY_CLIENT_ID and SHOPIFY_CLIENT_SECRET, or SHOPIFY_TOKEN_FILE), or None to go on with the token it was given."""
    env = os.environ if env is None else env
    if not any(env.get("SHOPIFY_" + name) for name in ("TOKEN_FILE", "CLIENT_ID", "CLIENT_SECRET", "REFRESH_TOKEN")):
        return None  # before the shop is looked at: a script given only a token keeps whatever address it was given
    return env_access.grant(vendor(shop), "SHOPIFY", env)


def kind(values: dict[str, str]) -> str:
    if values.get("refresh_token"):
        return "refresh"
    return "client" if values.get("client_secret") else "token"


def typed(given: dict[str, str | None]) -> dict[str, str]:
    """What a person typed, as the fields of one kind. What renews wins over an access token given beside it."""
    values = {key: pasted(given.get(key) or "") for key in ("access_token", "client_id", "client_secret", "refresh_token")}
    if not all(value.isascii() for value in values.values()):
        raise BadCredentials("That holds a character that cannot be part of a Shopify key, such as a curly quote. Copy it again and paste it.")
    token, ident, secret, refresh = values.values()
    if ident or secret or refresh:
        if not (ident and secret):
            lacking = [words for words, value in (("client ID", ident), ("client secret", secret)) if not value]
            raise BadCredentials("Give the app's %s too." % " and ".join(lacking))
        if secret.startswith(("shpat_", "shpca_", "shpua_")):
            raise BadCredentials("That is an access token, not the client secret.")
        if refresh.startswith(("shpat_", "shpca_", "shpua_")):
            raise BadCredentials("That is an access token, not a refresh token.")
        return {key: value for key, value in (("client_id", ident), ("client_secret", secret), ("refresh_token", refresh)) if value}
    if not token:
        raise BadCredentials("Give an access token, or a Dev Dashboard app's client ID and client secret.")
    for prefix, words in _PREFIX.items():
        if token.startswith(prefix):
            raise BadCredentials(words)
    return {"access_token": token}


def connect(*, shop_domain: str, access_token: str | None = None, client_id: str = "", client_secret: str = "", refresh_token: str = "",
            **kwargs) -> ShopifyConnector:
    """The connector of one stored connection (the registry's factory)."""
    if client_id and client_secret:
        renewing = Grant(vendor(shop_domain), client_id=client_id, client_secret=client_secret, refresh_token=refresh_token)
        made = ShopifyConnector(shop_domain=shop_domain, token_provider=renewing.current, **kwargs)
        made.grant = renewing
        made.sign_with(renewing)
        return made
    if not access_token:
        raise ValueError("shopify is missing credentials: ['access_token'] (or client_id and client_secret)")
    return ShopifyConnector(shop_domain=shop_domain, access_token=access_token, **kwargs)
