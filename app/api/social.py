"""Publishing to Bluesky and Pinterest from the hub: connect an account, queue a post for a time, read what became of it."""
from __future__ import annotations

import re
import uuid
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, ConfigDict, Field

from app import outside
from app.pasted import pasted
from app.api.access import _cipher
from app.api.auth import Principal, requires
from app.api.refused import Refused
from app.social import PublishError, service
from app.social.bluesky import MAX_GRAPHEMES, graphemes

router = APIRouter(prefix="/api/social")

#: The answers that say something about the details typed. Any other means the network is busy or broken.
REFUSALS = frozenset({400, 401, 403, 404, 422})
#: How far behind the clock a time may be and still mean now.
JUST_PAST = timedelta(minutes=2)


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class NewAccount(Strict):
    network: str = Field(pattern="^(bluesky|pinterest)$")
    fields: dict[str, str] = Field(max_length=8)


class NewPost(Strict):
    account_id: uuid.UUID
    text: str = Field(default="", max_length=800)
    title: str = Field(default="", max_length=100)
    image_url: str = Field(default="", max_length=2000)
    link: str = Field(default="", max_length=2000)
    publish_at: datetime | None = None
    #: Send the same post under the same key again and nothing is queued twice.
    key: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_.-]{1,80}$")
    #: The post that did not go out, when this one takes its place.
    replaces: uuid.UUID | None = None


class ChangedPost(NewPost):
    #: What the boxes were drawn from; a save made from an older screen is refused.
    seen: NewPost | None = None


class CancelledPost(Strict):
    #: What the screen showed; a cancel pressed on an older one is refused.
    seen: NewPost | None = None


_BLUESKY_POST = re.compile(r"at://(did:[A-Za-z0-9:._%-]+)/app\.bsky\.feed\.post/([A-Za-z0-9._~-]+)")


def _post_url(network: str, result: str) -> str | None:
    """Where a person sees the post, from the address or number the network gave it; None for anything else."""
    if network == "bluesky" and (made := _BLUESKY_POST.fullmatch(result)):
        return "https://bsky.app/profile/%s/post/%s" % made.groups()
    if network == "pinterest" and re.fullmatch(r"[0-9]+", result):
        return "https://www.pinterest.com/pin/%s/" % result
    return None


#: How many posts that are over (published, failed, cancelled, not known) one answer lists until more are asked for.
PAST = 50
_POSTS = ("select p.id, p.account_id, p.text, p.title, p.image_url, p.link, p.publish_at, p.state, p.result, p.detail, a.network, a.account, "
          "exists (select 1 from social_post n where n.replaces = p.id) as posted_again "
          "from social_post p join social_account a on a.id = p.account_id ")


@router.get("")
async def overview(request: Request, past: int = Query(default=PAST, ge=1, le=5000), principal: Principal = Depends(requires("read:social"))):
    """Every post still to go out, soonest first, then the newest `past` of the others; `older` says whether there are more of those."""
    async with request.app.state.db.tenant(principal.tenant_id) as conn:
        accounts = await conn.fetch("select id, network, account, credentials_enc is not null as connected, problem from social_account where removed_at is null "
                                    "order by network, account")
        waiting = await conn.fetch(_POSTS + "where p.state in ('queued', 'sending') order by p.publish_at, p.created_at")
        over = await conn.fetch(_POSTS + "where p.state not in ('queued', 'sending') order by p.publish_at desc, p.created_at desc limit $1", past + 1)
    return {
        "can_connect": _cipher() is not None,
        "networks": {name: [{"key": k, "label": label, "secret": secret, "hint": hint} for k, label, secret, hint in fields] for name, fields in service.FIELDS.items()},
        "accounts": [{"id": str(r["id"]), "network": r["network"], "account": r["account"], "connected": r["connected"], "problem": r["problem"]} for r in accounts],
        "posts": [{**dict(r), "id": str(r["id"]), "account_id": str(r["account_id"]), "publish_at": r["publish_at"].isoformat(),
                   "url": _post_url(r["network"], r["result"])} for r in [*waiting, *over[:past]]],
        "older": len(over) > past,
    }


