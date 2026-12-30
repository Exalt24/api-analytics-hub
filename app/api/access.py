"""The account's own access: its keys, its store connections and, when the server allows it, a new client.

WHO MAY DO WHAT: an admin key only (`write:keys`, and `write:connections` for a store). The tenant comes from the key, as everywhere in this service.

api_key HAS NO ROW LEVEL SECURITY (migrations/003: it is read before the tenant is known), so every statement on it here names the caller's tenant itself. That is the one
place in the API where isolation is a WHERE clause, and tests/test_live_use_db.py holds another account's admin key against them.

A KEY IS SHOWN ONCE. Only its SHA-256 is stored, so nobody can read it back; a lost key is revoked and replaced.

A NEW CLIENT is a new tenant, which no tenant's key may make on its own: the request also carries the server's AGENCY_KEY. With none set on the server, adding clients is off.
"""
from __future__ import annotations

import hmac
import json
import os
import re
import uuid

import asyncpg
from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field

from app.api.auth import Principal, generate_key, hash_key, requires
from app.api.esign import portal_link_base
from app.crypto import CredentialCipher, CryptoError

router = APIRouter()

#: A store's permanent Shopify address. Only this form is stored, since it is what the Admin API is called on.
SHOP_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,58}\.myshopify\.com$")
SLUG_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
#: The product's own subdomains (web/lib/portal.ts), which no client's portal may take.
RESERVED_SLUGS = frozenset({"www", "api", "admin", "app", "portal", "mail", "static", "assets"})
#: A shorter server secret than this is taken as not set.
AGENCY_KEY_MIN = 16


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class NewKey(Strict):
    label: str = Field(min_length=1, max_length=80)
    role: str = Field(default="viewer", pattern="^(viewer|operator|admin)$")


class NewConnection(Strict):
    shop: str = Field(min_length=1, max_length=200)
    access_token: str = Field(min_length=8, max_length=500)
    name: str | None = Field(default=None, max_length=120)


class NewClient(Strict):
    name: str = Field(min_length=1, max_length=120)
    slug: str = Field(min_length=1, max_length=63)
    agency_key: str = Field(min_length=1, max_length=200)


def agency_key() -> str | None:
    value = os.environ.get("AGENCY_KEY", "")
    return value if len(value) >= AGENCY_KEY_MIN else None


def _cipher() -> CredentialCipher | None:
    try:
        return CredentialCipher()
    except (CryptoError, ValueError):
        return None


def _portal(slug: str | None) -> str | None:
    base = portal_link_base()
    return "%s://%s.%s/" % (base[0], slug, base[1]) if base and slug else None


def _refuse(code: int, detail: str) -> HTTPException:
    return HTTPException(status_code=code, detail=detail)


@router.get("/api/access")
async def access(request: Request, principal: Principal = Depends(requires("write:keys"))):
    """What the access page shows: this account's keys, where its clients sign in, and which of the two optional actions this server can do."""
    async with request.app.state.db.tenant(principal.tenant_id) as conn:
        slug = await conn.fetchval("select slug from tenant")
        rows = await conn.fetch(
            "select id, label, role, created_at, revoked_at from api_key where tenant_id = $1::uuid order by revoked_at is not null, created_at, id", principal.tenant_id)
    return {
        "portal_url": _portal(slug),
        "can_connect_store": _cipher() is not None,
        "can_add_client": agency_key() is not None,
        "keys": [{"id": str(r["id"]), "label": r["label"], "role": r["role"], "created_at": r["created_at"].isoformat(),
                  "revoked_at": r["revoked_at"].isoformat() if r["revoked_at"] else None, "current": str(r["id"]) == principal.key_id} for r in rows],
    }


@router.post("/api/access/keys", status_code=status.HTTP_201_CREATED)
async def create_key(body: NewKey, request: Request, principal: Principal = Depends(requires("write:keys"))):
    label = body.label.strip()
    if not label:
        raise _refuse(422, "Say who the key is for.")
    raw = generate_key()
    async with request.app.state.db.tenant(principal.tenant_id) as conn:
        key_id = await conn.fetchval("insert into api_key (tenant_id, key_hash, label, role) values ($1::uuid, $2, $3, $4) returning id",
                                     principal.tenant_id, hash_key(raw), label, body.role)
    return {"id": str(key_id), "label": label, "role": body.role, "key": raw}


