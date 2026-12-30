"""Publishing to Bluesky and Pinterest from the hub: connect an account, queue a post for a time, read what became of it."""
from __future__ import annotations

import asyncio
import re
import uuid
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field

from app.api.access import _cipher
from app.api.auth import Principal, requires
from app.social import PublishError, service
from app.social.bluesky import MAX_GRAPHEMES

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


_BLUESKY_POST = re.compile(r"at://(did:[A-Za-z0-9:._%-]+)/app\.bsky\.feed\.post/([A-Za-z0-9._~-]+)")


def _post_url(network: str, result: str) -> str | None:
    """Where a person sees the post, from the address or number the network gave it; None for anything else."""
    if network == "bluesky" and (made := _BLUESKY_POST.fullmatch(result)):
        return "https://bsky.app/profile/%s/post/%s" % made.groups()
    if network == "pinterest" and re.fullmatch(r"[0-9]+", result):
        return "https://www.pinterest.com/pin/%s/" % result
    return None


@router.get("")
async def overview(request: Request, principal: Principal = Depends(requires("read:social"))):
    async with request.app.state.db.tenant(principal.tenant_id) as conn:
        accounts = await conn.fetch("select id, network, account from social_account where removed_at is null order by network, account")
        posts = await conn.fetch("select p.id, p.text, p.title, p.publish_at, p.state, p.result, p.detail, a.network, a.account from social_post p "
                                 "join social_account a on a.id = p.account_id order by p.publish_at desc limit 50")
    return {
        "can_connect": _cipher() is not None,
        "networks": {name: [{"key": k, "label": label, "secret": secret} for k, label, secret in fields] for name, fields in service.FIELDS.items()},
        "accounts": [{"id": str(r["id"]), "network": r["network"], "account": r["account"]} for r in accounts],
        "posts": [{**dict(r), "id": str(r["id"]), "publish_at": r["publish_at"].isoformat(), "url": _post_url(r["network"], r["result"])} for r in posts],
    }


@router.post("/accounts", status_code=status.HTTP_201_CREATED)
async def connect(body: NewAccount, request: Request, principal: Principal = Depends(requires("write:connections"))):
    wanted = [k for k, _, _ in service.FIELDS[body.network]]
    values = {k: str(body.fields.get(k, "")).strip() for k in wanted}
    if set(body.fields) - set(wanted) or not all(values.values()) or any(len(v) > 1000 for v in values.values()):
        raise HTTPException(422, "Fill in every field for this network.")
    if _cipher() is None:
        raise HTTPException(409, "This server has no usable credential key, so no account can be kept.")
    try:
        kept = await asyncio.to_thread(service.check_account, body.network, values)
    except PublishError as exc:
        # only these say something about what was typed; a busy or broken network must not send the person to change a password that works
        if exc.status in REFUSALS:
            raise HTTPException(422, "The network refused these details.") from None
        raise HTTPException(424, "The network could not be reached. Try again in a moment.") from None
    tenant, name = principal.tenant_id, values[service.NAMED_BY[body.network]]
    async with request.app.state.db.tenant(tenant) as conn:
        account_id = str(await conn.fetchval(
            "insert into social_account (tenant_id, network, account) values ($1::uuid, $2, $3) "
            "on conflict (tenant_id, network, account) do update set removed_at = null returning id", tenant, body.network, name))
        await conn.execute("update social_account set credentials_enc = $2 where id = $1::uuid", account_id,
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


@router.post("/posts", status_code=status.HTTP_202_ACCEPTED)
async def queue(body: NewPost, request: Request, background: BackgroundTasks, principal: Principal = Depends(requires("write:sync"))):
    now = datetime.now(timezone.utc)
    when = body.publish_at or now
    if when.tzinfo is None:
        raise HTTPException(422, "Give the time with its time zone.")
    # a box that gives minutes is up to a minute behind the clock, so a moment just past still means now
    if when < now - JUST_PAST:
        raise HTTPException(422, "That time has already passed.")
    when = max(when, now)
    if when > now + timedelta(days=366):
        raise HTTPException(422, "Pick a time within a year.")
    async with request.app.state.db.tenant(principal.tenant_id) as conn:
        network = await conn.fetchval("select network from social_account where id = $1 and removed_at is null", body.account_id)
        if network is None:
            raise HTTPException(404, "That account is not connected.")
        if network == "bluesky":
            whole = body.text + ((" " + body.link) if body.link and body.link not in body.text else "")
            if not whole and not body.image_url:
                raise HTTPException(422, "Write something or give an image.")
            if len(whole) > MAX_GRAPHEMES:
                raise HTTPException(422, "A Bluesky post is at most 300 characters, the link included.")
        if network == "pinterest" and not body.image_url.startswith("https://"):
            raise HTTPException(422, "A Pin needs an https image address.")
        post_id = await conn.fetchval(
            "insert into social_post (tenant_id, account_id, text, title, image_url, link, publish_at) values ($1::uuid, $2, $3, $4, $5, $6, $7) returning id",
            principal.tenant_id, body.account_id, body.text, body.title, body.image_url, body.link, when)
    if when <= now:
        background.add_task(service.publish_due, request.app.state.worker_db)
    else:
        background.add_task(service.tell_clock, when)
    return {"id": str(post_id), "state": "queued"}


@router.post("/posts/{post_id}/cancel")
async def cancel(post_id: uuid.UUID, request: Request, principal: Principal = Depends(requires("write:sync"))):
    async with request.app.state.db.tenant(principal.tenant_id) as conn:
        if await conn.fetchval("update social_post set state = 'cancelled' where id = $1 and state = 'queued' returning 1", post_id) is None:
            raise HTTPException(409, "Only a post that is still waiting can be cancelled.")
    return {"state": "cancelled"}
