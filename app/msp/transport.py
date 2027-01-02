"""The answer reading shared by the HaloPSA, Hudu and Yeastar clients, on top of the hub's one retry loop."""
from __future__ import annotations

from typing import Any

import httpx

from app.connectors.base import AuthRevoked, UpstreamBroken
from app.connectors.common import Retry, retry_after

#: A stop for a server that never stops offering another page.
MAX_PAGES = 10_000


def classifier(vendor: str):
    """The verdict on an HTTP answer. 401 is handed back, so each client can decide whether a new token would help."""

    def classify(response: httpx.Response) -> Retry | None:
        http = response.status_code
        if http in (200, 201, 204, 401):
            return None
        if http == 403:
            raise AuthRevoked("%s refused the request (HTTP 403)" % vendor)
        if http == 429:
            return Retry(retry_after(response), "HTTP 429")
        if http >= 500:
            return Retry(None, "HTTP %d" % http)
        # The body is never put in the message: it can carry a token or customer data.
        refused = UpstreamBroken("%s refused the request (HTTP %d)" % (vendor, http))
        refused.status = http
        raise refused

    return classify


def json_object(response: httpx.Response, vendor: str) -> dict:
    try:
        body = response.json()
    except ValueError:
        raise UpstreamBroken("%s answered with a body that is not JSON" % vendor) from None
    if not isinstance(body, dict):
        raise UpstreamBroken("%s answered with something other than an object" % vendor)
    return body


def rows_of(body: dict, key: str, vendor: str) -> list:
    rows = body.get(key)
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise UpstreamBroken("%s answered without a list of %s" % (vendor, key))
    return rows


def whole(value: Any, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise UpstreamBroken("%s is not a whole number" % what)
    return value


def text(value: Any) -> str:
    return value if isinstance(value, str) else ""
