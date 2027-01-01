"""The write side of the Meta Marketing API: create a campaign paused and capped, pause or resume an object, set or lift a spend cap, and scale an ad set's daily budget by a bounded step.

`app/connectors/meta.py` reads insights and `app/connectors/meta_creatives.py` reads every ad's copy and links; neither writes. The listing this was built for names "live/auto ad launching, winner
scaling, dead-ad management", so this client does the writes, with the guards a $600k a month account needs. Written from the pages saved in docs/vendor-contract/meta-marketing (read 2026-12-10).

What the saved pages say, and what this does about it:
  * `POST /act_<AD_ACCOUNT_ID>/campaigns` takes `name`, `objective`, `status`, `special_ad_categories` (marked required: send `[]` for none) and `spend_cap`, "an integer value of subunit in your
    currency with a minimum value of $100 USD". "Only ACTIVE and PAUSED are valid during creation." This client creates PAUSED unless `activate=True`, and refuses a create with no `spend_cap`.
  * An update is `POST /{id}` with the field; the answer is `{"success": true}`, which is checked ("If the call does not pass, an error will be returned"). `922337203685478` removes a spend cap.
  * A campaign set to PAUSED "will be paused and have an effective status CAMPAIGN_PAUSED" for its ad sets and ads, so pausing a campaign stops everything under it.
  * Errors: `{"error": {"message", "type", "code", "error_subcode"}}`. Throttle codes are 4, 17, 32 and 613 ("Calls to this api have exceeded the rate limit"); the wait comes from
    `estimated_time_to_regain_access` (minutes) in the `X-Business-Use-Case-Usage` header, "When the limit has been reached, stop making API calls". 190 is an invalid token and 200 a permissions
    error (both need a person); 100 is an invalid parameter (the caller's own request).
  * The pages name NO idempotency key for a create, so a create is never resent after a 5xx or a lost answer (OutcomeUnknown); `ensure_campaign` looks for the name first.
  * UNSTATED by the pages: the version to call (the examples show v25.0 and v27.0; the read connectors here use v26.0, so that is the default), the largest safe budget step (`max_step` is this
    client's own guard, 20 percent), and the paging cursor name (`after`, as `meta_creatives.py` uses).
"""
from __future__ import annotations

import json
import time
from fractions import Fraction
from typing import Any, Callable, Iterator

import httpx

from app.connectors.meta_creatives import read_usage_any

from . import http
from .errors import ApiError, AuthError, OrchestrationError, RateLimitedError, UnreadableAnswer

DEFAULT_BASE = "https://graph.facebook.com"
DEFAULT_VERSION = "v26.0"
THROTTLE_CODES = {4, 17, 32, 613}
AUTH_CODES = {190, 102, 200, 10}
#: "Set the value to 922337203685478 to remove the spend cap."
NO_SPEND_CAP = 922337203685478
MAX_PAGES = 100
STATUSES = ("ACTIVE", "PAUSED")


class GuardRefused(OrchestrationError):
    """A write this client refuses before any request: it would spend without a cap, or move a budget further than the guard allows."""


def error_code(response_text: str) -> tuple[int | None, int | None]:
    """(code, error_subcode) of a Graph error body, or (None, None) when it is not one."""
    try:
        err = json.loads(response_text).get("error")
    except (ValueError, AttributeError):
        return None, None
    if not isinstance(err, dict):
        return None, None
    code, sub = err.get("code"), err.get("error_subcode")
    return (code if isinstance(code, int) else None), (sub if isinstance(sub, int) else None)


