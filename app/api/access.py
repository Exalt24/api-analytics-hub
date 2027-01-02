"""The account's own access: its keys, its store connections and, when the server allows it, a new client.

WHO MAY DO WHAT: an admin key only (`write:keys`, and `write:connections` for a store). The tenant comes from the key, as everywhere in this service.

api_key HAS NO ROW LEVEL SECURITY (migrations/003: it is read before the tenant is known), so every statement on it here names the caller's tenant itself. That is the one
place in the API where isolation is a WHERE clause, and tests/test_live_use_db.py holds another account's admin key against them.

A KEY IS SHOWN ONCE. Only its SHA-256 is stored, so nobody can read it back; a lost key is revoked and replaced.

A STORE CAN BE PUT RIGHT: its token is replaced, or it is disconnected. Disconnecting removes a store with no saved figures altogether; one with figures keeps them, its
token is wiped and it is marked revoked, and connecting the same address again brings it back.

A NEW CLIENT is a new tenant, which no tenant's key may make on its own: the request also carries the server's AGENCY_KEY. With none set on the server, adding clients is off.
"""
from __future__ import annotations

import hmac
import os
import re
import uuid
from datetime import date, datetime, timezone

import asyncpg
from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field

from app import access_rules
from app.api.auth import Principal, generate_key, hash_key, requires
from app.api.esign import portal_link_base
from app.api.platforms import try_out
from app.connectors import shopify_access, stored
from app.connectors.renewal import BadCredentials
from app.crypto import CredentialCipher, CryptoError
from app.inventory import order_store
from app.inventory import store as inventory_store
from app.sync.clock import restart

router = APIRouter()

#: A store's permanent Shopify address. Only this form is stored, since it is what the Admin API is called on.
SHOP_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,58}\.myshopify\.com$")
SLUG_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
#: The product's own subdomains (web/lib/portal.ts), which no client's portal may take.
RESERVED_SLUGS = frozenset({"www", "api", "admin", "app", "portal", "mail", "static", "assets"})
#: A shorter server secret than this is taken as not set.
AGENCY_KEY_MIN = 16

NO_CIPHER = "This server has no usable credential key, so it cannot keep a store's token. Nothing was saved."
ALREADY = "That store is already connected to this account. To change its token, press Replace token beside it in the list."
NO_STORE = "That store is not connected to this account."


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class NewKey(Strict):
    label: str = Field(min_length=1, max_length=80)
    role: str = Field(default="viewer", pattern="^(viewer|operator|admin)$")
    #: Limits on this key (app/access_rules.py). Left out, the key has none.
    stops_on: date | None = None
    #: Where `stops_on` was chosen, as an IANA name: the key works to the end of that day there. Left out, the day is UTC's.
    time_zone: str | None = Field(default=None, max_length=64)
    downloads: bool = True
    reports_from: str | None = Field(default=None, pattern=r"^[0-9]{4}-(0[1-9]|1[0-2])$")


class NewToken(Strict):
    """One of the three ways into a store: an access token, a client ID and secret, or those with a refresh token (app/connectors/shopify_access.py)."""

    access_token: str | None = Field(default=None, min_length=8, max_length=500)
    client_id: str | None = Field(default=None, max_length=200)
    client_secret: str | None = Field(default=None, max_length=500)
    refresh_token: str | None = Field(default=None, max_length=500)

    def kept_values(self) -> dict[str, str]:
        try:
            return shopify_access.typed(self.model_dump(include={"access_token", "client_id", "client_secret", "refresh_token"}))
        except BadCredentials as exc:
            raise _refuse(422, str(exc)) from None


class NewConnection(NewToken):
    shop: str = Field(min_length=1, max_length=200)
    name: str | None = Field(default=None, max_length=120)


class NewClient(Strict):
    name: str = Field(min_length=1, max_length=120)
    slug: str = Field(min_length=1, max_length=63)
    agency_key: str = Field(min_length=1, max_length=200)


class ClientKey(Strict):
    slug: str = Field(min_length=1, max_length=63)
    agency_key: str = Field(min_length=1, max_length=200)


