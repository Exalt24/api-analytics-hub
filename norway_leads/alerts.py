"""A source failure is written to the log and, when a webhook is set, posted to it as {"text": ...}."""
from __future__ import annotations

import logging
from urllib.parse import urlsplit

import httpx

log = logging.getLogger("norway_leads")


def alert(message: str, webhook: str = "", http: httpx.Client | None = None) -> bool:
    """True when the webhook took it. Never raises: a broken webhook must not hide the failure it reports."""
    log.error("ALERT: %s", message)
    if not webhook:
        return False
    try:
        if urlsplit(webhook).scheme not in ("http", "https"):
            raise ValueError("the webhook is not an http address")
        send = http.post if http is not None else httpx.post
        send(webhook, json={"text": f"norway_leads: {message}"}, timeout=15.0).raise_for_status()
    except (httpx.HTTPError, ValueError) as error:
        # The webhook address is a secret, so only the kind of failure is logged.
        log.error("the alert webhook failed (%s)", type(error).__name__)
        return False
    return True
