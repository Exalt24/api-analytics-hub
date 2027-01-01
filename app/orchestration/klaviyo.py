"""A client for the parts of Klaviyo's REST API an order flow needs: profiles, events, and list membership.

Written from the pages saved in docs/vendor-contract/klaviyo (read 2026-12-10). Authentication is a private API key as `Authorization: Klaviyo-API-Key <key>`; every request carries the
`revision` header ("API endpoint revision (format: YYYY-MM-DD[.suffix])", required) and the JSON:API media type. Errors are `{"errors": [{"id", "code", "title", "detail", "source"}]}`.

Retry rules, each from a saved page:
  * 429: wait the `Retry-After` the vendor sent ("A retry should only be attempted after the current rate limit is lifted ... Immediate retries will always receive a 429 error").
  * An event is retried after a 5xx or a dropped answer ONLY when it carries a `unique_id`: "If the unique_id is repeated for the same profile and metric, only the first processed event will be
    recorded". Without one, a resend could record the event twice, so the client raises OutcomeUnknown instead.
  * A profile import is an upsert ("create or update a profile": 201 when created, 200 when updated) and adding a profile to a list ends in the same membership however often it is sent; both are
    sent as retry safe. The pages do not say so in words, which docs/COMMERCE_TOOLS_SOURCES.md lists as UNSTATED.
"""
from __future__ import annotations

import time
from typing import Any, Callable, Iterable

import httpx

from . import http
from .errors import ApiError, AuthError

DEFAULT_BASE = "https://a.klaviyo.com"
#: The revision the saved pages are written for (the version picker read "v2026-10-15"). A caller may pass another.
REVISION = "2026-10-15"
JSON_API = "application/vnd.api+json"
#: "This endpoint accepts a maximum of 1000 profiles per call."
MAX_LIST_ADD = 1000
#: "Max number of event properties per data packet 400", "The size of the event payload must not exceed 5 MB".
MAX_EVENT_PROPERTIES = 400


class KlaviyoClient:
    def __init__(self, api_key: str, base_url: str = DEFAULT_BASE, *, revision: str = REVISION, transport: httpx.BaseTransport | None = None,
                 sleep: Callable[[float], None] = time.sleep, max_retries: int = 4, max_wait: float = 60.0, timeout: float = 20.0):
        if not api_key:
            raise ValueError("a Klaviyo private API key is required")
        self.revision = revision
        self._client = httpx.Client(base_url=base_url.rstrip("/"), transport=transport, timeout=timeout,
                                    headers={"Authorization": "Klaviyo-API-Key " + api_key, "revision": revision, "accept": JSON_API, "content-type": JSON_API})
        self._sleep, self._max_retries, self._max_wait = sleep, max_retries, max_wait

    def close(self) -> None:
        self._client.close()

    def _send(self, method: str, path: str, *, body: dict[str, Any] | None = None, idempotent: bool = False) -> httpx.Response:
        kwargs: dict[str, Any] = {}
        if body is not None:
            kwargs["json"] = body
        return http.send(self._client, method, path, sleep=self._sleep, max_retries=self._max_retries, max_wait=self._max_wait, idempotent=idempotent, **kwargs)

    def check_key(self) -> None:
        """GET /api/accounts. A key Klaviyo does not know answers 401; one without `accounts:read` answers 403, which still shows it is a key."""
        try:
            # a maintenance page is a 200 as well, and passed for a working key
            http.parsed(self._send("GET", "/api/accounts", idempotent=True))
        except AuthError as exc:
            if exc.status != 403:
                raise

    # -- events
    def track_event(self, metric: str, profile: dict[str, Any], *, properties: dict[str, Any] | None = None, value: float | None = None, value_currency: str | None = None,
                    time_iso: str | None = None, unique_id: str | None = None, backfill: bool = False) -> None:
        """POST /api/events. The answer is 202: "validated and submitted for processing, but does not guarantee that processing is complete".

        `profile` holds at least one identifier: `email`, `phone_number` or an `id`. `backfill=True` records the event WITHOUT triggering flows (the page: use it for history).
        """
        if not metric:
            raise ValueError("an event needs a metric name")
        if not any(profile.get(k) for k in ("id", "email", "phone_number", "external_id")):
            raise ValueError("a profile needs an id, an email or a phone number")
        props = dict(properties or {})
        if len(props) > MAX_EVENT_PROPERTIES:
            raise ValueError("an event takes at most %d properties" % MAX_EVENT_PROPERTIES)
        attributes: dict[str, Any] = {
            "properties": props,
            "metric": {"data": {"type": "metric", "attributes": {"name": metric}}},
            "profile": {"data": {"type": "profile", "attributes": self._profile_attributes(profile)}},
        }
        if profile.get("id"):
            attributes["profile"]["data"]["id"] = profile["id"]
        if value is not None:
            attributes["value"] = value
        if value_currency:
            attributes["value_currency"] = value_currency
        if time_iso:
            attributes["time"] = time_iso
        if unique_id:
            attributes["unique_id"] = unique_id
        if backfill:
            attributes["backfill"] = True
        self._send("POST", "/api/events", body={"data": {"type": "event", "attributes": attributes}}, idempotent=bool(unique_id))

    @staticmethod
    def _profile_attributes(profile: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in profile.items() if k != "id"}

    # -- profiles
    def upsert_profile(self, attributes: dict[str, Any]) -> tuple[str, bool]:
        """POST /api/profile-import: returns (profile id, created). "Returns 201 if a new profile was created, 200 if an existing profile was updated."""
        if not any(attributes.get(k) for k in ("email", "phone_number", "external_id")):
            raise ValueError("a profile needs an email, a phone number or an external id")
        response = self._send("POST", "/api/profile-import", body={"data": {"type": "profile", "attributes": attributes}}, idempotent=True)
        try:
            data = response.json()["data"]
            return str(data["id"]), response.status_code == 201
        except (ValueError, KeyError, TypeError) as exc:
            raise ApiError(response.status_code, ["the answer holds no profile id"]) from exc

    # -- lists
    def add_profiles_to_list(self, list_id: str, profile_ids: Iterable[str]) -> int:
        """POST /api/lists/{id}/relationships/profiles in chunks of 1000. Returns how many ids were sent. Does NOT give consent to market (the page points to Subscribe Profiles for that)."""
        ids = list(dict.fromkeys(profile_ids))
        if not list_id:
            raise ValueError("a list id is required")
        for start in range(0, len(ids), MAX_LIST_ADD):
            chunk = ids[start:start + MAX_LIST_ADD]
            self._send("POST", "/api/lists/%s/relationships/profiles" % list_id, body={"data": [{"type": "profile", "id": pid} for pid in chunk]}, idempotent=True)
        return len(ids)
