"""Social posts from the queue to the network: the clock claims what is due, the client sends it, the answer is written down.

The credentials are sealed with the same key as platform connections. A post is never sent twice by itself: when the answer is lost the post is
marked unknown, and a person looks at the account before queueing it again.
"""
from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping

import httpx

from app import holds, outside
from app.connectors.stored import BadCredentials, check_address
from app.crypto import CredentialCipher

from . import PublishError
from .bluesky import MAX_IMAGE_BYTES, BlueskyClient
from .pinterest import PinterestClient

log = logging.getLogger("hub")

BATCH = 20
STALE_CLAIM = timedelta(minutes=10)
#: A post of which nothing reached the network, because it did not answer or was busy, is tried again this often for this long past its time.
RETRY_EVERY = timedelta(minutes=5)
IMAGE_UNREACHED = "the image address did not answer"
RETRY_FOR = timedelta(hours=1)

#: What each network asks for when it is connected: (field, label, secret, where the value comes from).
FIELDS: dict[str, tuple[tuple[str, str, bool, str], ...]] = {
    "bluesky": (("handle", "Handle", False, "such as yourname.bsky.social"),
                ("app_password", "App password", True, "made in Bluesky under Settings, App passwords; not your sign-in password")),
    "pinterest": (("board_id", "Board id", False, "the board's number, from the list of boards your Pinterest app can read"),
                  ("client_id", "App id", False, "on your app's page at developers.pinterest.com"),
                  ("client_secret", "App secret", True, "the app secret key on the same page"),
                  ("refresh_token", "Refresh token", True, "given when you allow the app on your Pinterest account, with boards:read and pins:write")),
}
#: The field that names the account.
NAMED_BY = {"bluesky": "handle", "pinterest": "board_id"}

#: The answers to a sign-in that say it will not work again: a revoked or expired token, a deleted app password, a changed secret. OAuth gives
#: `invalid_grant` as a 400; Pinterest's description of its token endpoint lists 400, 401 and 403.
SIGN_IN_REFUSED = frozenset({400, 401, 403})


class SignInEnded(PublishError):
    """The network no longer takes what this account signs in with. Said on the post and kept on the account until it is connected again."""

    def __init__(self, name: str):
        super().__init__("%s no longer accepts this sign-in: connect the account again" % name)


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


def _image(url: str, limit: int | None = MAX_IMAGE_BYTES) -> tuple[bytes, str]:
    """The picture at an address, as bytes and type. With no `limit` only its being a picture is asked and nothing is read: Pinterest fetches a Pin's
    picture itself, follows a redirect as this check does not, and takes larger ones."""
    try:
        check_address(url)
        with httpx.Client(timeout=20.0, follow_redirects=False) as client:
            with client.stream("GET", url) as response:
                if limit is None and response.is_redirect:
                    return b"", ""
                mime = response.headers.get("content-type", "").split(";")[0]
                if response.status_code >= 500:
                    raise PublishError(IMAGE_UNREACHED)
                if response.status_code != 200 or not mime.startswith("image/"):
                    raise PublishError("the image address did not answer with an image")
                data = b""
                for chunk in response.iter_bytes() if limit is not None else ():
                    data += chunk
                    if len(data) > limit:
                        raise PublishError("the image is over 1,000,000 bytes")
    except BadCredentials as exc:
        # the address rules are a connector's, and their sentences name a server
        raise PublishError(str(exc).replace("A server address", "the image address").replace("That server address", "the image address").rstrip(".")) from None
    except (httpx.HTTPError, httpx.InvalidURL, ValueError):
        raise PublishError(IMAGE_UNREACHED) from None
    return data, mime


def check_image(network: str, url: str) -> None:
    """Asked when a post is queued or changed, so that a picture that cannot go is said then and not at the publishing time."""
    _image(url, MAX_IMAGE_BYTES if network == "bluesky" else None)


def _signed_in(name: str, sign_in, *args):
    """What `sign_in` gives. A refusal of the sign-in itself is told from a refusal of anything else."""
    try:
        return sign_in(*args)
    except PublishError as exc:
        if exc.status in SIGN_IN_REFUSED:
            raise SignInEnded(name) from exc
        raise


def _send_bluesky(values: dict[str, str], post: Mapping[str, Any]) -> str:
    """Publish one post. Returns the address the network gave it."""
    images = []
    if post["image_url"]:
        data, mime = _image(post["image_url"])
        images = [(data, mime, post["title"])]
    text = post["text"] + ((" " + post["link"]) if post["link"] and post["link"] not in post["text"] else "")
    client = bluesky_client(values)
    _signed_in("Bluesky", client.login)
    return client.publish(text, images)


