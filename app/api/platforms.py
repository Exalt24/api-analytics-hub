"""Every platform in the registry can be connected: what it needs, and keeping it.

GET says which fields a platform asks for, so a form is drawn from the registry and never typed by hand. POST tries the credential once against the
platform before keeping it, so a wrong token fails in front of the person who pasted it, then puts the connection on the schedule.
"""
from __future__ import annotations

import logging
import re
import uuid

import asyncpg
from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field

from app import outside
from app.api.auth import Principal, requires
from app.api.refused import Refused, in_words, named, turned_down
from app.connectors import stored
from app.connectors.base import AuthExpired, AuthRevoked, ConnectorError
from app.connectors.registry import UnknownPlatform, registry
from app.crypto import CredentialCipher, CryptoError
from app.sync.clock import restart

log = logging.getLogger("hub")
router = APIRouter()

ALREADY = "That account is already connected."
NO_CONNECTION = "no such connection"
#: Platforms whose account is named by its address, so that one store or org can be found somewhere new.
MOVABLE = frozenset({"odoo", "salesforce"})


class NewPlatformConnection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    credentials: dict[str, str] = Field(max_length=12)
    name: str | None = Field(default=None, max_length=120)
    #: For a new token only: the address typed is where the connected store or org lives now.
    same_store: bool = False


@router.get("/api/platforms")
async def platforms(principal: Principal = Depends(requires("write:connections"))):
    """Shopify is connected on its own route, which checks the store address; everything else is connected here."""
    out = []
    for platform in registry.platforms():
        spec = registry.get(platform)
        notes = stored.box_notes(spec)
        out.append({
            "platform": platform,
            "label": spec.label,
            "metrics": sorted(spec.supported_metrics),
            "fields": [{"key": f.key, "label": f.label, "secret": f.secret, "hint": f.hint, "optional": f.optional, "note": notes.get(f.key)} for f in spec.credential_fields],
            "steps": list(spec.steps),
            "link": None if spec.link is None else {"text": spec.link[0], "url": spec.link[1], "field": spec.link[2]},
            "movable": platform in MOVABLE,
        })
    return {"platforms": out}


def _not_taken(platform: str, exc: Exception, spent: str = "") -> str:
    """A refusal, as who refused, their words and what to do next. `spent` says what the try used up, and then it is the next thing to do."""
    said = in_words(str(exc), registry.get(platform).credential_fields).rstrip(".")
    if not re.match(r"[^.:]{1,40} did not (accept|take)\b", said):  # some refusals already say who refused, and once is enough
        said = "%s did not accept that: %s" % (registry.get(platform).label, said)
    return "%s.%s" % (said, spent or " Check what you typed and try again.")


async def _checked(platform: str, typed: dict[str, str], known: str | None = None) -> tuple[str, dict[str, str], CredentialCipher]:
    """The account these fields belong to, the values to keep, and the cipher to keep them with, once the platform has accepted them. `known` is the
    account of a connection whose credentials are being replaced, so it need not be typed again."""
    try:
        spec = registry.get(platform)
        field = spec.account_field
        if known and field and not str(typed.get(field, "")).strip():
            typed = {**typed, field: known}
        # a server address is checked by looking its name up, which can wait a long time
        values = await outside.run("names", stored.clean_fields, platform, typed)
    except UnknownPlatform:
        raise HTTPException(404, "no such platform") from None
    except stored.BadCredentials as exc:
        raise Refused(in_words(str(exc), spec.credential_fields), getattr(exc, "fields", None) or named(str(exc), spec.credential_fields)) from None
    try:
        cipher = CredentialCipher()
    except (CryptoError, ValueError):
        raise HTTPException(409, "This server has no usable credential key, so it cannot keep a token. Nothing was saved.") from None
    try:
        values, traded = await stored.trade(platform, values)
    except stored.BadCredentials as exc:
        # a trade is about the code, unless the sentence sends the person to another box first
        raise Refused(str(exc), named(str(exc), spec.credential_fields) or ["code"]) from None
    except ConnectorError as exc:
        if exc.retryable:
            raise HTTPException(424, "The platform could not be reached, so nothing was saved. Open the approval page again for a new code.") from None
        raise Refused(_not_taken(platform, exc), named(str(exc), spec.credential_fields) or ["code"]) from None
    spent = " The code has been used up: open the approval page again and paste the new one." if traded else ""
    account = await try_out(platform, "", values, traded=traded, spent=spent)
    return account, values, cipher