def _agency(given: str) -> None:
    expected = agency_key()
    if expected is None:
        raise _refuse(403, "Adding clients is switched off on this server: whoever runs it sets AGENCY_KEY.")
    if not hmac.compare_digest(given.encode(), expected.encode()):
        raise _refuse(403, "That agency key was not accepted.")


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
            "select id, label, role, created_at, revoked_at, stops_on, stops_zone, downloads, reports_from, last_used_at from api_key where tenant_id = $1::uuid order by revoked_at is not null, created_at, id", principal.tenant_id)
        stores = await conn.fetch(
            "select id, external_account, display_name from platform_connection where platform = 'shopify' and status <> 'revoked' order by external_account")
        others = await conn.fetch(
            "select id, platform, external_account, display_name from platform_connection where platform <> 'shopify' and status <> 'revoked' order by platform, external_account")
        # disconnecting keeps a row only for what was saved from it, and that stays deletable for as long as it is kept
        gone = await conn.fetch(
            "select id, platform, external_account, display_name from platform_connection where status = 'revoked' order by platform, external_account")
    said = await stored.notices(request.app.state.worker_db, principal.tenant_id)
    ways = await stored.sign_ins(request.app.state.worker_db, principal.tenant_id)
    return {
        "stores": [{"id": str(r["id"]), "shop": r["external_account"], "name": r["display_name"],
                    "sign_in": shopify_access.SHORT.get(ways.get(str(r["id"])))} for r in stores],
        "connections": [{"id": str(r["id"]), "platform": r["platform"], "account": r["external_account"], "name": r["display_name"],
                         "notice": said.get(str(r["id"]))} for r in others],
        "disconnected": [{"id": str(r["id"]), "platform": r["platform"], "account": r["external_account"], "name": r["display_name"]} for r in gone],
        "portal_url": _portal(slug),
        "can_connect_store": _cipher() is not None,
        "can_add_client": agency_key() is not None,
        "keys": [{"id": str(r["id"]), "label": r["label"], "role": r["role"], "created_at": r["created_at"].isoformat(),
                  "revoked_at": r["revoked_at"].isoformat() if r["revoked_at"] else None, "current": str(r["id"]) == principal.key_id,
                  "stops_on": r["stops_on"].isoformat() if r["stops_on"] else None, "downloads": r["downloads"], "reports_from": r["reports_from"], "last_used_at": r["last_used_at"].isoformat() if r["last_used_at"] else None,
                  # by the same clock that refuses the key at sign in (app/access_rules.py)
                  "expired": bool(r["stops_on"] and r["stops_on"] < access_rules.today_in(r["stops_zone"]))} for r in rows],
    }


@router.post("/api/access/keys", status_code=status.HTTP_201_CREATED)
async def create_key(body: NewKey, request: Request, principal: Principal = Depends(requires("write:keys"))):
    label = body.label.strip()
    if not label:
        raise _refuse(422, "Say who the key is for.")
    zone = access_rules.known_zone(body.time_zone)
    if principal.stops_on and body.stops_on and body.stops_on.isoformat() == principal.stops_on:
        zone = principal.stops_zone  # the same last day as the maker's ends at the same moment, never later
    if body.stops_on and body.stops_on < access_rules.today_in(zone):
        raise _refuse(422, "That last day has already passed.")
    too_wide = access_rules.wider(principal, body.stops_on, body.downloads, body.reports_from)
    if too_wide:
        raise _refuse(422, too_wide)
    raw = generate_key()
    async with request.app.state.db.tenant(principal.tenant_id) as conn:
        key_id = await conn.fetchval("insert into api_key (tenant_id, key_hash, label, role, stops_on, downloads, reports_from, stops_zone) "
                                     "values ($1::uuid, $2, $3, $4, $5, $6, $7, $8) returning id",
                                     principal.tenant_id, hash_key(raw), label, body.role, body.stops_on, body.downloads, body.reports_from, zone if body.stops_on else None)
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
    """Keep what signs in to a Shopify store, encrypted and tied to this row. What renews is tried first, since a wrong secret would otherwise only show at the
    next sync; an access token on its own is kept as given. The store is first read by the next sync."""
    shop = body.shop.strip().lower().removeprefix("https://").removeprefix("http://").split("/")[0]
    if not SHOP_RE.match(shop):
        raise _refuse(422, "Give the store's myshopify.com address, like example.myshopify.com.")
    cipher = _cipher()
    if cipher is None:
        raise _refuse(409, NO_CIPHER)
    name = (body.name or "").strip() or None
    values = body.kept_values()
    way = shopify_access.kind(values)
    if way != "token":
        # before a refresh token is spent on a store that cannot be added
        async with request.app.state.db.tenant(principal.tenant_id) as conn:
            if await conn.fetchval("select 1 from platform_connection where platform = 'shopify' and external_account = $1 and status <> 'revoked'", shop):
                raise _refuse(409, ALREADY)
        await try_out("shopify", shop, values)
    try:
        async with request.app.state.db.tenant(principal.tenant_id) as conn:
            # a store disconnected earlier still holds its figures, so its own row is taken up again
            earlier = await conn.fetchrow("select id, status from platform_connection where platform = 'shopify' and external_account = $1 for update", shop)
            if earlier is not None and earlier["status"] != "revoked":
                raise _refuse(409, ALREADY)
            connection_id = str(earlier["id"]) if earlier is not None else str(uuid.uuid4())
            blob = stored.seal(cipher, principal.tenant_id, connection_id, "shopify", values)
            if earlier is not None:
                await conn.execute("update platform_connection set credentials_enc = $2, status = 'active', display_name = coalesce($3, display_name) where id = $1::uuid",
                                   connection_id, blob, name)
            else:
                await conn.execute(
                    """insert into platform_connection (id, tenant_id, platform, external_account, display_name, credentials_enc, scopes)
                       values ($1::uuid, $2::uuid, 'shopify', $3, $4, $5, $6)""",
                    connection_id, principal.tenant_id, shop, name, blob, ["read_orders"])
    except asyncpg.UniqueViolationError:
        raise _refuse(409, ALREADY) from None
    if earlier is not None:
        async with request.app.state.worker_db.unscoped() as conn:
            await restart(conn, connection_id, principal.tenant_id)
        # its kept stock counts again, as disconnecting it worked the plan out without it. Asked as the request role, which is the one that may see the tables.
        async with request.app.state.db.tenant(principal.tenant_id) as conn:
            planned = await _planned(conn)
        if planned:
            await _replan(request, principal.tenant_id)
    return {"id": connection_id, "shop": shop, "kind": way, "kept": _kept(way)}