@router.post("/accounts", status_code=status.HTTP_201_CREATED)
async def connect(body: NewAccount, request: Request, principal: Principal = Depends(requires("write:connections"))):
    wanted = [k for k, *_ in service.FIELDS[body.network]]
    values = {k: pasted(body.fields.get(k, "")) for k in wanted}
    if set(body.fields) - set(wanted) or not all(values.values()) or any(len(v) > 1000 for v in values.values()):
        raise Refused("Fill in every field for this network.", [k for k, v in values.items() if not v or len(v) > 1000])
    if _cipher() is None:
        raise HTTPException(409, "This server has no usable credential key, so no account can be kept.")
    if body.network == "bluesky":
        values[service.NAMED_BY["bluesky"]] = _handle(values[service.NAMED_BY["bluesky"]])
        if not values[service.NAMED_BY["bluesky"]]:
            raise Refused("Fill in every field for this network.", [service.NAMED_BY["bluesky"]])
    try:
        kept = await outside.run(body.network, service.check_account, body.network, values)
    except PublishError as exc:
        # only these say something about what was typed; a busy or broken network must not send the person to change a password that works
        if exc.status in REFUSALS:
            raise HTTPException(422, "The network refused these details.") from None
        raise HTTPException(424, "The network could not be reached. Try again in a moment.") from None
    tenant, name = principal.tenant_id, values[service.NAMED_BY[body.network]]
    async with request.app.state.db.tenant(tenant) as conn:
        # an account kept under another spelling of the same handle is the same account
        if body.network == "bluesky":
            await conn.execute(
                "update social_account set account = $1 where id = (select id from social_account where network = 'bluesky' and lower(ltrim(account, '@')) = $1 "
                "order by (account = $1) desc, (removed_at is null) desc limit 1) and account <> $1", name)
        account_id = str(await conn.fetchval(
            "insert into social_account (tenant_id, network, account) values ($1::uuid, $2, $3) "
            "on conflict (tenant_id, network, account) do update set removed_at = null returning id", tenant, body.network, name))
        await conn.execute("update social_account set credentials_enc = $2, problem = '' where id = $1::uuid", account_id,
                           service.seal(tenant, account_id, body.network, kept))
    return {"id": account_id, "network": body.network, "account": name}


@router.post("/accounts/{account_id}/remove")
async def remove(account_id: uuid.UUID, request: Request, principal: Principal = Depends(requires("write:connections"))):
    async with request.app.state.db.tenant(principal.tenant_id) as conn:
        if await conn.fetchval("update social_account set removed_at = now(), credentials_enc = null where id = $1 and removed_at is null returning 1",
                               account_id) is None:
            raise HTTPException(404, "no such account")
        await conn.execute("update social_post set state = 'cancelled', detail = 'the account was disconnected' where account_id = $1 and state = 'queued'",
                           account_id)
    return {"removed": True}


def _web_address(typed: str) -> str:
    """The link as it is posted. One typed as "www.example.com" goes out as dead text, so it gets its https://."""
    link = typed.strip()
    if not link:
        return ""
    if not re.match(r"https?://", link, re.I) and not re.match(r"(mailto|tel|data|javascript):|[^/]*://", link, re.I):
        link = "https://" + link
    try:
        parts = urlsplit(link)
        sound = parts.scheme.lower() in ("http", "https") and "." in (parts.hostname or "") and not any(c.isspace() for c in link)
    except ValueError:
        sound = False
    if not sound:
        raise HTTPException(422, "The link is a web address, such as https://www.example.com/page.")
    return link


def _handle(typed: str) -> str:
    """One profile, one name: a handle is the same with or without its @ and in any capitals."""
    return typed if typed.startswith("did:") else typed.lstrip("@").lower()


def _when(asked: datetime | None, now: datetime) -> datetime:
    """The time a post is to go out: now when none is given."""
    when = asked or now
    if when.tzinfo is None:
        raise HTTPException(422, "Give the time with its time zone.")
    # a box that gives minutes is up to a minute behind the clock, so a moment just past still means now
    if when < now - JUST_PAST:
        raise HTTPException(422, "That time has already passed.")
    when = max(when, now)
    if when > now + timedelta(days=366):
        raise HTTPException(422, "Pick a time within a year.")
    return when


async def _sendable(request: Request, tenant_id: str, body: NewPost) -> None:
    """Refuse now what would only fail at the publishing time, and give a bare link its https://. The picture is fetched with no database connection
    held."""
    body.link = _web_address(body.link)
    async with request.app.state.db.tenant(tenant_id) as conn:
        account = await conn.fetchrow("select network, credentials_enc is not null as connected from social_account where id = $1 and removed_at is null",
                                      body.account_id)
    if account is None:
        raise HTTPException(404, "That account is not connected.")
    if not account["connected"]:
        raise HTTPException(409, "Connect that account again before posting to it.")
    network = account["network"]
    if network == "bluesky":
        whole = body.text + ((" " + body.link) if body.link and body.link not in body.text else "")
        if not whole and not body.image_url:
            raise HTTPException(422, "Write something or give an image.")
        if (over := graphemes(whole) - MAX_GRAPHEMES) > 0:
            raise HTTPException(422, "A Bluesky post is at most 300 characters, the link included. This one is %d over." % over)
    if network == "pinterest" and not body.image_url.startswith("https://"):
        raise HTTPException(422, "A Pin needs an https image address.")
    if body.image_url:
        try:
            await outside.run("images", service.check_image, network, body.image_url)
        except PublishError as exc:
            words = str(exc)
            raise HTTPException(422, words[:1].upper() + words[1:] + ".") from None


def _wake(request: Request, background: BackgroundTasks, when: datetime, now: datetime) -> None:
    if when <= now:
        background.add_task(service.publish_due, request.app.state.worker_db)
    else:
        background.add_task(service.tell_clock, when)