@router.post("/api/access/keys/{key_id}/revoke")
async def revoke_key(key_id: str, request: Request, principal: Principal = Depends(requires("write:keys"))):
    """Stop a key working, from the next request on. The key in use is not revoked here, so nobody locks themselves out with one press."""
    try:
        key_id = str(uuid.UUID(key_id))
    except ValueError:
        raise _refuse(404, "no such key") from None
    if key_id == principal.key_id:
        raise _refuse(409, "This is the key you are signed in with. Sign in with another admin key to revoke it.")
    async with request.app.state.db.tenant(principal.tenant_id) as conn:
        found = await conn.fetchval("update api_key set revoked_at = coalesce(revoked_at, now()) where id = $1::uuid and tenant_id = $2::uuid returning id",
                                    key_id, principal.tenant_id)
    if found is None:
        raise _refuse(404, "no such key")
    return {"id": key_id, "revoked": True}


@router.post("/api/access/connections", status_code=status.HTTP_201_CREATED)
async def connect_store(body: NewConnection, request: Request, principal: Principal = Depends(requires("write:connections"))):
    """Keep a Shopify store's Admin API token, encrypted and tied to this row. The store is first read by the next sync."""
    shop = body.shop.strip().lower().removeprefix("https://").removeprefix("http://").split("/")[0]
    if not SHOP_RE.match(shop):
        raise _refuse(422, "Give the store's myshopify.com address, like example.myshopify.com.")
    cipher = _cipher()
    if cipher is None:
        raise _refuse(409, "This server has no usable credential key, so it cannot keep a store's token. Nothing was saved.")
    connection_id = str(uuid.uuid4())
    blob = cipher.encrypt(json.dumps({"access_token": body.access_token.strip()}), CredentialCipher.aad(principal.tenant_id, connection_id, "shopify"))
    try:
        async with request.app.state.db.tenant(principal.tenant_id) as conn:
            await conn.execute(
                """insert into platform_connection (id, tenant_id, platform, external_account, display_name, credentials_enc, scopes)
                   values ($1::uuid, $2::uuid, 'shopify', $3, $4, $5, $6)""",
                connection_id, principal.tenant_id, shop, (body.name or "").strip() or None, blob, ["read_orders"])
    except asyncpg.UniqueViolationError:
        raise _refuse(409, "That store is already connected to this account.") from None
    return {"id": connection_id, "shop": shop}


@router.post("/api/access/clients", status_code=status.HTTP_201_CREATED)
async def add_client(body: NewClient, request: Request, principal: Principal = Depends(requires("write:keys"))):
    """A new account with its first admin key. Needs the server's own agency key on top of an admin key."""
    expected = agency_key()
    if expected is None:
        raise _refuse(403, "Adding clients is switched off on this server: whoever runs it sets AGENCY_KEY.")
    if not hmac.compare_digest(body.agency_key.encode(), expected.encode()):
        raise _refuse(403, "That agency key was not accepted.")
    slug = body.slug.strip().lower()
    if not SLUG_RE.match(slug) or slug in RESERVED_SLUGS:
        raise _refuse(422, "The short name is letters, digits and hyphens, and is not one the product uses itself.")
    name = body.name.strip()
    if not name:
        raise _refuse(422, "Give the client's name.")
    tenant_id, raw = str(uuid.uuid4()), generate_key()
    try:
        # the session is scoped to the new account, which is what lets its own row be written under row level security
        async with request.app.state.db.tenant(tenant_id) as conn:
            await conn.execute("insert into tenant (id, slug, name) values ($1::uuid, $2, $3)", tenant_id, slug, name)
            await conn.execute("insert into api_key (tenant_id, key_hash, label, role) values ($1::uuid, $2, 'first admin', 'admin')", tenant_id, hash_key(raw))
    except asyncpg.UniqueViolationError:
        raise _refuse(409, "That short name is already taken.") from None
    return {"name": name, "slug": slug, "key": raw, "portal_url": _portal(slug)}