async def _send_pin(db, post: Mapping[str, Any]) -> str:
    """Publish one Pin. Returns its id. The refresh token the network hands back is saved before the Pin is tried, so a Pin that fails loses none."""
    tenant, account = str(post["tenant_id"]), str(post["account_id"])
    # the account takes one turn while its token is exchanged, so two passes never spend the same one
    async with holds.turn(db, "social_account", tenant, account):
        async with db.unscoped() as conn:
            sealed = await conn.fetchval("select credentials_enc from social_account where id = $1", post["account_id"])
        if sealed is None:
            raise PublishError("the account was disconnected")
        values = _open(tenant, account, "pinterest", bytes(sealed))
        client = pinterest_client(values)
        token = await outside.run("pinterest", _signed_in, "Pinterest", client.refresh, values["refresh_token"])
        newest = token.get("refresh_token") or values["refresh_token"]
        if newest != values["refresh_token"]:
            async with db.unscoped() as conn:
                # unless the account was connected again or disconnected while Pinterest was being asked
                await conn.execute("update social_account set credentials_enc = $2 where id = $1 and credentials_enc = $3", post["account_id"],
                                   seal(tenant, account, "pinterest", {**values, "refresh_token": newest}), sealed)
    return await outside.run("pinterest", client.create_pin, token["access_token"], values["board_id"], post["image_url"], post["title"], post["text"],
                             post["link"])


def _in_words(network: str, exc: PublishError) -> str:
    """Why a post did not go, for the person reading the list. A message of our own is already in words."""
    name = {"bluesky": "Bluesky", "pinterest": "Pinterest"}.get(network, network)
    if exc.status is None:
        return "%s did not answer" % name if "no answer" in str(exc) else str(exc)
    if exc.status in (401, 403):
        return "%s refused it (error %d): check the account's access, or connect it again" % (name, exc.status)
    if exc.status == 429:
        return "%s asked to slow down (error 429)" % name
    if exc.status >= 500:
        return "%s had a problem (error %d)" % (name, exc.status)
    return "%s did not accept the post (error %d)" % (name, exc.status)


def _passing(exc: PublishError) -> bool:
    """A failure that says nothing against the post or the sign-in: the network was not reached, was busy or had a fault of its own."""
    return exc.status == 429 or (exc.status or 0) >= 500 or (exc.status is None and ("no answer" in str(exc) or str(exc) == IMAGE_UNREACHED))


async def next_due(db) -> datetime | None:
    """When the clock next has a post to send: the earliest one still ahead, or in a minute when more are due than one pass takes."""
    async with db.unscoped() as conn:
        # a post waiting to be tried again is due when its pause ends, not at the time it was set for
        row = await conn.fetchrow("select count(*) filter (where due <= now()) > $1 as more, min(due) filter (where due > now()) as later "
                                  "from (select greatest(publish_at, claimed_at + $2::interval) as due from social_post where state = 'queued') waiting",
                                  BATCH, RETRY_EVERY)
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
    published = 0
    for _ in range(BATCH):
        # one at a time, so that a restart leaves only the post in hand in doubt and the others still queued
        async with db.unscoped() as conn:
            row = await conn.fetchrow(
                "update social_post p set state = 'sending', claimed_at = now() from social_account a "
                "where a.id = p.account_id and p.id = (select id from social_post where state = 'queued' and publish_at <= now() "
                "and (claimed_at is null or claimed_at < now() - $1::interval) "
                "order by publish_at limit 1 for update skip locked) returning p.*, a.network, a.credentials_enc, a.removed_at", RETRY_EVERY)
        if row is None:
            break
        state, result, detail, ended = "failed", "", "", ""
        try:
            if row["removed_at"] is not None or row["credentials_enc"] is None:
                raise PublishError("the account was disconnected")
            if row["network"] == "pinterest":
                result = await _send_pin(db, row)
            else:
                values = _open(str(row["tenant_id"]), str(row["account_id"]), row["network"], bytes(row["credentials_enc"]))
                result = await outside.run("bluesky", _send_bluesky, values, dict(row))
            state, published = "published", published + 1
        except SignInEnded as exc:
            detail, ended = str(exc), str(exc)
        except PublishError as exc:
            # a lost answer or a server error from the call that makes the post: it may be up, so it is not called failed
            state = "unknown" if exc.may_exist else "failed"
            detail = _in_words(row["network"], exc) + (", so the post may be up: check the network before posting it again" if exc.may_exist else "")
            if not exc.may_exist and _passing(exc) and datetime.now(timezone.utc) - row["publish_at"] < RETRY_FOR:
                state, detail = "queued", detail + "; it is tried again in a few minutes"
        except ValueError as exc:
            detail = str(exc)
        except Exception as exc:  # noqa: BLE001  one post's fault must not leave the others claimed
            detail = "could not be published: try posting it again"
            log.warning("a post failed", extra={"event": "social_post_failed", "error": type(exc).__name__})
        async with db.unscoped() as conn:
            await conn.execute("update social_post set state = $2, result = $3, detail = $4 where id = $1", row["id"], state, result, detail[:300])
            # a post that got through shows the sign-in works
            if ended or state == "published":
                await conn.execute("update social_account set problem = $2 where id = $1 and problem is distinct from $2", row["account_id"], ended)
    return published
