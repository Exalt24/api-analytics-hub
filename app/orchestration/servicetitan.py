"""A client for the parts of ServiceTitan's API a field service integration starts with: the client credentials token, and tenant scoped, paged lists.

Written from help.servicetitan.com (the API dev portal v2 getting started page) and the integration references found alongside it (read 2026-12-19). What they say:
  * The token comes from `POST {auth_root}/connect/token`, a form with `grant_type=client_credentials`, `client_id` and `client_secret`; the production root is https://auth.servicetitan.io and the
    integration (test) root is https://auth-integration.servicetitan.io. A client id and secret work only for the tenant and environment they were made in.
  * Every call carries the token as `Authorization: Bearer` and the app's key as `ST-App-Key`. The App Key belongs to the app; the id and secret belong to the tenant.
  * Data lives under `https://api.servicetitan.io/<module>/v2/tenant/<tenant id>/<resource>`.
UNVERIFIED (not on the pages read): the paging envelope. This client reads `{"page", "pageSize", "hasMore", "data"}` with `page` and `pageSize` query parameters, the shape the public integration
write ups show; the token lifetime (the Leads page names one hour, a different product); the 429 body. servicetitan_fake.py makes the same choices and says so.
"""
from __future__ import annotations

import time
from typing import Any, Callable, Iterator

import httpx

from . import http
from .errors import ApiError, AuthError, UnreadableAnswer

PRODUCTION_AUTH = "https://auth.servicetitan.io"
INTEGRATION_AUTH = "https://auth-integration.servicetitan.io"
PRODUCTION_API = "https://api.servicetitan.io"
MAX_PAGES = 10_000


class ServiceTitanClient:
    def __init__(self, *, tenant_id: str, client_id: str, client_secret: str, app_key: str, api_base: str = PRODUCTION_API, auth_base: str = PRODUCTION_AUTH,
                 transport: httpx.BaseTransport | None = None, sleep: Callable[[float], None] = time.sleep, max_retries: int = 4, max_wait: float = 60.0, timeout: float = 20.0):
        if not (tenant_id and client_id and client_secret and app_key):
            raise ValueError("tenant_id, client_id, client_secret and app_key are all required")
        self.tenant_id, self._cid, self._secret, self._app_key = str(tenant_id), client_id, client_secret, app_key
        self._auth_base = auth_base.rstrip("/")
        self._client = httpx.Client(base_url=api_base.rstrip("/"), transport=transport, timeout=timeout)
        self._sleep, self._max_retries, self._max_wait = sleep, max_retries, max_wait
        self._token: str | None = None
        self.token_requests = 0

    def close(self) -> None:
        self._client.close()

    def _fetch_token(self) -> None:
        response = self._client.post(self._auth_base + "/connect/token", data={"grant_type": "client_credentials", "client_id": self._cid, "client_secret": self._secret})
        if response.status_code in (400, 401):
            raise AuthError(response.status_code, ["the client id and secret were refused for this environment"])
        if response.status_code != 200:
            raise ApiError(response.status_code, ["the token endpoint answered %d" % response.status_code])
        token = http.parsed(response).get("access_token")
        if not isinstance(token, str) or not token:
            raise UnreadableAnswer(200, ["the token answer holds no access_token"])
        self._token = token
        self.token_requests += 1

    def _send(self, path: str, params: dict[str, str]) -> httpx.Response:
        for attempt in (1, 2):
            if self._token is None:
                self._fetch_token()
            try:
                return http.send(self._client, "GET", path, sleep=self._sleep, max_retries=self._max_retries, max_wait=self._max_wait, params=params,
                                 headers={"Authorization": "Bearer " + str(self._token), "ST-App-Key": self._app_key})
            except AuthError:
                # A token that has gone stale is fetched again once; a refusal after a fresh token is real (a wrong app key, a missing scope).
                if attempt == 2:
                    raise
                self._token = None
        raise AssertionError("unreachable")

    def list_all(self, module: str, resource: str, *, page_size: int = 200, **filters: str) -> Iterator[dict[str, Any]]:
        """Every row of `<module>/v2/tenant/<id>/<resource>`, page by page, until `hasMore` is false."""
        if page_size < 1:
            raise ValueError("page_size must be at least 1")
        path = "/%s/v2/tenant/%s/%s" % (module, self.tenant_id, resource)
        for page in range(1, MAX_PAGES + 1):
            response = self._send(path, {"page": str(page), "pageSize": str(page_size), **filters})
            body = http.parsed(response)
            if not isinstance(body.get("data"), list) or not isinstance(body.get("hasMore"), bool):
                raise ApiError(response.status_code, ["the list answer has no data list and hasMore flag"])
            yield from body["data"]
            if not body["hasMore"]:
                return
            if not body["data"]:
                raise ApiError(response.status_code, ["paging does not advance: an empty page says there is more"])
        raise ApiError(0, ["more than %d pages: the scan is bounded" % MAX_PAGES])
