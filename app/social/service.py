"""Social posts from the queue to the network: the clock claims what is due, the client sends it, the answer is written down.

The credentials are sealed with the same key as platform connections. A post is never sent twice by itself: when the answer is lost the post is
marked unknown, and a person looks at the account before queueing it again.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping

import httpx

from app.connectors.stored import check_address
from app.crypto import CredentialCipher

from . import PublishError
from .bluesky import MAX_IMAGE_BYTES, BlueskyClient
from .pinterest import PinterestClient

log = logging.getLogger("hub")

BATCH = 20
STALE_CLAIM = timedelta(minutes=10)

#: What each network asks for when it is connected: (field, label, secret).
FIELDS: dict[str, tuple[tuple[str, str, bool], ...]] = {
    "bluesky": (("handle", "Handle", False), ("app_password", "App password", True)),
    "pinterest": (("board_id", "Board id", False), ("client_id", "App id", False), ("client_secret", "App secret", True),
                  ("refresh_token", "Refresh token", True)),
}
#: The field that names the account.
NAMED_BY = {"bluesky": "handle", "pinterest": "board_id"}


def bluesky_client(values: Mapping[str, str]) -> BlueskyClient:
    return BlueskyClient(values["handle"], values["app_password"], service=os.environ.get("BLUESKY_SERVICE", "https://bsky.social"))


def pinterest_client(values: Mapping[str, str]) -> PinterestClient:
    client = PinterestClient(values["client_id"], values["client_secret"])
    base = os.environ.get("PINTEREST_API_BASE")
    if base:
        client.base = base
    return client


def check_account(network: str, values: dict[str, str]) -> dict[str, str]:
    """Sign in once with what was typed, so a wrong password is said now and not at the publishing time. Returns what to keep."""
    if network == "bluesky":
        bluesky_client(values).login()
        return values
    token = pinterest_client(values).refresh(values["refresh_token"])
    return {**values, "refresh_token": token.get("refresh_token") or values["refresh_token"]}


def seal(tenant_id: str, account_id: str, network: str, values: dict[str, str]) -> bytes:
    return CredentialCipher().encrypt(json.dumps(values), CredentialCipher.aad(tenant_id, account_id, network))


def _open(tenant_id: str, account_id: str, network: str, sealed: bytes) -> dict[str, str]:
    return json.loads(CredentialCipher().decrypt(sealed, CredentialCipher.aad(tenant_id, account_id, network)).reveal())


def _image(url: str) -> tuple[bytes, str]:
    check_address(url)
    with httpx.Client(timeout=20.0, follow_redirects=False) as client:
        with client.stream("GET", url) as response:
            if response.status_code != 200 or not response.headers.get("content-type", "").startswith("image/"):
                raise PublishError("the image address did not answer with an image")
            data = b""
            for chunk in response.iter_bytes():
                data += chunk
                if len(data) > MAX_IMAGE_BYTES:
                    raise PublishError("the image is over 1,000,000 bytes")
    return data, response.headers["content-type"].split(";")[0]


def _send(network: str, values: dict[str, str], post: Mapping[str, Any]) -> tuple[str, dict[str, str]]:
    """Publish one post. Returns the address or id the network gave it, and the credentials to keep."""
    if network == "bluesky":
        images = []
        if post["image_url"]:
            data, mime = _image(post["image_url"])
            images = [(data, mime, post["title"])]
        text = post["text"] + ((" " + post["link"]) if post["link"] and post["link"] not in post["text"] else "")
        return bluesky_client(values).publish(text, images), values
    client = pinterest_client(values)
    token = client.refresh(values["refresh_token"])
    kept = {**values, "refresh_token": token.get("refresh_token") or values["refresh_token"]}
    pin = client.create_pin(token["access_token"], values["board_id"], post["image_url"], post["title"], post["text"], post["link"])
    return pin, kept


async def next_due(db) -> datetime | None:
    """When the clock next has a post to send: the earliest one still ahead, or in a minute when more are due than one pass takes."""
    async with db.unscoped() as conn:
        row = await conn.fetchrow("select count(*) filter (where publish_at <= now()) > $1 as more, min(publish_at) filter (where publish_at > now()) as later "
                                  "from social_post where state = 'queued'", BATCH)
    return datetime.now(timezone.utc) + timedelta(minutes=1) if row["more"] else row["later"]


async def tell_clock(when: datetime) -> None:
    """Tell the outside timer (deploy/clock-worker, at CLOCK_URL) that a post waits for this time, so that a sleeping host is woken for it. A timer
    that cannot be told loses nothing: every tick's answer names the next time too."""
    url, secret = os.environ.get("CLOCK_URL", ""), os.environ.get("TICK_SECRET", "")
    if not url or not secret:
        return
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            (await client.post(url, headers={"Authorization": "Bearer " + secret}, json={"at": when.isoformat()})).raise_for_status()
    except httpx.HTTPError:
        log.warning("the clock was not told of a waiting post", extra={"event": "clock_not_told"})


async def publish_due(db) -> int:
    """One pass over the posts whose time has come. Returns how many were published."""
    async with db.unscoped() as conn:
        await conn.execute("update social_post set state = 'unknown', detail = 'the server stopped while publishing it' "
                           "where state = 'sending' and claimed_at < now() - $1::interval", STALE_CLAIM)
        rows = await conn.fetch(
            "update social_post p set state = 'sending', claimed_at = now() from social_account a "
            "where a.id = p.account_id and p.id in (select id from social_post where state = 'queued' and publish_at <= now() "
            "order by publish_at limit $1 for update skip locked) returning p.*, a.network, a.credentials_enc, a.removed_at", BATCH)
    published = 0
    for row in rows:
        state, result, detail = "failed", "", ""
        tenant, account = str(row["tenant_id"]), str(row["account_id"])
        kept = None
        try:
            if row["removed_at"] is not None or row["credentials_enc"] is None:
                raise PublishError("the account was disconnected")
            values = _open(tenant, account, row["network"], bytes(row["credentials_enc"]))
            result, kept = await asyncio.to_thread(_send, row["network"], values, dict(row))
            state, published = "published", published + 1
            kept = None if kept == values else kept
        except PublishError as exc:
            # no answer, or a server error from the call that makes the post: it may be up, so it is not called failed
            state = "unknown" if exc.may_exist or (exc.status is None and "no answer" in str(exc)) else "failed"
            detail = str(exc) + (", so the post may be up: check the network before posting it again" if exc.may_exist else "")
        except ValueError as exc:
            detail = str(exc)
        except Exception as exc:  # noqa: BLE001  one post's fault must not leave the others claimed
            detail = "could not be published (%s)" % type(exc).__name__
            log.warning("a post failed", extra={"event": "social_post_failed", "error": type(exc).__name__})
        async with db.unscoped() as conn:
            await conn.execute("update social_post set state = $2, result = $3, detail = $4 where id = $1", row["id"], state, result, detail[:300])
            if kept:
                await conn.execute("update social_account set credentials_enc = $2 where id = $1", row["account_id"],
                                   seal(tenant, account, row["network"], kept))
    return published
