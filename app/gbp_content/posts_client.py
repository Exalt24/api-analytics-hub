"""Google Business Profile local posts client (Google My Business API v4.9): list a location's posts and create one.

    GET  https://mybusiness.googleapis.com/v4/accounts/{a}/locations/{l}/localPosts?pageSize=100&pageToken=...
    POST https://mybusiness.googleapis.com/v4/accounts/{a}/locations/{l}/localPosts   {"languageCode", "summary", "topicType": "STANDARD"}

A CREATE IS SENT ONCE AND NEVER REPEATED HERE. The create page lists no request id or idempotency key, so when the answer does not arrive (a dropped
connection, a timeout, a 5xx) nobody knows whether the post exists. That is raised as `OutcomeUnknown`, and the publisher settles it by listing the
posts before it sends anything again. A 429 is read as "not processed" (an assumption: the pages do not say so in those words).

Written from the pages named in docs/GBP_CONTENT_SOURCES.md and tested against the stand-in in `fakes.py`. It has not called Google.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import httpx

from app.connectors.base import AuthExpired, AuthRevoked, ConnectorError, RateLimited, UpstreamBroken
from app.connectors.common import Retrier, Retry, retry_after
from app.crypto import Secret
from app.support.google_reviews import _LOCATION_RE, BASE_URL

PAGE_SIZE = 100


class OutcomeUnknown(ConnectorError):
    """A create whose result was never read. The post may or may not exist."""

    retryable = True
    code = "outcome_unknown"


@dataclass(frozen=True)
class RemotePost:
    name: str
    summary: str
    state: str


def parse_post(row: Any) -> RemotePost:
    if not isinstance(row, dict) or not isinstance(row.get("name"), str):
        raise UpstreamBroken("a local post is not an object with a name")
    return RemotePost(row["name"], str(row.get("summary") or ""), str(row.get("state") or ""))


class LocalPostsClient:
    def __init__(self, *, location: str, access_token: str, base_url: str = BASE_URL,
                 client: httpx.AsyncClient | None = None, retrier: Retrier | None = None):
        if not _LOCATION_RE.match(location):
            raise ValueError("location must look like accounts/123/locations/456, got %r" % (location,))
        self.location = location
        self._token = Secret(access_token)
        self._url = "%s/v4/%s/localPosts" % (base_url.rstrip("/"), location)
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(timeout=30.0)
        self._retrier = retrier or Retrier()

    def __repr__(self) -> str:
        return "LocalPostsClient(location=%r)" % self.location

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    def sign_with(self, auth: httpx.Auth) -> None:
        """Put a renewing token (app/connectors/renewal.py) in charge of the requests, in place of the one given."""
        self._client.auth = auth

    def _headers(self) -> dict[str, str]:
        return {"Authorization": "Bearer " + self._token.reveal()}

    def _refuse(self, http: int) -> None:
        if http == 401:
            raise AuthExpired("the access token was rejected (HTTP 401)")
        if http in (403, 404):
            raise AuthRevoked("no access to %s (HTTP %d)" % (self.location, http))

    def _classify(self, response: httpx.Response) -> Retry | None:
        http = response.status_code
        if http == 200:
            return None
        self._refuse(http)
        if http == 429 or http >= 500:
            return Retry(retry_after(response), "HTTP %d" % http)
        raise UpstreamBroken("Google refused the request (HTTP %d)" % http)

    async def posts(self) -> list[RemotePost]:
        found: dict[str, RemotePost] = {}
        seen: set[str] = set()
        token = ""
        while True:
            params = {"pageSize": str(PAGE_SIZE)}
            if token:
                params["pageToken"] = token

            def send():
                return self._client.get(self._url, params=params, headers=self._headers())

            response, _, _ = await self._retrier.run(send, self._classify)
            try:
                body = response.json()
                rows = body.get("localPosts", [])
            except (ValueError, AttributeError):
                raise UpstreamBroken("Google answered 200 with something other than a result") from None
            for row in rows:
                post = parse_post(row)
                found[post.name] = post
            token = body.get("nextPageToken") or ""
            if not token:
                return list(found.values())
            if token in seen:
                raise UpstreamBroken("the same page token came back")
            seen.add(token)

    async def create(self, summary: str, *, language: str = "en-US") -> RemotePost:
        """Publish a STANDARD post now. One attempt; see the module docstring for why."""
        payload = {"languageCode": language, "summary": summary, "topicType": "STANDARD"}
        try:
            response = await self._client.post(self._url, json=payload, headers=self._headers())
        except httpx.HTTPError as exc:
            raise OutcomeUnknown("no answer (%s)" % type(exc).__name__) from None
        http = response.status_code
        self._refuse(http)
        if http == 429:
            raise RateLimited(retry_after(response), "HTTP 429")
        if 400 <= http < 500 and http != 408:
            raise UpstreamBroken("Google refused the post (HTTP %d)" % http)
        if http != 200:
            raise OutcomeUnknown("HTTP %d" % http)
        try:
            return parse_post(response.json())
        except (ValueError, UpstreamBroken):
            raise OutcomeUnknown("HTTP 200 with a body that is not a post") from None