def _kept(way: str) -> str:
    """What is said of the credential just saved. A token on its own is not tried, and a mistyped one would otherwise read as connected."""
    return shopify_access.KEPT[way] + (" It was saved without being tried, so the next sync is its first use." if way == "token" else "")


async def _planned(conn) -> bool:
    """Whether the database has the stock planning tables: one without them has no plan to keep or to work out again."""
    return await conn.fetchval("select exists (select 1 from information_schema.columns where table_name = 'inventory_variant' and column_name = 'connection_id')")


async def _replan(request: Request, tenant_id: str) -> None:
    async with request.app.state.db.tenant(tenant_id) as conn:
        try:
            await inventory_store.recalculate(conn, tenant_id, datetime.now(timezone.utc).date())
        except LookupError:
            pass  # no plan was ever made


async def _store(conn, connection_id: str, *, any_platform: bool = False, disconnected: bool = False):
    """The caller's own connected store (or any connection), or 404: row level security shows another account's to no one."""
    try:
        wanted = str(uuid.UUID(connection_id))
    except ValueError:
        raise _refuse(404, NO_STORE) from None
    row = await conn.fetchrow(
        "select id from platform_connection where id = $1::uuid and ($2 or platform = 'shopify') and ($3 or status <> 'revoked') for update", wanted, any_platform, disconnected)
    if row is None:
        raise _refuse(404, NO_STORE)
    return wanted


@router.post("/api/access/connections/{connection_id}/token")
async def replace_token(connection_id: str, body: NewToken, request: Request, principal: Principal = Depends(requires("write:connections"))):
    """A mistyped or rotated token put right, or one way in changed for another. The next sync uses it."""
    cipher = _cipher()
    if cipher is None:
        raise _refuse(409, NO_CIPHER)
    values = body.kept_values()
    way = shopify_access.kind(values)
    if way != "token":
        async with request.app.state.db.tenant(principal.tenant_id) as conn:
            found = await _store(conn, connection_id)
            shop = await conn.fetchval("select external_account from platform_connection where id = $1::uuid", found)
        await try_out("shopify", shop, values)  # with no row held: a sync renewing this store holds it while it asks Shopify
    async with request.app.state.db.tenant(principal.tenant_id) as conn:
        found = await _store(conn, connection_id)
        await conn.execute("update platform_connection set credentials_enc = $2, status = 'active' where id = $1::uuid",
                           found, stored.seal(cipher, principal.tenant_id, found, "shopify", values))
    async with request.app.state.worker_db.unscoped() as conn:
        await restart(conn, found, principal.tenant_id)
    return {"id": found, "kind": way, "kept": _kept(way)}


