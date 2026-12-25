"""HaloPSA API client: list open tickets, read a ticket and its user, update a ticket.

Written from Halo's API documentation (https://haloacademy.halopsa.com/apidoc, pages Authentication, Client Credentials and Tickets) and the Swagger
file the same site serves at /api/swagger/v2/swagger.json (the field names), and tested against the stand-in server in `fakes.py`. It has not called a
HaloPSA account.

WHAT IT CALLS
    POST /auth/token           client credentials; a hosted instance also takes `tenant` in the query string. A token lasts an hour, a 401 asks for a new one
    GET  /api/Tickets          `pageinate` (Halo's spelling), `page_size` (at most 100), `page_no`, `open_only`; answers `record_count` and `tickets`
    GET  /api/Tickets/{id}
    GET  /api/Users/{id}
    POST /api/Tickets          a list of tickets; one WITH an id is updated, one without is CREATED, so an update here always carries the id
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import httpx

from app.connectors.base import AuthExpired, UpstreamBroken
from app.connectors.common import Retrier
from app.crypto import Secret
from app.msp.transport import MAX_PAGES, classifier, json_object, rows_of, text, whole

VENDOR = "HaloPSA"
MAX_PAGE_SIZE = 100
_classify = classifier(VENDOR)


@dataclass(frozen=True)
class Ticket:
    id: int
    summary: str
    status_id: int | None
    priority_id: int | None
    client_id: int | None
    client_name: str
    user_id: int | None


@dataclass(frozen=True)
class User:
    id: int
    name: str
    email: str
    phone: str


def _optional(value: Any, what: str) -> int | None:
    return None if value is None else whole(value, what)


def parse_ticket(row: dict) -> Ticket:
    ident = whole(row.get("id"), "a ticket id")
    return Ticket(
        id=ident,
        summary=text(row.get("summary")),
        status_id=_optional(row.get("status_id"), "status_id of ticket %d" % ident),
        priority_id=_optional(row.get("priority_id"), "priority_id of ticket %d" % ident),
        client_id=_optional(row.get("client_id"), "client_id of ticket %d" % ident),
        client_name=text(row.get("client_name")),
        user_id=_optional(row.get("user_id"), "user_id of ticket %d" % ident),
    )


def _positive(value: Any, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError("%s must be a positive whole number" % what)
    return value


class HaloPSAClient:
    def __init__(self, *, base_url: str, client_id: str, client_secret: str, tenant: str | None = None, scope: str = "all",
                 page_size: int = 50, client: httpx.AsyncClient | None = None, retrier: Retrier | None = None):
        if not base_url or not client_id or not client_secret:
            raise ValueError("give the HaloPSA address, client id and client secret")
        if not 1 <= page_size <= MAX_PAGE_SIZE:
            raise ValueError("page_size must be between 1 and %d" % MAX_PAGE_SIZE)
        self.client_id, self.tenant, self.scope, self.page_size = client_id, tenant, scope, page_size
        self._secret = Secret(client_secret)
        self._base = base_url.rstrip("/")
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(timeout=30.0)
        self._retrier = retrier or Retrier()
        self._token: Secret | None = None

    def __repr__(self) -> str:
        return "HaloPSAClient(client_id=%r, base_url=%r)" % (self.client_id, self._base)

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    # ------------------------------------------------------------------ transport

    async def _sign_in(self) -> None:
        form = {"grant_type": "client_credentials", "client_id": self.client_id, "client_secret": self._secret.reveal(), "scope": self.scope}
        params = {"tenant": self.tenant} if self.tenant else None

        def classify(response: httpx.Response):
            # An OAuth token endpoint answers 400 or 401 for credentials it will not accept.
            return None if response.status_code in (400, 401) else _classify(response)

        response, _, _ = await self._retrier.run(
            lambda: self._client.post(self._base + "/auth/token", params=params, data=form), classify)
        if response.status_code != 200:
            raise AuthExpired("HaloPSA rejected the client id and secret (HTTP %d)" % response.status_code)
        token = json_object(response, VENDOR).get("access_token")
        if not isinstance(token, str) or not token:
            raise UpstreamBroken("HaloPSA issued no access token")
        self._token = Secret(token)

    async def _request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        if self._token is None:
            await self._sign_in()
        for fresh in (False, True):
            def send():
                return self._client.request(method, self._base + "/api" + path,
                                            headers={"Authorization": "Bearer " + self._token.reveal()}, **kwargs)

            response, _, _ = await self._retrier.run(send, _classify)
            if response.status_code != 401:
                return response
            if not fresh:
                await self._sign_in()
        raise AuthExpired("HaloPSA rejected a newly issued token (HTTP 401)")

    # ------------------------------------------------------------------ reads

    async def open_tickets(self, *, client_id: int | None = None) -> list[Ticket]:
        params: dict[str, Any] = {"pageinate": "true", "page_size": self.page_size, "open_only": "true"}
        if client_id is not None:
            params["client_id"] = _positive(client_id, "client_id")
        found: dict[int, Ticket] = {}
        for page in range(1, MAX_PAGES + 1):
            body = json_object(await self._request("GET", "/Tickets", params=dict(params, page_no=page)), VENDOR)
            total = whole(body.get("record_count"), "record_count")
            rows = rows_of(body, "tickets", VENDOR)
            before = len(found)
            for row in rows:
                ticket = parse_ticket(row)
                found[ticket.id] = ticket
            if not rows or len(found) >= total:
                return list(found.values())
            if len(found) == before:
                raise UpstreamBroken("HaloPSA ticket pages do not advance")
        raise UpstreamBroken("HaloPSA ticket pages do not end")

    async def ticket(self, ticket_id: int) -> Ticket:
        body = json_object(await self._request("GET", "/Tickets/%d" % _positive(ticket_id, "ticket_id")), VENDOR)
        return parse_ticket(body)

    async def user(self, user_id: int) -> User:
        body = json_object(await self._request("GET", "/Users/%d" % _positive(user_id, "user_id")), VENDOR)
        return User(whole(body.get("id"), "a user id"), text(body.get("name")), text(body.get("emailaddress")), text(body.get("phonenumber")))

    # ------------------------------------------------------------------ writes

    async def update_ticket(self, ticket_id: int, *, priority_id: int | None = None, status_id: int | None = None) -> Ticket:
        change: dict[str, int] = {"id": _positive(ticket_id, "ticket_id")}
        if priority_id is not None:
            change["priority_id"] = _positive(priority_id, "priority_id")
        if status_id is not None:
            change["status_id"] = _positive(status_id, "status_id")
        if len(change) == 1:
            raise ValueError("give a priority_id or a status_id to change")
        body = json_object(await self._request("POST", "/Tickets", json=[change]), VENDOR)
        ticket = parse_ticket(body)
        if ticket.id != ticket_id:
            raise UpstreamBroken("HaloPSA answered an update of ticket %d with ticket %d" % (ticket_id, ticket.id))
        return ticket
