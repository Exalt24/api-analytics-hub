"""A vendor's failure as a sentence a person can act on: who failed, and whether to replace a key, wait, or read what the vendor said.

The exception's own text carries class names and status codes, which belong in the log and not on a page.
"""
from __future__ import annotations

import re
from typing import Any

import httpx

from app.connectors.base import AuthExpired, AuthRevoked, ConnectorError, RateLimited, UpstreamBroken
from app.orchestration.errors import ApiError, AuthError, OutcomeUnknown, RateLimitedError

#: A refusal over a permission says which one, so the vendor's words are kept; a refusal of the key itself only says to replace it.
_PERMISSION = re.compile(r"permission|scope|_manage|ads_read|access denied", re.I)


def said(exc: BaseException) -> str:
    """The vendor's own words, without the status code this server puts in front of them."""
    return "; ".join(str(m) for m in getattr(exc, "messages", []) or []) or str(exc)


def why(vendor: str, exc: BaseException, *, replace: str = "Replace it under Connected tools.") -> str:
    unreachable = "%s could not be reached. It will be tried again." % vendor
    slow = "%s asked us to slow down. It will be tried again." % vendor
    if isinstance(exc, AuthExpired):
        return "%s refused the store's token. Replace it on the Access page." % vendor
    if isinstance(exc, AuthError):
        words = said(exc)
        return "%s refused: %s" % (vendor, words) if _PERMISSION.search(words) else "%s refused the key. %s" % (vendor, replace)
    if isinstance(exc, RateLimited):
        return unreachable if re.search(r"transport|\b5\d\d\b", str(exc)) else slow
    if isinstance(exc, RateLimitedError):
        return slow
    if isinstance(exc, (OutcomeUnknown, httpx.HTTPError)):
        return unreachable
    if isinstance(exc, ApiError):
        return unreachable if exc.retryable or exc.status >= 500 else "%s answered: %s" % (vendor, said(exc))
    if isinstance(exc, UpstreamBroken):
        return "%s gave an answer that could not be read: %s" % (vendor, exc)
    if isinstance(exc, (AuthRevoked, ConnectorError)):
        return "%s refused: %s" % (vendor, exc)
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