@router.post("/api/access/connections/{connection_id}/disconnect")
async def disconnect_store(connection_id: str, request: Request, remove_figures: bool = False, principal: Principal = Depends(requires("write:connections"))):
    """Stop reading a store or an account and forget its token.

    Saved figures are kept unless `remove_figures` asks for them to go, for an account connected by mistake."""
    async with request.app.state.db.tenant(principal.tenant_id) as conn:
        # one disconnected earlier is found again only to delete what was kept of it
        found = await _store(conn, connection_id, any_platform=True, disconnected=remove_figures)
        planned = await _planned(conn)
        if planned:
            await order_store.adopt_unowned(conn, str(found))
        kept = not remove_figures and (await conn.fetchval("select exists (select 1 from metric_snapshot where connection_id = $1::uuid)", found)
                                       or planned and await conn.fetchval("select exists (select 1 from inventory_variant where connection_id = $1::uuid)", found))
        dropped, cancelled = await order_store.drop_draft_lines(conn, str(found), "api key %s" % principal.key_id[:8]) if planned else (0, 0)
        if kept:
            await conn.execute("update platform_connection set status = 'revoked', credentials_enc = ''::bytea where id = $1::uuid", found)
        else:
            await order_store.keep_line_store(conn, str(found))
            # Shopify can ask later for its customers to be erased, and with the connection gone nothing else says this account held the shop
            try:
                async with conn.transaction():
                    await conn.execute(
                        "insert into shopify_removed (tenant_id, shop, order_ids) select c.tenant_id, lower(c.external_account), "
                        "coalesce((select array_agg(distinct d.shop_id) from shopify_delivery d where d.connection_id = c.id and d.shop_id is not null), '{}') "
                        "from platform_connection c where c.id = $1::uuid and c.platform = 'shopify' on conflict (tenant_id, shop) do update set removed_at = now(), "
                        "order_ids = array(select distinct unnest(shopify_removed.order_ids || excluded.order_ids))", found)
            except (asyncpg.UndefinedTableError, asyncpg.UndefinedColumnError):
                pass
            await conn.execute("select set_config('inventory.removing_store', 'on', true)")
            await conn.execute("delete from platform_connection where id = $1::uuid", found)
    # the plan is worked out again, so nothing is still ordered for a store that has gone
    if planned:
        await _replan(request, principal.tenant_id)
    return {"id": found, "figures_kept": kept, **({"draft_lines_removed": dropped} if dropped else {}), **({"draft_orders_cancelled": cancelled} if cancelled else {})}


@router.post("/api/access/clients", status_code=status.HTTP_201_CREATED)
async def add_client(body: NewClient, request: Request, principal: Principal = Depends(requires("write:keys"))):
    """A new account with its first admin key. Needs the server's own agency key on top of an admin key."""
    _agency(body.agency_key)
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


@router.post("/api/access/clients/key", status_code=status.HTTP_201_CREATED)
async def new_client_key(body: ClientKey, request: Request, principal: Principal = Depends(requires("write:keys"))):
    """A new admin key for a client added here, whose first one was lost before it was copied. Needs the server's own agency key, as adding the client did."""
    _agency(body.agency_key)
    slug, raw = body.slug.strip().lower(), generate_key()
    # No role may look an account up by its short name (row level security on tenant), so each account added here is opened in turn: those are the ones with a
    # 'first admin' key, which api_key (no row level security) can list. The agency key checked above is what allows crossing accounts.
    async with request.app.state.db.unscoped() as conn:
        for row in await conn.fetch("select distinct tenant_id from api_key where label = 'first admin'"):
            await conn.execute("select set_config('app.tenant_id', $1, true)", str(row["tenant_id"]))
            found = await conn.fetchrow("select name, slug from tenant where slug = $1", slug)
            if found is None:
                continue
            await conn.execute("insert into api_key (tenant_id, key_hash, label, role) values ($1::uuid, $2, 'admin, made again', 'admin')", str(row["tenant_id"]), hash_key(raw))
            return {"name": found["name"], "slug": found["slug"], "key": raw, "portal_url": _portal(found["slug"])}
    raise _refuse(404, "No client added here has that short name.")
