"""A stand-in OAuth token endpoint for Google, Intuit, Xero and Shopify, for tests and local runs. Written from the vendors' pages (docs/TOKEN_SOURCES.md), not a
recording of them.

`POST /token` takes the grants the hub uses. Google reads the client id and secret from the form and keeps the refresh token it gave; Intuit and Xero read them
from a Basic header and answer with a new refresh token. This stand-in ends the old one AT ONCE, which is stricter than either vendor (both still take it for a
while), so that a renewal that spends a token twice shows. `GET /connections` is Xero's list of the organisations a token was allowed into.

Shopify takes `client_credentials` (a token for 24 hours, no refresh token) and `refresh_token` (a token for an hour and a new refresh token). The statuses and
error names for a wrong secret, an unknown client id and a dead refresh token are the ones a real development store answered on 2027-01-01; `shop_not_permitted`
and `app_not_installed` are named by Shopify's page, and that they come as the same JSON shape is an assumption of this stand-in.
"""
from __future__ import annotations

import base64
from typing import Callable
from urllib.parse import parse_qs

from .fake_http import Answer, FakeHTTP, Seen


class FakeTokens(FakeHTTP):
    def __init__(self, vendor: str, *, client_id: str = "the-client", client_secret: str = "the-secret"):
        super().__init__()
        self.vendor, self.client_id, self.client_secret = vendor, client_id, client_secret
        self._made = 1
        #: refresh tokens that still work
        self._live: list[str] = ["rt-1"]
        #: code -> redirect address it was asked with
        self._codes: dict[str, str] = {}
        #: told every access token as it is issued, so a stand-in data server can take it
        self.issued_to: Callable[[str], None] = lambda access: None
        self.access_issued: set[str] = set()
        #: the grant type of every token request that was answered with tokens
        self.grants: list[str] = []
        #: how many token requests were answered invalid_grant
        self.refused = 0
        self.organisations: list[tuple[str, str]] = []
        #: Google leaves the scope out of the answer here unless a test names one
        self.scope = ""
        #: a Shopify error name every client credentials request is answered with, such as shop_not_permitted
        self.shop_refusal = ""

    @property
    def token_url(self) -> str:
        return self.url + "/token"

    @property
    def connections_url(self) -> str:
        return self.url + "/connections"

    @property
    def live_refresh_token(self) -> str:
        return self._live[-1]

    def another_refresh_token(self) -> str:
        """A person makes a second one; the first still works."""
        self._made += 1
        self._live.append("rt-%d" % self._made)
        return self._live[-1]

    def revoke(self) -> None:
        self._live.clear()

    def approve(self, redirect_uri: str) -> str:
        """A person presses Allow: the code their browser is sent back with."""
        code = "code-%d" % (len(self._codes) + 1)
        self._codes[code] = redirect_uri
        return code

    @staticmethod
    def _error(status: int, error: str) -> Answer:
        return status, {}, {"error": error}

    def answer(self, seen: Seen) -> Answer:
        if seen.path == "/connections":
            if seen.headers.get("authorization", "").removeprefix("Bearer ") not in self.access_issued:
                return self._error(401, "unauthorized")
            return 200, {}, [{"id": ident, "tenantId": ident, "tenantType": "ORGANISATION", "tenantName": name} for ident, name in self.organisations]
        if seen.path != "/token" or seen.method != "POST":
            return self._error(404, "not_found")
        form = {k: v[0] for k, v in parse_qs(seen.body.decode()).items()}
        if self.vendor == "shopify":
            return self._shopify(form)
        if self.vendor == "google":
            given = (form.get("client_id"), form.get("client_secret"))
        else:
            basic = seen.headers.get("authorization", "").removeprefix("Basic ")
            given = tuple(base64.b64decode(basic).decode().split(":", 1)) if basic else (None, None)
        if given != (self.client_id, self.client_secret):
            return self._error(401, "invalid_client")
        grant = form.get("grant_type")
        body = {"token_type": "Bearer", "expires_in": 1800 if self.vendor == "xero" else 3600}
        if grant == "authorization_code":
            if self._codes.pop(form.get("code", ""), None) != form.get("redirect_uri"):
                self.refused += 1
                return self._error(400, "invalid_grant")
            body["refresh_token"] = self.another_refresh_token()
            if self.scope:
                body["scope"] = self.scope
        elif grant == "refresh_token":
            old = form.get("refresh_token", "")
            if old not in self._live:
                self.refused += 1
                return self._error(400, "invalid_grant")
            if self.vendor != "google":
                self._live.remove(old)
                body["refresh_token"] = self.another_refresh_token()
        else:
            return self._error(400, "unsupported_grant_type")
        return self._issue(grant, body)

    def _issue(self, grant: str, body: dict) -> Answer:
        access = "access-%d" % (len(self.access_issued) + 1)
        self.access_issued.add(access)
        self.issued_to(access)
        self.grants.append(grant)
        return 200, {}, {"access_token": access, **body}

    def _shopify(self, form: dict[str, str]) -> Answer:
        def refused(error: str, said: str) -> Answer:
            return 400, {}, {"error": error, "error_description": said}

        if form.get("client_id") != self.client_id:
            return refused("application_cannot_be_found", "Could not find Shopify API application with api_key %s" % form.get("client_id"))
        if form.get("client_secret") != self.client_secret:
            return refused("invalid_request", "Missing or invalid client secret")  # the words a real store answered
        grant = form.get("grant_type")
        if grant == "client_credentials":
            if self.shop_refusal:
                return refused(self.shop_refusal, "Oauth error %s" % self.shop_refusal)
            return self._issue(grant, {"scope": "read_orders", "expires_in": 86399})
        if grant == "refresh_token":
            old = form.get("refresh_token", "")
            if old not in self._live:
                self.refused += 1
                return 401, {}, {"error": "invalid_grant", "error_description": "This request requires an active refresh_token"}
            self._live.remove(old)
            return self._issue(grant, {"scope": "read_orders", "expires_in": 3600, "refresh_token": self.another_refresh_token(), "refresh_token_expires_in": 7776000})
        return refused("unsupported_grant_type", "unsupported_grant_type")