@router.post("/posts", status_code=status.HTTP_202_ACCEPTED)
async def queue(body: NewPost, request: Request, background: BackgroundTasks, principal: Principal = Depends(requires("write:sync"))):
    key = body.key

    async def held():
        """The post this press already made. One that failed or was cancelled never went out, so the press is free to make another."""
        nonlocal key
        if key is None:
            return None
        async with request.app.state.db.tenant(principal.tenant_id) as conn:
            while True:
                row = await conn.fetchrow("select id, state from social_post where tenant_id = $1::uuid and send_key = $2", principal.tenant_id, key)
                if row is None or row["state"] not in ("failed", "cancelled"):
                    return row
                key += "~"

    async def replacement():
        """The post already made in the place of the one this press replaces, if there is one."""
        if body.replaces is None:
            return None
        async with request.app.state.db.tenant(principal.tenant_id) as conn:
            old = await conn.fetchval("select state from social_post where id = $1", body.replaces)
            if old is None:
                raise HTTPException(404, "That post is not here.")
            if old in ("queued", "sending", "published"):
                raise HTTPException(409, "Only a post that did not go out can be posted again.")
            return await conn.fetchrow("select id, state from social_post where replaces = $1", body.replaces)

    # asked before anything else is judged: a second press is answered even when its time has since gone by
    if before := await held() or await replacement():
        return {"id": str(before["id"]), "state": before["state"], "already": True}
    now = datetime.now(timezone.utc)
    when = _when(body.publish_at, now)
    await _sendable(request, principal.tenant_id, body)
    async with request.app.state.db.tenant(principal.tenant_id) as conn:
        post_id = await conn.fetchval(
            "insert into social_post (tenant_id, account_id, text, title, image_url, link, publish_at, send_key, replaces) "
            "values ($1::uuid, $2, $3, $4, $5, $6, $7, $8, $9) on conflict do nothing returning id",
            principal.tenant_id, body.account_id, body.text, body.title, body.image_url, body.link, when, key, body.replaces)
    if post_id is None:
        before = await held() or await replacement()
        return {"id": str(before["id"]), "state": before["state"], "already": True}
    _wake(request, background, when, now)
    return {"id": str(post_id), "state": "queued"}


NOT_WAITING = "Only a post that is still waiting can be changed."
CHANGED_SINCE = "The post was changed since you saw it. Check it and save again."
_WORDS = ("account_id", "text", "title", "image_url", "link")


@router.post("/posts/{post_id}")
async def change(post_id: uuid.UUID, body: ChangedPost, request: Request, background: BackgroundTasks, principal: Principal = Depends(requires("write:sync"))):
    """Replace what a waiting post says and when it goes. The time it already has may be sent back as it is, even when that moment has just gone by."""
    async with request.app.state.db.tenant(principal.tenant_id) as conn:
        held = await conn.fetchrow("select account_id, text, title, image_url, link, publish_at from social_post where id = $1 and state = 'queued'", post_id)
    if held is None:
        raise HTTPException(409, NOT_WAITING)
    seen, kept = body.seen, held["publish_at"]
    if seen and (any(getattr(seen, name) != held[name] for name in _WORDS) or (seen.publish_at and seen.publish_at != kept)):
        raise HTTPException(409, CHANGED_SINCE)
    now = datetime.now(timezone.utc)
    when = kept if body.publish_at == kept else _when(body.publish_at, now)
    await _sendable(request, principal.tenant_id, body)
    async with request.app.state.db.tenant(principal.tenant_id) as conn:
        # the publishing pass may have taken it, or another person saved it, while the picture was being looked at
        if await conn.fetchval("update social_post set account_id = $2, text = $3, title = $4, image_url = $5, link = $6, publish_at = $7, claimed_at = null "
                               "where id = $1 and state = 'queued' and (account_id, text, title, image_url, link, publish_at) = ($8, $9, $10, $11, $12, $13) returning 1",
                               post_id, body.account_id, body.text, body.title, body.image_url, body.link, when,
                               held["account_id"], held["text"], held["title"], held["image_url"], held["link"], kept) is None:
            waiting = await conn.fetchval("select 1 from social_post where id = $1 and state = 'queued'", post_id)
            raise HTTPException(409, CHANGED_SINCE if waiting else NOT_WAITING)
    _wake(request, background, when, now)
    return {"id": str(post_id), "state": "queued"}


@router.post("/posts/{post_id}/cancel")
async def cancel(post_id: uuid.UUID, request: Request, body: CancelledPost | None = None, principal: Principal = Depends(requires("write:sync"))):
    seen = body.seen if body else None
    async with request.app.state.db.tenant(principal.tenant_id) as conn:
        # the row is held while it is compared, so a save at the same moment is either before the comparison or after the cancel
        held = await conn.fetchrow("select account_id, text, title, image_url, link, publish_at from social_post where id = $1 and state = 'queued' for update", post_id)
        if held is None:
            raise HTTPException(409, "Only a post that is still waiting can be cancelled.")
        if seen and (any(getattr(seen, name) != held[name] for name in _WORDS) or (seen.publish_at and seen.publish_at != held["publish_at"])):
            raise HTTPException(409, "The post was changed since you saw it. Check it before cancelling it.")
        await conn.execute("update social_post set state = 'cancelled' where id = $1", post_id)
    return {"state": "cancelled"}
