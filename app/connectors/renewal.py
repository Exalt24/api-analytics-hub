"""Access that lasts for the platforms whose access tokens end: Google, Intuit (QuickBooks), Xero and Shopify (its vendor is in shopify_access.py).

WHAT IS KEPT is what the vendor's own guide says to keep for work done with nobody there: the OAuth client's id and secret and a refresh token. Shopify can also do without the refresh token and ask again with the id and secret. A `Grant` sits on a
connector's HTTP client. It asks for an access token when the connector first needs one, again shortly before that one ends, and once more when a call answers 401.
A vendor that hands back a new refresh token (Intuit, Xero) has ended the old one or soon will, so the new one is written over the old BEFORE the lock that guards
the renewal is let go (`hold`, set by app/connectors/stored.py), and every renewal starts from what is stored at that moment.

An access token pasted on its own is still taken, for a short trial: a `Pasted` sits on the client instead and says, when the token is refused, that it has run out.

Written from the vendors' pages; which page says what is in docs/TOKEN_SOURCES.md.
"""
from __future__ import annotations

import asyncio
import json
import os
import time
from dataclasses import dataclass
from typing import Any, AsyncContextManager, Callable, Mapping
from urllib.parse import parse_qs, unquote, urlparse

import httpx

from app.crypto import Secret

from .base import AuthExpired, AuthRevoked, RateLimited, UpstreamBroken
from .common import Retrier, Retry, retry_after

#: An access token is renewed this many seconds before the vendor says it ends, so a request in flight does not outlive it.
EARLY = 120.0


@dataclass(frozen=True)
class Vendor:
    name: str
    token_url: str
    #: the variable an operator sets to put a stand-in in its place; a tenant never types an address
    variable: str
    #: the client id and secret go in a Basic header rather than the form
    basic: bool
    #: the page a person allows access on, and the address it sends them back to with the code; "" where the code is not traded here
    approve_url: str
    redirect_uri: str
    #: how long an access token lasts, in words
    lasts: str
    #: why a refresh token stops working, in words
    ends: str
    #: the header the access token goes in, and the word before it
    header: str = "Authorization"
    scheme: str = "Bearer "
    #: a refresh token is replaced when it is used, so the new one has to be kept
    rotates: bool = True
    #: a client id and secret alone are enough for a new access token
    client_credentials: bool = False
    #: the vendor's own refusals of a token request, in words; None leaves one to the rules below
    says: Callable[[httpx.Response], "str | None"] | None = None

    def url(self) -> str:
        return os.environ.get(self.variable) or self.token_url


GOOGLE = Vendor(
    "Google", "https://oauth2.googleapis.com/token", "GOOGLE_TOKEN_URL", False, "https://accounts.google.com/o/oauth2/v2/auth", "http://127.0.0.1", "about an hour",
    "access was taken back, it went unused for six months, or the app's publishing status is Testing, where a refresh token ends after seven days", rotates=False)
INTUIT = Vendor(
    "Intuit", "https://oauth.platform.intuit.com/oauth2/v1/tokens/bearer", "INTUIT_TOKEN_URL", True, "", "", "about an hour",
    "access was taken back, it went unused for 100 days, or it reached the end of its life")
XERO = Vendor(
    "Xero", "https://identity.xero.com/connect/token", "XERO_TOKEN_URL", True, "https://login.xero.com/identity/connect/authorize", "http://localhost/callback", "30 minutes",
    "access was taken back, or it went unused for 60 days")

XERO_CONNECTIONS_URL = "https://api.xero.com/connections"


