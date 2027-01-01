"""Google Business Profile reviews client (Google My Business API v4.9): list a location's reviews and reply to one.

Written from https://developers.google.com/my-business/reference/rest/v4/accounts.locations.reviews (the resource, `list` and `updateReply`) and
tested against the stand-in server in `fakes.py`. It has not called Google: the API needs an approved Cloud project (a project without approval has
a quota of 0), and approval asks for a verified Business Profile that has been active for 60 days or more. Google also offers a newer reviews API
in alpha (v1alpha), which this does not use.

    GET https://mybusiness.googleapis.com/v4/accounts/{a}/locations/{l}/reviews?pageSize=50&pageToken=...   newest update first
    PUT https://mybusiness.googleapis.com/v4/accounts/{a}/locations/{l}/reviews/{r}/reply   {"comment": "..."}   at most 4096 bytes

`Authorization: Bearer` carries an already issued token for the `business.manage` scope. The performance figures of the same listing are read by
`app/connectors/gbp.py`.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import httpx

from app.connectors.base import AuthExpired, AuthRevoked, UpstreamBroken
from app.connectors.common import Retrier, Retry, retry_after
from app.crypto import Secret

from .helpscout import timestamp

BASE_URL = "https://mybusiness.googleapis.com"
PAGE_SIZE = 50
MAX_REPLY_BYTES = 4096
STARS = {"ONE": 1, "TWO": 2, "THREE": 3, "FOUR": 4, "FIVE": 5}

_LOCATION_RE = re.compile(r"^accounts/[0-9]+/locations/[0-9]+$")
_REVIEW_RE = re.compile(r"^accounts/[0-9]+/locations/[0-9]+/reviews/[A-Za-z0-9_-]+$")


@dataclass(frozen=True)
class Review:
    name: str
    reviewer: str
    stars: int
    comment: str
    created_at: datetime
    #: True when there is a reply that Google has not rejected.
    answered: bool
    #: PENDING, APPROVED or REJECTED (Google moderates a reply); empty when there is no reply or no state.
    reply_state: str = ""


def parse_review(row: Any) -> Review:
    if not isinstance(row, dict) or not isinstance(row.get("name"), str):
        raise UpstreamBroken("a review is not an object with a name")
    stars = STARS.get(row.get("starRating"))
    if stars is None:
        raise UpstreamBroken("a review has no readable star rating")
    reviewer = row.get("reviewer") or {}
    reply = row.get("reviewReply")
    return Review(
        name=row["name"],
        reviewer="Anonymous" if reviewer.get("isAnonymous") else str(reviewer.get("displayName") or ""),
        stars=stars,
        comment=str(row.get("comment") or ""),  # a rating can come without text
        created_at=timestamp(row.get("createTime"), "createTime of a review"),
        answered=bool(reply) and reply.get("reviewReplyState") != "REJECTED",
        reply_state=str((reply or {}).get("reviewReplyState") or ""),
    )


class GoogleReviewsClient:
    def __init__(self, *, location: str, access_token: str, base_url: str = BASE_URL,
                 client: httpx.AsyncClient | None = None, retrier: Retrier | None = None):
        if not _LOCATION_RE.match(location):
            raise ValueError("location must look like accounts/123/locations/456, got %r" % (location,))
        self.location = location
        self._token = Secret(access_token)
        self._base = base_url.rstrip("/")
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(timeout=30.0)
        self._retrier = retrier or Retrier()

    def __repr__(self) -> str:
        return "GoogleReviewsClient(location=%r, base_url=%r)" % (self.location, self._base)

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    def sign_with(self, auth: httpx.Auth) -> None:
        """Put a renewing token (app/connectors/renewal.py) in charge of the requests, in place of the one given."""
        self._client.auth = auth

    def _classify(self, response: httpx.Response) -> Retry | None:
        http = response.status_code
        if http == 200:
            return None
        if http == 401:
            raise AuthExpired("the access token was rejected (HTTP 401)")
        if http in (403, 404):
            raise AuthRevoked("no access to %s (HTTP %d)" % (self.location, http))
        if http == 429 or http >= 500:
            return Retry(retry_after(response), "HTTP %d" % http)
        raise UpstreamBroken("Google refused the request (HTTP %d)" % http)

    async def _request(self, method: str, url: str, **kwargs: Any) -> dict:
        def send():
            return self._client.request(method, url, headers={"Authorization": "Bearer " + self._token.reveal()}, **kwargs)

        response, _, _ = await self._retrier.run(send, self._classify)
        try:
            body = response.json()
        except ValueError:
            raise UpstreamBroken("Google answered 200 with a body that is not JSON") from None
        if not isinstance(body, dict) or "error" in body:
            raise UpstreamBroken("Google answered 200 with something other than a result")
        return body

    async def reviews(self) -> list[Review]:
        url = "%s/v4/%s/reviews" % (self._base, self.location)
        found: dict[str, Review] = {}
        seen: set[str] = set()
        token = ""
        while True:
            params = {"pageSize": str(PAGE_SIZE)}
            if token:
                params["pageToken"] = token
            body = await self._request("GET", url, params=params)
            for row in body.get("reviews", []):  # left out when there are none
                review = parse_review(row)
                found[review.name] = review
            token = body.get("nextPageToken") or ""
            if not token:
                return list(found.values())
            if token in seen:
                raise UpstreamBroken("the same page token came back")
            seen.add(token)

    async def reply(self, review_name: str, comment: str) -> None:
        """Create or replace the public reply to one of this location's reviews. Google moderates it before it shows."""
        if not _REVIEW_RE.match(review_name) or not review_name.startswith(self.location + "/reviews/"):
            raise ValueError("%r is not a review of %s" % (review_name, self.location))
        if not comment.strip():
            raise ValueError("a reply cannot be empty")
        if len(comment.encode("utf-8")) > MAX_REPLY_BYTES:
            raise ValueError("a reply can be at most %d bytes" % MAX_REPLY_BYTES)
        await self._request("PUT", "%s/v4/%s/reply" % (self._base, review_name), json={"comment": comment})
