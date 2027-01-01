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

from .errors import ApiError, AuthError, OutcomeUnknown, RateLimitedError, UnreadableAnswer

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


def parsed(response: httpx.Response, kind: type = dict) -> Any:
    """The JSON of an answer, as the shape that was asked for."""
    try:
        body = response.json()
    except ValueError as exc:
        raise UnreadableAnswer(response.status_code, ["the answer is not JSON"]) from exc
    if not isinstance(body, kind):
        raise UnreadableAnswer(response.status_code, ["the answer is not a %s" % ("list" if kind is list else "record")])
    return body


def error_messages(response: httpx.Response) -> list[str]:
    """The `errors[].message` list both vendors use, or the plain text when the body is not that."""
    try:
        body = response.json()
    except ValueError:
        return [response.text[:200]] if response.text else []
    if isinstance(body, dict):
        errors = body.get("errors")
        if isinstance(body.get("errorMessages"), list):  # Jira: {"errorMessages": [...], "errors": {"field": "why"}}
            named = ["%s: %s" % (k, v) for k, v in errors.items()] if isinstance(errors, dict) else []
            return [str(m) for m in body["errorMessages"]] + named
        if isinstance(errors, list):
            out = [_one_error(e) for e in errors]
            if out:
                return out
        if isinstance(body.get("message"), str):
            return [body["message"]]
        if isinstance(body.get("err"), str):  # ClickUp: {"err": "...", "ECODE": "..."}
            return [body["err"]]
        if isinstance(body.get("error_summary"), str):  # Dropbox: {"error_summary": "path/not_found/..", "error": {".tag": ...}}
            return [body["error_summary"]]
        graph = body.get("error")  # Meta Graph API: {"error": {"message": ..., "code": ...}}
        if isinstance(graph, dict) and isinstance(graph.get("message"), str):
            return [graph["message"]]
    return []


def _one_error(entry: Any) -> str:
    """One entry of an `errors` list: Asana and Azure DevOps write `message`, Klaviyo's JSON:API errors write `detail` and `title`."""
    if not isinstance(entry, dict):
        return str(entry)
    for key in ("message", "detail", "title"):
        if isinstance(entry.get(key), str) and entry[key]:
            return entry[key]
    return str(entry)


def send(client: httpx.Client, method: str, url: str, *, sleep: Callable[[float], None] = time.sleep, max_retries: int = 4, max_wait: float = 60.0,
         default_wait: float = 1.0, backoff: float = 0.5, idempotent: bool = False, rate_limited: Callable[[httpx.Response], bool] | None = None,
         wait_from: Callable[[httpx.Response], float | None] | None = None, **kwargs: Any) -> httpx.Response:
    """The first answer worth keeping (any 2xx, or a 3xx the caller handles). Raises a typed error for anything else.

    `idempotent=True` says this POST is safe to send twice (a GraphQL query, which Linear sends over POST): it is then retried like a GET. `rate_limited` lets a vendor that signals its limit in
    the body (Linear's RATELIMITED error code) be treated like a 429, whatever the status. `wait_from` lets a vendor that names its wait somewhere other than `Retry-After` (ClickUp's
    `X-RateLimit-Reset`, Meta's `estimated_time_to_regain_access`) say how long; it answers None to fall back to the header and then to `default_wait`.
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
            named = wait_from(response) if wait_from is not None and "Retry-After" not in response.headers else None
            if named is not None:
                wait = named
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
