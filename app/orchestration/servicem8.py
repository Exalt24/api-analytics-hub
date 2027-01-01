"""A client for the parts of ServiceM8's REST API a field service business needs: jobs, clients, and the token that goes with them.

Written from developer.servicem8.com (the authentication, filtering and pagination pages and the job reference, read 2026-12-19). What those pages say, and what this code does with it:
  * Two ways in. An API key is "only for use with your own ServiceM8 account, or when you're building a custom integration for a single client", sent as the `X-API-Key` header. An integration
    used by more than one client "must use OAuth 2.0": the token endpoint is https://go.servicem8.com/oauth/access_token, the grants are authorization_code and refresh_token, the token goes in
    `Authorization: Bearer` and "Access Tokens have a limited lifespan (currently one hour)". This client takes either and refreshes an expired OAuth token once, then retries the call.
  * Records are listed at `/api_1.0/<name>.json`. `$filter=FIELD OPERATOR 'VALUE'` takes eq, ne, gt and lt. Paging is by cursor: start with `cursor=-1`, the next one comes back in the
    `x-next-cursor` response header, `$top` (1 to 999) sets the page size, and `$top` on its own gives no next cursor. A cursor and a `$sort` cannot be combined, so a full read is unsorted.
  * Creating a record is a POST to the same path and the new uuid comes back in the `x-record-uuid` header.
UNVERIFIED (the pages do not say): that `$filter` and `cursor` can be sent together on job.json (the docs show no example of both); the exact 429 body; whether a token refresh also rotates the
refresh token. The stand-in in servicem8_fake.py makes its own choice for each and says so.
"""
from __future__ import annotations

import time
from typing import Any, Callable, Iterator

import httpx

from . import http
from .errors import ApiError, AuthError, UnreadableAnswer

DEFAULT_BASE = "https://api.servicem8.com"
TOKEN_URL = "https://go.servicem8.com/oauth/access_token"
MAX_TOP = 999
OPERATORS = ("eq", "ne", "gt", "lt")


def build_filter(field: str, operator: str, value: str) -> str:
    """`status eq 'Work Order'`. A quote in the value is refused rather than guessed at: the pages give no escape rule."""
    if operator not in OPERATORS:
        raise ValueError("ServiceM8 filters take %s, not %r" % (", ".join(OPERATORS), operator))
    if "'" in str(value) or not field.replace("_", "").isalnum():
        raise ValueError("a filter value cannot hold a quote and a field is a plain name")
    return "%s %s '%s'" % (field, operator, value)


class ServiceM8Client:
    def __init__(self, *, api_key: str | None = None, access_token: str | None = None, refresh_token: str | None = None, client_id: str | None = None,
                 client_secret: str | None = None, base_url: str = DEFAULT_BASE, token_url: str = TOKEN_URL, transport: httpx.BaseTransport | None = None,
                 sleep: Callable[[float], None] = time.sleep, max_retries: int = 4, max_wait: float = 60.0, timeout: float = 20.0):
        if (api_key is None) == (access_token is None):
            raise ValueError("give exactly one of api_key (one account) and access_token (OAuth 2.0)")
        if access_token is not None and refresh_token and not (client_id and client_secret):
            raise ValueError("refreshing a token needs client_id and client_secret")
        self._api_key, self._access, self._refresh = api_key, access_token, refresh_token
        self._cid, self._secret, self._token_url = client_id, client_secret, token_url
        self._client = httpx.Client(base_url=base_url.rstrip("/"), transport=transport, timeout=timeout)
        self._sleep, self._max_retries, self._max_wait = sleep, max_retries, max_wait
        self.refreshes = 0

    def close(self) -> None:
        self._client.close()

    def _auth(self) -> dict[str, str]:
        return {"X-API-Key": self._api_key} if self._api_key is not None else {"Authorization": "Bearer " + str(self._access)}

    def _refresh_token(self) -> None:
        if not self._refresh:
            raise AuthError(401, ["the access token expired and no refresh token is held"])
        response = self._client.post(self._token_url, data={"grant_type": "refresh_token", "client_id": self._cid, "client_secret": self._secret,
                                                            "refresh_token": self._refresh})
        if response.status_code != 200:
            raise AuthError(response.status_code, ["the refresh token was refused"])
        body = http.parsed(response)
        if not isinstance(body.get("access_token"), str):
            raise UnreadableAnswer(response.status_code, ["the token answer holds no access_token"])
        self._access = body["access_token"]
        self._refresh = body.get("refresh_token", self._refresh)
        self.refreshes += 1

    def _send(self, method: str, path: str, *, idempotent: bool = False, **kwargs: Any) -> httpx.Response:
        for attempt in (1, 2):
            try:
                return http.send(self._client, method, path, sleep=self._sleep, max_retries=self._max_retries, max_wait=self._max_wait,
                                 idempotent=idempotent, headers=self._auth(), **kwargs)
            except AuthError:
                # An OAuth token lives about an hour. One refresh, one retry; a second 401 is a real refusal.
                if attempt == 2 or self._api_key is not None:
                    raise
                self._refresh_token()
        raise AssertionError("unreachable")

    def list_all(self, name: str, *, filter: str | None = None, page_size: int = MAX_TOP) -> Iterator[dict[str, Any]]:
        """Every record of `name` (job, company, ...), following `x-next-cursor` until it stops coming."""
        if not 1 <= page_size <= MAX_TOP:
            raise ValueError("$top is 1 to %d" % MAX_TOP)
        cursor = "-1"
        seen_cursors: set[str] = set()
        while True:
            params: dict[str, str] = {"cursor": cursor, "$top": str(page_size)}
            if filter:
                params["$filter"] = filter
            response = self._send("GET", "/api_1.0/%s.json" % name, params=params)
            rows = http.parsed(response, list)
            yield from rows
            nxt = response.headers.get("x-next-cursor")
            if not nxt or not rows:
                return
            if nxt in seen_cursors:
                raise ApiError(response.status_code, ["the cursor did not advance: a repeated cursor would loop for ever"])
            seen_cursors.add(nxt)
            cursor = nxt

    def create(self, name: str, record: dict[str, Any]) -> str:
        """POST /api_1.0/<name>.json and return the new uuid from `x-record-uuid`. A create is not retried after a lost answer (OutcomeUnknown)."""
        response = self._send("POST", "/api_1.0/%s.json" % name, json=record)
        uuid = response.headers.get("x-record-uuid")
        if not uuid:
            raise ApiError(response.status_code, ["the create answered without x-record-uuid"])
        return uuid