class Grant(httpx.Auth):
    """One connection's refresh token (or, for a vendor that takes them alone, its client id and secret), and the access token made from it."""

    def __init__(self, vendor: Vendor, *, client_id: str, client_secret: str, refresh_token: str = "", retrier: Retrier | None = None,
                 clock: Callable[[], float] = time.monotonic):
        self.vendor = vendor
        self._client_id, self._secret, self._refresh = client_id, Secret(client_secret), Secret(refresh_token)
        self._started = refresh_token
        self._access: Secret | None = None
        self._until = 0.0
        self._lock = asyncio.Lock()
        self._retrier = retrier or Retrier()
        self._clock = clock
        #: Set by whoever stores the credential: a lock held for one renewal, giving the stored fields and a way to write the new token.
        self.hold: Callable[[], AsyncContextManager[Any]] | None = None

    def current(self) -> str:
        """For a connector that writes its own header: this object writes the real one over it, so before the first renewal any word will do."""
        return self._access.reveal() if self._access is not None else "not-issued-yet"

    async def access(self) -> str:
        """The access token as a word, for a caller that writes its own request: asked for now if there is none or it is about to end."""
        if self._access is None or self._clock() >= self._until:
            await self.renew(self._access)
        return self._access.reveal()

    def replaced(self) -> dict[str, str]:
        """The refresh token to store, when the vendor handed out another one."""
        return {"refresh_token": self._refresh.reveal()} if self._refresh.reveal() != self._started else {}

    async def async_auth_flow(self, request: httpx.Request):
        used = self._access
        if used is None or self._clock() >= self._until:
            await self.renew(used)
        used = self._access
        request.headers[self.vendor.header] = self.vendor.scheme + used.reveal()
        response = yield request
        if response.status_code == 401:
            await self.renew(used)
            request.headers[self.vendor.header] = self.vendor.scheme + self._access.reveal()
            yield request

    async def renew(self, stale: Secret | None) -> None:
        async with self._lock:
            if self._access is not stale:
                return  # another call renewed it while this one waited
            if self.hold is None:
                await self._ask()
                return
            async with self.hold() as stored:
                self._take_up(stored.values)
                before = self._refresh.reveal()
                await self._ask()
                if self._refresh.reveal() != before:
                    await stored.write({"refresh_token": self._refresh.reveal()})

    def _take_up(self, values: Mapping[str, str]) -> None:
        """What is stored now is newer than what this run began with: another run renewed it, or a person saved new credentials."""
        newest = values.get("refresh_token")
        if self._refresh.reveal():
            if not newest or newest == self._refresh.reveal():
                return
            self._refresh, self._started = Secret(newest), newest
        self._client_id = values.get("client_id") or self._client_id
        self._secret = Secret(values.get("client_secret") or self._secret.reveal())

    async def _ask(self) -> None:
        refresh = self._refresh.reveal()
        form = {"grant_type": "refresh_token", "refresh_token": refresh} if refresh else {"grant_type": "client_credentials"}
        body = await _token_call(self.vendor, self._client_id, self._secret.reveal(), form, self._retrier, self._refused)
        lifetime = body.get("expires_in")
        self._access = Secret(body["access_token"])
        self._until = self._clock() + (float(lifetime) - EARLY if str(lifetime).isdigit() else 0.0)
        newer = body.get("refresh_token")
        if isinstance(newer, str) and newer:
            self._refresh = Secret(newer)

    def _refused(self) -> AuthRevoked:
        how = "a new code" if self.vendor.redirect_uri else "a new refresh token"
        return AuthRevoked("%s no longer takes the refresh token (invalid_grant): %s. Update this connection's credentials with %s." % (self.vendor.name, self.vendor.ends, how))


class Pasted(httpx.Auth):
    """An access token pasted on its own. The connector writes the header; this only says what a refusal means."""

    def __init__(self, vendor: Vendor):
        self.vendor = vendor

    async def async_auth_flow(self, request: httpx.Request):
        response = yield request
        if response.status_code == 401:
            raise AuthExpired(runs_out(self.vendor, "refused"))


def runs_out(vendor: Vendor, when: str) -> str:
    also = "a client ID, client secret and %s" % ("code" if vendor.redirect_uri else "refresh token")
    if when == "refused":
        return ("%s refused the access token. One pasted on its own stops working %s after it is made: update this connection's credentials with %s, "
                "and it renews by itself." % (vendor.name, vendor.lasts, also))
    return ("This connection holds only an access token, which stops working %s after %s makes it. Update its credentials with %s, and it renews by itself."
            % (vendor.lasts, vendor.name, also))


