"""Help Scout Inbox (Mailbox) API client: conversations, customers and tags.

Written from the pages under https://developer.helpscout.com/mailbox-api and tested against the stand-in server in `fakes.py`. It has not called a
Help Scout account.

WHAT IT CALLS
    POST /v2/oauth2/token                        client credentials, for an internal integration; the token lasts two days, a 401 asks for a new one
    GET  /v3/conversations                       cursor pagination: follow `_links.next.href` until it is absent (the v2 list is deprecated)
    GET  /v2/customers/{id}
    GET  /v2/tags                                page pagination
    PUT  /v2/conversations/{id}/tags             REPLACES the whole tag list, so `add_tags` sends the old names along with the new ones

A rate limited request answers 429 with `X-RateLimit-Retry-After` in seconds. A `next` link that leaves the configured host is refused, so the
access token is never sent anywhere else.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlsplit

import httpx

from app.connectors.base import AuthExpired, AuthRevoked, UpstreamBroken
from app.connectors.common import Retrier, Retry
from app.crypto import Secret

BASE_URL = "https://api.helpscout.net"
#: A stop for a server that never stops offering a next page.
MAX_PAGES = 10_000


@dataclass(frozen=True)
class Conversation:
    id: int
    number: int
    subject: str
    status: str
    tags: tuple[str, ...]
    customer_id: int | None
    created_at: datetime
    #: Set while the customer is waiting for an answer.
    waiting_since: datetime | None


@dataclass(frozen=True)
class Customer:
    id: int
    name: str
    organization: str
    conversation_count: int


def timestamp(value: Any, what: str) -> datetime:
    """An RFC 3339 time with a zone, as UTC."""
    if not isinstance(value, str):
        raise UpstreamBroken("%s is missing or not text" % what)
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise UpstreamBroken("%s is not a timestamp" % what) from None
    if parsed.tzinfo is None:
        raise UpstreamBroken("%s has no time zone" % what)
    return parsed.astimezone(timezone.utc)


def _integer(value: Any, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise UpstreamBroken("%s is not a whole number" % what)
    return value


def parse_conversation(row: Any) -> Conversation:
    if not isinstance(row, dict):
        raise UpstreamBroken("a conversation is not an object")
    ident = _integer(row.get("id"), "a conversation id")
    tags = row.get("tags") or []
    if not isinstance(tags, list) or not all(isinstance(t, dict) and isinstance(t.get("tag"), str) for t in tags):
        raise UpstreamBroken("conversation %d has a tag list that cannot be read" % ident)
    customer = row.get("primaryCustomer") or {}
    waiting = (row.get("customerWaitingSince") or {}).get("time")
    return Conversation(
        id=ident,
        number=_integer(row.get("number"), "a conversation number"),
        subject=str(row.get("subject") or ""),
        status=str(row.get("status") or ""),
        tags=tuple(t["tag"] for t in tags),
        customer_id=_integer(customer["id"], "a customer id") if "id" in customer else None,
        created_at=timestamp(row.get("createdAt"), "createdAt of conversation %d" % ident),
        waiting_since=timestamp(waiting, "customerWaitingSince of conversation %d" % ident) if waiting else None,
    )


class HelpScoutClient:
    def __init__(self, *, app_id: str, app_secret: str, base_url: str = BASE_URL,
                 client: httpx.AsyncClient | None = None, retrier: Retrier | None = None):
        if not app_id or not app_secret:
            raise ValueError("give the app id and app secret of a Help Scout OAuth2 application")
        self.app_id = app_id
        self._secret = Secret(app_secret)
        self._base = base_url.rstrip("/")
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(timeout=30.0)
        self._retrier = retrier or Retrier()
        self._token: Secret | None = None

    def __repr__(self) -> str:
        return "HelpScoutClient(app_id=%r, base_url=%r)" % (self.app_id, self._base)

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    # ------------------------------------------------------------------ transport

    def _classify(self, response: httpx.Response) -> Retry | None:
        http = response.status_code
        if http in (200, 201, 204, 401):
            return None
        if http == 403:
            raise AuthRevoked("Help Scout refused the request (HTTP 403)")
        if http == 429:
            raw = response.headers.get("X-RateLimit-Retry-After", "")
            return Retry(float(raw) if raw.isdigit() else None, "HTTP 429")
        if http >= 500:
            return Retry(None, "HTTP %d" % http)
        raise UpstreamBroken("Help Scout refused the request (HTTP %d)" % http)

    async def _sign_in(self) -> None:
        form = {"grant_type": "client_credentials", "client_id": self.app_id, "client_secret": self._secret.reveal()}
        response, _, _ = await self._retrier.run(
            lambda: self._client.post(self._base + "/v2/oauth2/token", data=form), self._classify)
        if response.status_code == 401:
            raise AuthExpired("Help Scout rejected the application id and secret")
        token = self._object(response).get("access_token")
        if not isinstance(token, str) or not token:
            raise UpstreamBroken("Help Scout issued no access token")
        self._token = Secret(token)

    async def _request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        if self._token is None:
            await self._sign_in()
        for fresh in (False, True):
            def send():
                return self._client.request(method, url, headers={"Authorization": "Bearer " + self._token.reveal()}, **kwargs)

            response, _, _ = await self._retrier.run(send, self._classify)
            if response.status_code != 401:
                return response
            if not fresh:
                await self._sign_in()
        raise AuthExpired("Help Scout rejected a newly issued token (HTTP 401)")

    @staticmethod
    def _object(response: httpx.Response) -> dict:
        try:
            body = response.json()
        except ValueError:
            raise UpstreamBroken("Help Scout answered with a body that is not JSON") from None
        if not isinstance(body, dict):
            raise UpstreamBroken("Help Scout answered with something other than an object")
        return body

    @staticmethod
    def _embedded(body: dict, key: str) -> list:
        # An empty result may carry no _embedded block at all.
        rows = (body.get("_embedded") or {}).get(key, [])
        if not isinstance(rows, list):
            raise UpstreamBroken("_embedded.%s is not a list" % key)
        return rows

    # ------------------------------------------------------------------ reads

    async def conversations(self, *, status: str = "open", created_since: datetime | None = None) -> list[Conversation]:
        url: str | None = self._base + "/v3/conversations"
        params: dict[str, str] | None = {"status": status}
        if created_since is not None:
            params["createdSince"] = created_since.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        found: dict[int, Conversation] = {}
        seen: set[str] = set()
        while url:
            body = self._object(await self._request("GET", url, params=params))
            for row in self._embedded(body, "conversations"):
                conversation = parse_conversation(row)
                found[conversation.id] = conversation
            url = ((body.get("_links") or {}).get("next") or {}).get("href")
            params = None  # the next link carries the whole query
            if url:
                if urlsplit(url)[:2] != urlsplit(self._base)[:2]:
                    raise UpstreamBroken("the next page link leaves the Help Scout host")
                if url in seen or len(seen) >= MAX_PAGES:
                    raise UpstreamBroken("the next page links do not end")
                seen.add(url)
        return list(found.values())

    async def customer(self, customer_id: int) -> Customer:
        body = self._object(await self._request("GET", "%s/v2/customers/%d" % (self._base, customer_id)))
        name = " ".join(p for p in (body.get("firstName"), body.get("lastName")) if p)
        return Customer(_integer(body.get("id"), "a customer id"), name, str(body.get("organization") or ""),
                        _integer(body.get("conversationCount", 0), "conversationCount"))

    async def tags(self) -> list[str]:
        names: list[str] = []
        page = 1
        while True:
            body = self._object(await self._request("GET", self._base + "/v2/tags", params={"page": str(page)}))
            names.extend(str(row.get("name")) for row in self._embedded(body, "tags"))
            total = _integer((body.get("page") or {}).get("totalPages"), "page.totalPages")
            if page >= min(total, MAX_PAGES):
                return names
            page += 1

    # ------------------------------------------------------------------ writes

    async def add_tags(self, conversation: Conversation, *names: str) -> tuple[str, ...]:
        """Add tags and keep the ones already there. `conversation` should be freshly read: tags added since are removed by the PUT."""
        merged = list(conversation.tags)
        have = {t.casefold() for t in merged}
        for name in names:
            if name.casefold() not in have:
                merged.append(name)
                have.add(name.casefold())
        if len(merged) != len(conversation.tags):
            await self._request("PUT", "%s/v2/conversations/%d/tags" % (self._base, conversation.id), json={"tags": merged})
        return tuple(merged)