async def try_out(platform: str, account: str, values: dict[str, str], *, traded: bool = False, spent: str = "") -> str:
    """Ask the platform once with these values, and put into them whatever it renewed. Returns the account they reach; a refusal is an HTTPException."""
    fields = registry.get(platform).credential_fields
    try:
        connector = stored.build(platform, account, values)
    except (ValueError, TypeError) as exc:
        raise Refused(in_words(str(exc), fields), named(str(exc), fields)) from None
    try:
        account = connector.external_account

        def renewed() -> bool:
            # some connectors answer with the pair they hold, renewed or not: only a different one has spent what was typed
            return any(values.get(k) != v for k, v in getattr(connector, "rotated_credentials", dict)().items())

        try:
            await connector.verify()
        except NotImplementedError:
            pass  # no cheap call on this platform: the first sync is the check
        except ConnectorError as exc:
            if not exc.retryable or isinstance(exc, AuthExpired):
                if not traded and renewed():
                    spent = " The refresh token has been used up by this check: make a new one before trying again."
                # once a code was traded, what was typed is gone and the code is the box to fill again
                at = ["code"] if traded else turned_down(str(exc), fields, values, credential=isinstance(exc, (AuthExpired, AuthRevoked)))
                raise Refused(_not_taken(platform, exc, spent), at) from None
            # a renewal that went through has spent the token that was typed: the new one is kept, and the first sync checks the rest
            if not renewed() and not traded:
                raise HTTPException(424, "The platform is busy or down, so nothing was saved. Try again in a moment.") from None
        except UnicodeEncodeError:  # a curly quote or an accented letter in a key: it cannot be sent at all, so the platform was never asked
            raise Refused("A key holds a character that cannot be part of one, such as a curly quote. Paste it again.",
                          [key for key, value in values.items() if not value.isascii()]) from None
        except Exception:  # noqa: BLE001  a network or parse failure here is the platform not answering, and nothing is kept
            log.exception("could not check a new connection", extra={"event": "connect_check_failed", "platform": platform})
            if not renewed() and not traded:
                # not a 5xx: this server answered, and it knows that nothing was saved
                raise HTTPException(424, "The platform could not be reached, so nothing was saved.") from None
        # a check can renew a single use token, and the one to keep is the newest
        values.update(getattr(connector, "rotated_credentials", dict)())
    finally:
        await connector.aclose()
    return account


async def _schedule(request: Request, tenant_id: str, connection_id: str) -> None:
    async with request.app.state.worker_db.unscoped() as conn:
        await restart(conn, connection_id, tenant_id)


@router.post("/api/platforms/{platform}/connections", status_code=status.HTTP_201_CREATED)
async def connect(platform: str, body: NewPlatformConnection, request: Request, principal: Principal = Depends(requires("write:connections"))):
    if platform == "shopify":
        raise HTTPException(409, "A Shopify store is connected on the Access page, which checks its address.")
    account, values, cipher = await _checked(platform, body.credentials)
    name = (body.name or "").strip() or None
    try:
        async with request.app.state.db.tenant(principal.tenant_id) as conn:
            # an account disconnected earlier still holds its figures, so its own row is taken up again
            earlier = await conn.fetchrow("select id, status from platform_connection where platform = $1 and external_account = $2 for update", platform, account)
            if earlier is not None and earlier["status"] != "revoked":
                raise HTTPException(409, ALREADY)
            connection_id = str(earlier["id"]) if earlier is not None else str(uuid.uuid4())
            blob = stored.seal(cipher, principal.tenant_id, connection_id, platform, values)
            if earlier is not None:
                await conn.execute("update platform_connection set credentials_enc = $2, status = 'active', display_name = coalesce($3, display_name) where id = $1::uuid",
                                   connection_id, blob, name)
            else:
                await conn.execute(
                    "insert into platform_connection (id, tenant_id, platform, external_account, display_name, credentials_enc, scopes) "
                    "values ($1::uuid, $2::uuid, $3, $4, $5, $6, $7)",
                    connection_id, principal.tenant_id, platform, account, name, blob, [])
    except asyncpg.UniqueViolationError:
        raise HTTPException(409, ALREADY) from None
    await _schedule(request, principal.tenant_id, connection_id)
    return {"id": connection_id, "platform": platform, "account": account, "notice": stored.notice(platform, values)}


@router.post("/api/platforms/connections/{connection_id}/credentials")
async def replace_credentials(connection_id: str, body: NewPlatformConnection, request: Request,
                              principal: Principal = Depends(requires("write:connections"))):
    """A token that ran out or was rotated, put right. It must belong to the account already connected."""
    try:
        connection_id = str(uuid.UUID(connection_id))
    except ValueError:
        raise HTTPException(404, NO_CONNECTION) from None
    async with request.app.state.db.tenant(principal.tenant_id) as conn:
        found = await conn.fetchrow(
            "select platform, external_account from platform_connection where id = $1::uuid and platform <> 'shopify' and status <> 'revoked'", connection_id)
    if found is None:
        raise HTTPException(404, NO_CONNECTION)
    held = await stored.settings_held(request.app.state.worker_db, principal.tenant_id, connection_id)
    typed = {**body.credentials, **{key: value for key, value in held.items() if not str(body.credentials.get(key, "")).strip()}}
    account, values, cipher = await _checked(found["platform"], typed, known=found["external_account"])
    moved = account != found["external_account"] and body.same_store and found["platform"] in MOVABLE
    if account != found["external_account"] and not moved:
        spec = registry.get(found["platform"])
        # the account typed where one was, or else the secrets: they are what belongs elsewhere
        typed = [f.key for f in spec.credential_fields if f.secret and str(body.credentials.get(f.key, "")).strip()]
        if spec.account_field and str(body.credentials.get(spec.account_field, "")).strip():
            typed = [spec.account_field]
        # connecting the new address as a second account would count every day both have read twice
        way = " If it is the same store at a new address, tick that below and save again." if found["platform"] in MOVABLE else ""
        raise Refused("Those belong to %s. This connection reads %s.%s" % (account, found["external_account"], way), typed)
    try:
        async with request.app.state.db.tenant(principal.tenant_id) as conn:
            await conn.execute("update platform_connection set credentials_enc = $2, status = 'active', external_account = $3 where id = $1::uuid and status <> 'revoked'",
                               connection_id, stored.seal(cipher, principal.tenant_id, connection_id, found["platform"], values), account)
    except asyncpg.UniqueViolationError:
        raise HTTPException(409, "%s already has its own entry here, so this one cannot take its address. Disconnect that one and delete its figures first." % account) from None
    await _schedule(request, principal.tenant_id, connection_id)
    return {"id": connection_id, "notice": stored.notice(found["platform"], values)}