def scaled_budget(current: int, percent: float, *, ceiling: int, max_step: float = 0.20) -> int:
    """The next daily budget (minor units) for a winner: `current` raised by `percent`, rounded DOWN, never above `ceiling`, and never by more than `max_step` in one move.

    A bigger move is refused rather than clipped, because a caller who asked for 50 percent and silently got 20 would think the ad was scaled as planned.
    """
    if current <= 0:
        raise GuardRefused("the current budget must be above zero")
    # Exact arithmetic: 100 raised by 15 percent in floats is 114.99999999999999, which rounds DOWN to 114, a unit short of the 115 the step asks for.
    step, limit = Fraction(str(percent)), Fraction(str(max_step))
    if step < 0 or limit < 0 or step > limit:
        raise GuardRefused("a step of %.1f percent is more than the %.1f percent allowed in one move" % (percent * 100, max_step * 100))
    if ceiling < current:
        raise GuardRefused("the ceiling %d is below the current budget %d" % (ceiling, current))
    return min(int(current * (1 + step)), ceiling)


class MetaAdsWriter:
    def __init__(self, access_token: str, base_url: str = DEFAULT_BASE, *, version: str = DEFAULT_VERSION, transport: httpx.BaseTransport | None = None,
                 sleep: Callable[[float], None] = time.sleep, max_retries: int = 4, max_wait: float = 60.0, timeout: float = 30.0):
        if not access_token:
            raise ValueError("a Meta access token is required")
        self._token = access_token
        self._client = httpx.Client(base_url="%s/%s" % (base_url.rstrip("/"), version), transport=transport, timeout=timeout)
        self._sleep, self._max_retries, self._max_wait = sleep, max_retries, max_wait

    def __repr__(self) -> str:  # never shows the token
        return "MetaAdsWriter(base=%s)" % self._client.base_url

    def close(self) -> None:
        self._client.close()

    # -- plumbing
    @staticmethod
    def _is_throttled(response: httpx.Response) -> bool:
        if response.status_code < 400:
            return False
        code, _ = error_code(response.text)
        return code in THROTTLE_CODES

    @staticmethod
    def _wait_for(response: httpx.Response) -> float | None:
        _, minutes = read_usage_any(response)
        return minutes * 60.0 if minutes else None

    def _call(self, method: str, path: str, *, form: dict[str, Any] | None = None, params: dict[str, Any] | None = None) -> dict[str, Any]:
        kwargs: dict[str, Any] = {}
        if method == "GET":
            kwargs["params"] = {**(params or {}), "access_token": self._token}
        else:
            kwargs["data"] = {**(form or {}), "access_token": self._token}
        try:
            response = http.send(self._client, method, path, sleep=self._sleep, max_retries=self._max_retries, max_wait=self._max_wait, rate_limited=self._is_throttled,
                                 wait_from=self._wait_for, **kwargs)
        except RateLimitedError:
            raise
        except ApiError as err:
            code, sub = error_code(err.body)
            if code in AUTH_CODES:
                raise AuthError(err.status, err.messages) from err
            err.code, err.subcode = code, sub  # type: ignore[attr-defined]
            raise
        try:
            body = response.json()
        except ValueError as exc:
            raise UnreadableAnswer(response.status_code, ["the answer is not JSON"]) from exc
        if not isinstance(body, dict):
            raise UnreadableAnswer(response.status_code, ["the answer is not an object"])
        return body

    def _update(self, object_id: str, **fields: Any) -> None:
        body = self._call("POST", "/%s" % object_id, form={k: str(v) for k, v in fields.items()})
        if body.get("success") is not True:
            raise ApiError(200, ["the update of %s was not confirmed (no success: true)" % object_id])

    # -- reads
    def _paged_get(self, path: str, params: dict[str, Any]) -> Iterator[dict[str, Any]]:
        seen: set[str] = set()
        for _ in range(MAX_PAGES):
            body = self._call("GET", path, params=params)
            yield from body.get("data") or []
            paging = body.get("paging") if isinstance(body.get("paging"), dict) else {}
            after = (paging.get("cursors") or {}).get("after") if paging.get("next") else None
            if not after or after in seen:
                return
            seen.add(after)
            params = {**params, "after": after}
        raise ApiError(200, ["%s never ended after %d pages" % (path, MAX_PAGES)])

    def iter_campaigns(self, account_id: str) -> Iterator[dict[str, Any]]:
        yield from self._paged_get("/act_%s/campaigns" % account_id, {"fields": "id,name,status,effective_status,spend_cap", "limit": 100})

    def iter_ad_insights(self, account_id: str, since: str, until: str) -> Iterator[dict[str, Any]]:
        """One row per ad per day (`level=ad`, `time_increment=1`) for the window `since` to `until` (YYYY-MM-DD), purchases in the one attribution window the read connector uses."""
        yield from self._paged_get("/act_%s/insights" % account_id, {
            "level": "ad", "time_increment": 1, "time_range": json.dumps({"since": since, "until": until}), "limit": 500,
            "fields": "ad_id,ad_name,adset_id,adset_name,campaign_id,account_currency,spend,impressions,actions,action_values", "action_attribution_windows": json.dumps(["7d_click"])})

    def read_object(self, object_id: str, fields: str) -> dict[str, Any]:
        """GET /{id}?fields=: the current value of an ad, ad set or campaign (a budget or an effective status), read just before a write acts on it."""
        return self._call("GET", "/%s" % object_id, params={"fields": fields})

    def find_campaign(self, account_id: str, name: str) -> dict[str, Any] | None:
        for campaign in self.iter_campaigns(account_id):
            if campaign.get("name") == name:
                return campaign
        return None

    # -- writes
    def create_campaign(self, account_id: str, name: str, objective: str, *, spend_cap: int, activate: bool = False, special_ad_categories: list[str] | None = None) -> str:
        """POST /act_{id}/campaigns. Returns the new campaign id. PAUSED unless `activate=True`; a missing or non-positive `spend_cap` is refused before any request."""
        if not name or not objective:
            raise ValueError("a campaign needs a name and an objective")
        if not isinstance(spend_cap, int) or isinstance(spend_cap, bool) or spend_cap <= 0 or spend_cap == NO_SPEND_CAP:
            raise GuardRefused("a campaign is created with a real spend cap (a positive whole number of minor units)")
        body = self._call("POST", "/act_%s/campaigns" % account_id, form={
            "name": name, "objective": objective, "status": "ACTIVE" if activate else "PAUSED", "spend_cap": spend_cap,
            "special_ad_categories": json.dumps(special_ad_categories or [])})
        if not body.get("id"):
            raise ApiError(200, ["the answer holds no campaign id"])
        return str(body["id"])

    def ensure_campaign(self, account_id: str, name: str, objective: str, *, spend_cap: int, **kw: Any) -> tuple[str, bool]:
        """One campaign per name: the existing one, else a new one. Returns (id, created)."""
        found = self.find_campaign(account_id, name)
        if found is not None:
            return str(found["id"]), False
        return self.create_campaign(account_id, name, objective, spend_cap=spend_cap, **kw), True

    def set_status(self, object_id: str, status: str) -> None:
        """Pause or resume a campaign, ad set or ad: POST /{id} status=. Pausing a campaign pauses what is under it."""
        if status not in STATUSES:
            raise ValueError("status must be one of %s" % ", ".join(STATUSES))
        self._update(object_id, status=status)

    def pause(self, object_id: str) -> None:
        self.set_status(object_id, "PAUSED")

    def set_spend_cap(self, campaign_id: str, amount: int) -> None:
        if not isinstance(amount, int) or isinstance(amount, bool) or amount <= 0 or amount == NO_SPEND_CAP:
            raise GuardRefused("a spend cap is a positive whole number of minor units; use remove_spend_cap to lift it")
        self._update(campaign_id, spend_cap=amount)

    def remove_spend_cap(self, campaign_id: str) -> None:
        self._update(campaign_id, spend_cap=NO_SPEND_CAP)

    def scale_adset_budget(self, adset_id: str, current: int, percent: float, *, ceiling: int, max_step: float = 0.20) -> int:
        """Raise an ad set's daily budget by `percent` within the guard and return the new amount. The caller passes the budget it read."""
        new = scaled_budget(current, percent, ceiling=ceiling, max_step=max_step)
        if new != current:
            self._update(adset_id, daily_budget=new)
        return new
