"""One bounded request loop shared by the Asana and Azure DevOps clients.

429: wait exactly the `Retry-After` the vendor sent (Asana: "Requests rejected by this limiter still count against your quota. Ignoring Retry-After and retrying early results in fewer
and fewer requests being accepted"), never a guessed minute. A wait longer than `max_wait` is NOT slept: it is handed back as RateLimitedError so one caller cannot hold a worker for
minutes. 5xx and dropped connections are retried with a doubling wait only for GET, PUT and DELETE; a POST is never blindly resent, because Asana says "if you retry POST creates yourself,
make them idempotent so a retry can't create a duplicate": it raises OutcomeUnknown and the caller looks before it creates again.
"""
from __future__ import annotations

import time
from typing import Any, Callable

import httpx

from .errors import ApiError, AuthError, OutcomeUnknown, RateLimitedError

IDEMPOTENT = {"GET", "PUT", "DELETE", "HEAD"}


def parse_retry_after(value: str | None, default: float) -> float:
    """Seconds from a Retry-After header: a number, or the default when it is missing or not a non-negative number."""
    if value is None:
        return default
    try:
        seconds = float(value.strip())
    except ValueError:
        return default
    return seconds if seconds >= 0 else default


def error_messages(response: httpx.Response) -> list[str]:
    """The `errors[].message` list both vendors use, or the plain text when the body is not that."""
    try:
        body = response.json()
    except ValueError:
        return [response.text[:200]] if response.text else []
    if isinstance(body, dict):
        errors = body.get("errors")
        if isinstance(errors, list):
            out = [str(e.get("message", e)) if isinstance(e, dict) else str(e) for e in errors]
            if out:
                return out
        if isinstance(body.get("message"), str):
            return [body["message"]]
    return []


def send(client: httpx.Client, method: str, url: str, *, sleep: Callable[[float], None] = time.sleep, max_retries: int = 4, max_wait: float = 60.0,
         default_wait: float = 1.0, backoff: float = 0.5, idempotent: bool = False, rate_limited: Callable[[httpx.Response], bool] | None = None, **kwargs: Any) -> httpx.Response:
    """The first answer worth keeping (any 2xx, or a 3xx the caller handles). Raises a typed error for anything else.

    `idempotent=True` says this POST is safe to send twice (a GraphQL query, which Linear sends over POST): it is then retried like a GET. `rate_limited` lets a vendor that signals its limit in
    the body (Linear's RATELIMITED error code) be treated like a 429, whatever the status.
    """
    method = method.upper()
    allowed = IDEMPOTENT | {method} if idempotent else IDEMPOTENT
    attempt = 0
    while True:
        attempt += 1
        last = attempt > max_retries
        try:
            response = client.request(method, url, **kwargs)
        except httpx.TransportError as exc:
            if method not in allowed:
                raise OutcomeUnknown("%s %s got no answer (%s); it may have been applied" % (method, url, type(exc).__name__)) from exc
            if last:
                raise ApiError(0, ["transport failure: %s" % type(exc).__name__], retryable=True) from exc
            sleep(backoff * 2 ** (attempt - 1))
            continue
        status = response.status_code
        limited = status == 429 or (rate_limited is not None and rate_limited(response))
        if 200 <= status < 300 and not limited:
            return response
        if limited:
            wait = parse_retry_after(response.headers.get("Retry-After"), default_wait)
            if wait > max_wait or last:
                raise RateLimitedError(wait, error_messages(response))
            sleep(wait)
            continue
        if status in (401, 403):
            raise AuthError(status, error_messages(response))
        if status >= 500:
            if method not in allowed:
                raise OutcomeUnknown("%s %s answered %d; it may have been applied" % (method, url, status))
            if last:
                raise ApiError(status, error_messages(response), retryable=True)
            sleep(backoff * 2 ** (attempt - 1))
            continue
        raise ApiError(status, error_messages(response), body=response.text[:2000])
