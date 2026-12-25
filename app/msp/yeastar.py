"""Yeastar P-Series PBX API client: extensions and call records.

Written from the P-Series Developer Guide (https://help.yeastar.com/en/p-series-appliance-edition/developer-guide/: Authorization Rule, Get Access
Token, Query Extension List, Query CDR List v1.0, Error Code and Error Message) and tested against the stand-in server in `fakes.py`. It has not
called a PBX.

WHAT IT CALLS
    POST /openapi/v1.0/get_token        `username` is the client id, `password` the client secret; the token lasts 30 minutes
    GET  /openapi/v1.0/extension/list   `access_token` in the query, `page`, `page_size`; answers `total_number` and `data`
    GET  /openapi/v1.0/cdr/list         the same, newest first with `sort_by=time&order_by=desc`

Every request carries a User-Agent, which the guide requires. A failure arrives as HTTP 200 with a non-zero `errcode`: 10004 (token expired) asks for
a new token once. A PBX allows 8 live tokens per application, so one client keeps its token and asks again only when told to.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

import httpx

from app.connectors.base import AuthExpired, AuthRevoked, UpstreamBroken
from app.connectors.common import Retrier
from app.crypto import Secret
from app.msp.transport import MAX_PAGES, classifier, json_object, rows_of, text, whole

VENDOR = "Yeastar"
USER_AGENT = "OpenAPI"
TOKEN_EXPIRED = 10004
_REFUSED = {10005: "access denied", 70004: "the IP address is blocked", 70087: "the request IP is forbidden", 70123: "the API feature is off"}
_classify = classifier(VENDOR)


@dataclass(frozen=True)
class Extension:
    id: int
    number: str
    name: str
    email: str
    mobile: str


@dataclass(frozen=True)
class Call:
    #: `new_id` on current firmware, `id` on older records. `uid` is not unique: the legs of one ring group call share it.
    key: str
    at: datetime
    from_number: str
    to_number: str
    disposition: str
    call_type: str
    talk_seconds: int


def parse_call(row: dict) -> Call:
    key = row.get("new_id") or row.get("id")
    if key is None or isinstance(key, bool) or not isinstance(key, (str, int)):
        raise UpstreamBroken("a Yeastar call record has no id")
    # The `time` text follows the date format set on the PBX, so the Unix `timestamp` is what is read.
    stamp = whole(row.get("timestamp"), "the timestamp of call %s" % key)
    return Call(str(key), datetime.fromtimestamp(stamp, timezone.utc), text(row.get("call_from_number")), text(row.get("call_to_number")),
                text(row.get("disposition")), text(row.get("call_type")), whole(row.get("talk_duration", 0), "talk_duration"))


class YeastarClient:
    def __init__(self, *, base_url: str, client_id: str, client_secret: str, page_size: int = 100,
                 client: httpx.AsyncClient | None = None, retrier: Retrier | None = None):
        if not base_url or not client_id or not client_secret:
            raise ValueError("give the PBX address, client id and client secret")
        if not 1 <= page_size <= 10_000:
            raise ValueError("page_size must be between 1 and 10000")
        self.client_id, self.page_size = client_id, page_size
        self._secret = Secret(client_secret)
        self._base = base_url.rstrip("/") + "/openapi/v1.0"
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(timeout=30.0)
        self._retrier = retrier or Retrier()
        self._token: Secret | None = None

    def __repr__(self) -> str:
        return "YeastarClient(client_id=%r, base_url=%r)" % (self.client_id, self._base)

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    # ------------------------------------------------------------------ transport

    async def _send(self, method: str, path: str, **kwargs: Any) -> dict:
        response, _, _ = await self._retrier.run(
            lambda: self._client.request(method, self._base + path, headers={"User-Agent": USER_AGENT}, **kwargs), _classify)
        if response.status_code == 401:
            raise AuthExpired("Yeastar rejected the request (HTTP 401)")
        body = json_object(response, VENDOR)
        whole(body.get("errcode"), "errcode")
        return body

    async def _sign_in(self) -> None:
        body = await self._send("POST", "/get_token", json={"username": self.client_id, "password": self._secret.reveal()})
        if body["errcode"] != 0:
            raise AuthExpired("Yeastar rejected the client id and secret (errcode %d)" % body["errcode"])
        token = body.get("access_token")
        if not isinstance(token, str) or not token:
            raise UpstreamBroken("Yeastar issued no access token")
        self._token = Secret(token)

    async def _get(self, path: str, params: dict[str, Any]) -> dict:
        if self._token is None:
            await self._sign_in()
        for fresh in (False, True):
            body = await self._send("GET", path, params=dict(params, access_token=self._token.reveal()))
            code = body["errcode"]
            if code == 0:
                return body
            if code in _REFUSED:
                raise AuthRevoked("Yeastar refused the request: %s (errcode %d)" % (_REFUSED[code], code))
            if code != TOKEN_EXPIRED:
                raise UpstreamBroken("Yeastar answered errcode %d" % code)
            if not fresh:
                await self._sign_in()
        raise AuthExpired("Yeastar reported a newly issued token as expired (errcode %d)" % TOKEN_EXPIRED)

    async def _pages(self, path: str, params: dict[str, Any]):
        """One page of rows at a time, until `total_number` records have been seen."""
        seen = 0
        for page in range(1, MAX_PAGES + 1):
            body = await self._get(path, dict(params, page=page, page_size=self.page_size))
            total = whole(body.get("total_number"), "total_number")
            # An empty result may carry no data list at all.
            rows = rows_of(body, "data", VENDOR) if total else []
            yield rows
            seen += len(rows)
            if not rows or seen >= total:
                return
        raise UpstreamBroken("Yeastar pages do not end")

    # ------------------------------------------------------------------ reads

    async def extensions(self) -> list[Extension]:
        found: dict[int, Extension] = {}
        async for rows in self._pages("/extension/list", {"sort_by": "number", "order_by": "asc"}):
            before = len(found)
            for row in rows:
                ident = whole(row.get("id"), "an extension id")
                found[ident] = Extension(ident, text(row.get("number")), text(row.get("caller_id_name")), text(row.get("email_addr")),
                                         text(row.get("mobile_number")))
            if rows and len(found) == before:
                raise UpstreamBroken("Yeastar extension pages do not advance")
        return list(found.values())

    async def calls(self, *, since: datetime | None = None) -> list[Call]:
        """Call records, newest first. With `since`, paging stops at the first older record."""
        if since is not None and since.tzinfo is None:
            raise ValueError("since needs a time zone")
        found: dict[str, Call] = {}
        async for rows in self._pages("/cdr/list", {"sort_by": "time", "order_by": "desc"}):
            before = len(found)
            for row in rows:
                call = parse_call(row)
                if since is not None and call.at < since:
                    return list(found.values())
                found[call.key] = call
            if rows and len(found) == before:
                raise UpstreamBroken("Yeastar call record pages do not advance")
        return list(found.values())