async def _token_call(vendor: Vendor, client_id: str, client_secret: str, form: dict[str, str], retrier: Retrier, refused: Callable[[], Exception]) -> dict[str, Any]:
    """One answer of the token endpoint. A lost or busy answer is asked again with the same token: Google does not replace it, Xero still takes it for
    30 minutes, and Intuit changes its value only about once a day."""
    auth = None
    if vendor.basic:
        auth = httpx.BasicAuth(client_id, client_secret)
    else:
        form = {**form, "client_id": client_id, "client_secret": client_secret}

    def classify(response: httpx.Response) -> Retry | None:
        http = response.status_code
        if http == 200:
            return None
        if http == 429 or http >= 500:
            return Retry(retry_after(response), "HTTP %d" % http)
        try:
            error = str(response.json().get("error") or "")
        except (ValueError, AttributeError):
            error = ""
        if error == "invalid_grant":
            raise refused()
        if vendor.says is not None and (words := vendor.says(response)):
            raise AuthRevoked(words)
        if error in ("invalid_client", "unauthorized_client") or http == 401:
            raise AuthRevoked("%s did not take the client ID and client secret." % vendor.name)
        raise UpstreamBroken("%s refused the token request (HTTP %d %s)" % (vendor.name, http, error[:40]))

    async with httpx.AsyncClient(timeout=30.0) as client:
        response, _, _ = await retrier.run(lambda: client.post(vendor.url(), data=form, auth=auth, headers={"Accept": "application/json"}), classify)
    try:
        body = response.json()
    except ValueError:
        raise UpstreamBroken("%s answered the token request with a body that is not JSON" % vendor.name) from None
    if not isinstance(body, dict) or not isinstance(body.get("access_token"), str) or not body["access_token"]:
        raise UpstreamBroken("%s answered the token request with no access token" % vendor.name)
    return body


class BadCredentials(ValueError):
    """What a person typed cannot be kept. The message is for them and carries no secret."""


class BadCode(ValueError):
    """What a person pasted as the code cannot be used. The message is for them and carries no secret."""


def read_pasted(pasted: str) -> tuple[str, str | None]:
    """The code, and the QuickBooks company id when the address names one, from the whole address of the page a person was sent to, or from the code alone."""
    pasted = pasted.strip()
    if "://" not in pasted:
        return unquote(pasted), None
    query = parse_qs(urlparse(pasted).query)
    if query.get("error"):
        raise BadCode("The approval page answered %s, so there is no code. Open it again and allow the access." % query["error"][0][:60])
    if not query.get("code"):
        raise BadCode("That address holds no code. Paste the address of the page you were sent to after pressing Allow.")
    return query["code"][0], (query.get("realmId") or [None])[0]


async def exchange(vendor: Vendor, client_id: str, client_secret: str, code: str) -> dict[str, Any]:
    """Trade a code for tokens. A code works once, so the call is never sent twice."""

    def refused() -> BadCode:
        return BadCode("%s did not take that code. A code works once and only for a few minutes: open the approval page again and paste the new one." % vendor.name)

    body = await _token_call(vendor, client_id, client_secret, {"grant_type": "authorization_code", "code": code, "redirect_uri": vendor.redirect_uri},
                             Retrier(max_attempts=1), refused)
    if not isinstance(body.get("refresh_token"), str) or not body["refresh_token"]:
        raise BadCode("%s gave no refresh token for that code, so the connection could not renew itself. Open the approval page exactly as written and paste the new code." % vendor.name)
    return body


async def organisations(access_token: str) -> list[tuple[str, str]]:
    """The Xero organisations this access token was allowed into: (tenantId, name)."""
    url = os.environ.get("XERO_CONNECTIONS_URL") or XERO_CONNECTIONS_URL
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            response = await client.get(url, headers={"Authorization": "Bearer " + access_token, "Accept": "application/json"})
    except httpx.HTTPError as exc:
        raise RateLimited(None, "Xero could not be reached (%s)" % type(exc).__name__) from None
    try:
        rows = response.json() if response.status_code == 200 else None
    except ValueError:
        rows = None
    if not isinstance(rows, list):
        raise UpstreamBroken("Xero did not list the organisations (HTTP %d)" % response.status_code)
    return [(str(r.get("tenantId")), str(r.get("tenantName") or "")) for r in rows if isinstance(r, dict) and r.get("tenantType", "ORGANISATION") == "ORGANISATION"]

