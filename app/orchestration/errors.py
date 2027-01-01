"""The typed failures of the Asana and Azure DevOps clients.

A caller must be able to tell three things apart without reading a message: a failure that waiting fixes (RateLimitedError), one that a person must fix (AuthError, a 4xx that is
the caller's own request), and one where the request MAY have been applied (OutcomeUnknown: a create whose answer never arrived). A retry of the last kind without a look first is how
one failure log becomes two tickets.
"""
from __future__ import annotations


class OrchestrationError(Exception):
    """Base of every failure raised here."""


class ApiError(OrchestrationError):
    def __init__(self, status: int, messages: list[str] | None = None, *, retryable: bool = False, body: str = ""):
        self.status = status
        self.messages = list(messages or [])
        self.retryable = retryable
        #: The start of the answer's body, for a caller that needs more than the messages (Linear's error codes live in it).
        self.body = body
        super().__init__("HTTP %d: %s" % (status, "; ".join(self.messages) or "no message"))


class AuthError(ApiError):
    """401 or 403, or an HTML sign in page where JSON was due. Retrying cannot help."""


class UnreadableAnswer(ApiError):
    """A success status over something that is not the vendor's answer: a maintenance page, a sign-in wall, an empty body. It says nothing about
    what was sent, so waiting can mend it; and what was written may have been taken."""

    def __init__(self, status: int, messages: list[str] | None = None):
        super().__init__(status, messages, retryable=True)


class RateLimitedError(ApiError):
    """The vendor said wait, and the wait was longer than the client is allowed to sleep, or the retries ran out."""

    def __init__(self, retry_after: float | None, messages: list[str] | None = None):
        super().__init__(429, messages, retryable=True)
        self.retry_after = retry_after


class OutcomeUnknown(OrchestrationError):
    """A request that creates something got no answer (a dropped connection, a 5xx). The thing may exist."""


class NotYet(ApiError):
    """The service cannot do this yet and says so in words a person can read: asked again later."""
