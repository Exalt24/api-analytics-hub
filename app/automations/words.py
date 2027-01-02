"""A vendor's failure as a sentence a person can act on: who failed, and whether to replace a key, wait, or read what the vendor said.

The exception's own text carries class names and status codes, which belong in the log and not on a page.

`why` says only what happened. What happens next belongs to the caller, which alone knows whether anything tries the same thing again: one that does appends
`again(exc)`, and one that does not says what the person can press.
"""
from __future__ import annotations

import re
from typing import Any

import httpx

from app.connectors.base import AuthExpired, AuthRevoked, ConnectorError, RateLimited, UpstreamBroken
from app.orchestration.errors import ApiError, AuthError, NotYet, OutcomeUnknown, RateLimitedError, UnreadableAnswer

#: A refusal over a permission says which one, so the vendor's words are kept; a refusal of the key itself only says to replace it.
_PERMISSION = re.compile(r"permission|scope|_manage|ads_read|access denied", re.I)

#: Which Meta token lasts: the ads tool takes a system user token, the comments tool a Page token.
META_ADS_TOKEN = "A user token ends within hours, or about 60 days once extended: use a system user token, which can be set never to expire."
META_PAGE_TOKEN = "Use a Page access token made from a long-lived user token, which does not expire."
_WHICH_META_TOKEN = " A user token ends within hours, or about 60 days once extended: use a system user token, or for Page comments a Page access token made from a long-lived user token."

#: Said only where something does try again.
AGAIN = " It will be tried again."


def said(exc: BaseException) -> str:
    """The vendor's own words, without the status code this server puts in front of them."""
    return "; ".join(str(m) for m in getattr(exc, "messages", []) or []) or str(exc)


def passing(exc: BaseException) -> bool:
    """Whether waiting can mend it: the vendor was not reached, had a fault of its own, or asked us to slow down."""
    if isinstance(exc, (AuthExpired, AuthError)):
        return False
    if isinstance(exc, (RateLimited, RateLimitedError, OutcomeUnknown, httpx.HTTPError)):
        return True
    return isinstance(exc, ApiError) and (exc.retryable or exc.status >= 500)


def again(exc: BaseException) -> str:
    """The promise a caller that does try again adds, for a failure that waiting can mend."""
    return AGAIN if passing(exc) else ""


def why(vendor: str, exc: BaseException, *, replace: str = "Replace it under Connected tools.") -> str:
    unreachable = "%s could not be reached." % vendor
    slow = "%s asked us to slow down." % vendor
    if isinstance(exc, AuthExpired):
        return "%s refused the store's token. Replace it on the Access page." % vendor
    if isinstance(exc, AuthError):
        words = said(exc)
        if _PERMISSION.search(words):
            return "%s refused: %s" % (vendor, words)
        return "%s refused the key. %s%s" % (vendor, replace, _WHICH_META_TOKEN if vendor == "Meta" else "")
    if isinstance(exc, RateLimited):
        return unreachable if re.search(r"transport|\b5\d\d\b", str(exc)) else slow
    if isinstance(exc, RateLimitedError):
        return slow
    if isinstance(exc, (OutcomeUnknown, httpx.HTTPError)):
        return unreachable
    if isinstance(exc, UnreadableAnswer):
        return "%s gave an answer that could not be read." % vendor
    if isinstance(exc, NotYet):
        return "%s cannot do this yet: %s" % (vendor, said(exc))
    if isinstance(exc, ApiError):
        return unreachable if exc.retryable or exc.status >= 500 else "%s answered: %s" % (vendor, said(exc))
    if isinstance(exc, UpstreamBroken):
        return "%s gave an answer that could not be read: %s" % (vendor, exc)
    if isinstance(exc, (AuthRevoked, ConnectorError)):
        return "%s refused: %s" % (vendor, exc)
    # a refusal of this server's own is its sentence, without the status number in front
    detail = getattr(exc, "detail", None)
    if isinstance(detail, str) and detail:
        return detail
    return str(exc) or "%s failed (%s)." % (vendor, type(exc).__name__)


class Named:
    """A vendor's client whose failures say which vendor raised them, for a run that calls several."""

    def __init__(self, vendor: str, client: Any):
        self._vendor, self._client = vendor, client

    def __getattr__(self, name: str) -> Any:
        value = getattr(self._client, name)
        if not callable(value):
            return value

        def call(*args: Any, **kwargs: Any) -> Any:
            try:
                return value(*args, **kwargs)
            except Exception as exc:
                exc.vendor = self._vendor  # type: ignore[attr-defined]
                raise

        return call
