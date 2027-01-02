"""The step between the registry and a running sync: what a connection stores, the connector it names, and the token it hands back.

One encrypted blob per connection holds every credential field of its platform. A Shopify connection is the older shape (the token only, the shop in
`external_account`), so it is completed from the row here and nowhere else.
"""
from __future__ import annotations

import contextlib
import ipaddress
import json
import logging
import os
import socket
from functools import partial
from urllib.parse import urlparse

from app import holds
from app.pasted import pasted
from app.connectors import renewal, shopify_access
from app.connectors.base import Connector, ConnectorError
from app.connectors.renewal import BadCredentials
from app.connectors.registry import ConnectorSpec, registry
from app.crypto import CredentialCipher, CryptoError

log = logging.getLogger("hub")

#: The one permission each Google platform reads with, checked against what an approval says it granted.
_GOOGLE_SCOPES = {"ga4": "https://www.googleapis.com/auth/analytics.readonly", "gsc": "https://www.googleapis.com/auth/webmasters.readonly",
                  "gbp": "https://www.googleapis.com/auth/business.manage", "google_ads": "https://www.googleapis.com/auth/adwords"}

#: Credential fields that name a server this one will call. A tenant types them, so they may not point inside the host's own network.
ADDRESS_FIELDS = frozenset({"base_url", "api_url", "instance_url"})


class Unreadable(RuntimeError):
    """The stored credential cannot be turned back into a connector. The message says why, without any of it."""


def check_address(value: str) -> None:
    """https and a public address. ALLOW_PRIVATE_CONNECTOR_HOSTS=1 is for a local run against a stand-in server."""
    if os.environ.get("ALLOW_PRIVATE_CONNECTOR_HOSTS") == "1":
        return
    parsed = urlparse(value.strip())
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise BadCredentials("A server address must be a plain https address.")
    try:
        found = socket.getaddrinfo(parsed.hostname, parsed.port or 443, proto=socket.IPPROTO_TCP)
    except (OSError, UnicodeError):
        raise BadCredentials("That server address could not be found.") from None
    if not all(ipaddress.ip_address(info[4][0].split("%")[0]).is_global for info in found):
        raise BadCredentials("That server address is inside a private network, so it cannot be used.")


def clean_fields(platform: str, typed: dict[str, str]) -> dict[str, str]:
    """The platform's own fields, trimmed, every required one present and none it does not have."""
    spec = registry.get(platform)
    known = {f.key: f for f in spec.credential_fields}
    unknown = sorted(set(typed) - set(known))
    if unknown:
        raise BadCredentials("%s has no field named %s." % (spec.label, ", ".join(unknown)))
    values = {key: pasted(typed.get(key, "")) for key in known}
    missing = [f.label for f in spec.credential_fields if not values[f.key] and not f.optional]
    if missing:
        raise BadCredentials("Give %s." % ", ".join(missing))
    if spec.renews is not None:
        values = _access_fields(spec, values)
    for key in ADDRESS_FIELDS & set(values):
        try:
            check_address(values[key])
        except BadCredentials as exc:
            exc.fields = [key]  # the words say "server address", which is not what every platform calls the box
            raise
    return {key: value for key, value in values.items() if value}


def box_notes(spec: ConnectorSpec) -> dict[str, str]:
    """What a box's label says where "optional" would be wrong: on a platform that renews its own access, one of two sets of boxes has to be filled
    (`_access_fields`, below)."""
    if spec.renews is None:
        return {}
    keys = {f.key for f in spec.credential_fields}
    client = "needed unless you paste only an access token"
    notes = {"client_id": client, "client_secret": client, "code": "this or a refresh token",
             "refresh_token": "this or a code" if "code" in keys else client, "access_token": "on its own, for a short trial"}
    if spec.account_field and any(f.key == spec.account_field and f.optional for f in spec.credential_fields):
        notes[spec.account_field] = "leave empty with a code"
    return {key: note for key, note in notes.items() if key in keys}


def _access_fields(spec: ConnectorSpec, values: dict[str, str]) -> dict[str, str]:
    """For a platform that renews its own access: what renews (a code or a refresh token, with the client it belongs to), or else a bare access token."""
    labels = {f.key: f.label for f in spec.credential_fields}
    renews = [key for key in ("code", "refresh_token") if values.get(key)]
    if renews:
        lacking = [labels[key] for key in ("client_id", "client_secret") if not values[key]]
        if lacking:
            raise BadCredentials("Give %s." % ", ".join(lacking))
    elif not values["access_token"]:
        raise BadCredentials("Give %s." % ", ".join([labels["client_id"], labels["client_secret"], labels.get("code", labels["refresh_token"])]))
    dropped = {"access_token"} if renews else {"client_id", "client_secret"}
    if "code" in renews:
        dropped.add("refresh_token")
    values = {key: value for key, value in values.items() if key not in dropped}
    # an approval can name the account by itself; without one a person says which it is
    if spec.account_field and not values.get(spec.account_field) and "code" not in renews:
        raise BadCredentials("Give %s." % labels[spec.account_field])
    return values


async def trade(platform: str, values: dict[str, str]) -> tuple[dict[str, str], bool]:
    """The values with a pasted code traded for the refresh token kept in its place, and whether that happened."""
    if "code" not in values:
        return values, False
    spec = registry.get(platform)
    values = dict(values)
    try:
        code, company = renewal.read_pasted(values.pop("code"))
        body = await renewal.exchange(spec.renews, values["client_id"], values["client_secret"], code)
        if platform in _GOOGLE_SCOPES and body.get("scope") and _GOOGLE_SCOPES[platform] not in str(body["scope"]).split():
            raise BadCredentials("Google did not grant access to %s. Open the approval page again and leave its box ticked." % spec.label)
    except renewal.BadCode as exc:
        raise BadCredentials(str(exc)) from None
    values["refresh_token"] = body["refresh_token"]
    field = spec.account_field
    if field and not values.get(field):
        if company:
            values[field] = company
        elif spec.renews is renewal.XERO:
            found = await renewal.organisations(body["access_token"])
            if len(found) != 1:
                raise BadCredentials("That approval reaches %d organisations%s. Put one id into Organisation id, then paste a new code." % (
                    len(found), ": " + ", ".join("%s (%s)" % (name, ident) for ident, name in found[:20]) if found else ""))
            values[field] = found[0][0]
        else:
            raise BadCredentials("Give %s, then paste a new code." % {f.key: f.label for f in spec.credential_fields}[field])
    return values, True


def notice(platform: str, values: dict[str, str]) -> str | None:
    """What a person should know about a connection that was made to last and will not."""
    vendor = registry.get(platform).renews
    if vendor is None or values.get("refresh_token"):
        return None
    return renewal.runs_out(vendor, "kept")


async def _readable(worker_db, tenant_id: str, platforms: list[str]):
    """(id, platform, fields) of the tenant's connections on these platforms. `worker_db` is the worker role's pool, the only one that may read a credential."""
    async with worker_db.unscoped() as conn:
        rows = await conn.fetch("select id, platform, credentials_enc from platform_connection where tenant_id = $1::uuid and platform = any($2::text[]) "
                                "and status <> 'revoked' and octet_length(credentials_enc) > 0", tenant_id, platforms)
    for row in rows:
        try:
            values = _open(CredentialCipher(), tenant_id, str(row["id"]), row)
        except (CryptoError, ValueError):
            continue  # an unreadable credential is said by the sync that meets it
        yield str(row["id"]), row["platform"], values


#: Settings a replace of credentials keeps when their box is left empty: the form opens empty, and each would go without a word.
KEPT_WHEN_EMPTY = ("account_name", "database", "time_zone")


def kept_keys(fields) -> set[str]:
    """The boxes a person is never made to type again: the plain ones a platform cannot do without, such as its server address."""
    return {f.key for f in fields if not f.secret and not f.optional}


async def settings_held(worker_db, tenant_id: str, connection_id: str) -> dict[str, str]:
    """The stored settings of a connection that a replace keeps. Empty when the stored credential cannot be read."""
    row = await _row(worker_db, tenant_id, connection_id)
    try:
        values = _open(CredentialCipher(), tenant_id, connection_id, row)
    except (CryptoError, ValueError):
        return {}
    kept = kept_keys(registry.get(row["platform"]).credential_fields) | set(KEPT_WHEN_EMPTY)
    return {key: values[key] for key in kept if values.get(key)}


async def notices(worker_db, tenant_id: str) -> dict[str, str]:
    """connection id -> notice, for the tenant's connections."""
    renewing = [p for p in registry.platforms() if registry.get(p).renews is not None]
    return {ident: said async for ident, platform, values in _readable(worker_db, tenant_id, renewing) if (said := notice(platform, values))}


async def sign_ins(worker_db, tenant_id: str) -> dict[str, str]:
    """connection id -> which of the three ways in each of the tenant's Shopify stores keeps (shopify_access.kind)."""
    return {ident: shopify_access.kind(values) async for ident, _, values in _readable(worker_db, tenant_id, ["shopify"])}


def build(platform: str, account: str, values: dict[str, str]) -> Connector:
    if platform == "shopify":
        values = {**values, "shop_domain": account}
    spec = registry.get(platform)
    return spec.factory(**values)


def seal(cipher: CredentialCipher, tenant_id: str, connection_id: str, platform: str, values: dict[str, str]) -> bytes:
    return cipher.encrypt(json.dumps(values), CredentialCipher.aad(tenant_id, connection_id, platform))


async def _row(db, tenant_id: str, connection_id: str):
    async with db.unscoped() as conn:
        return await conn.fetchrow(
            "select platform, external_account, credentials_enc from platform_connection where id = $1::uuid and tenant_id = $2::uuid",
            connection_id, tenant_id,
        )


def _open(cipher: CredentialCipher, tenant_id: str, connection_id: str, row) -> dict[str, str]:
    secret = cipher.decrypt(bytes(row["credentials_enc"]), CredentialCipher.aad(tenant_id, connection_id, row["platform"]))
    values = json.loads(secret.reveal())
    if not isinstance(values, dict):
        raise ValueError("not a set of fields")
    return values


async def stored_connector(db, tenant_id: str, connection_id: str) -> Connector:
    """The connector for one stored connection. `db` is the worker role's pool, the only one that may read a credential."""
    row = await _row(db, tenant_id, connection_id)
    try:
        cipher = CredentialCipher()
    except (CryptoError, ValueError):
        raise Unreadable("This server has no usable credential key, so it cannot sync. Nothing was started.") from None
    try:
        started = _open(cipher, tenant_id, connection_id, row)
        connector = build(row["platform"], row["external_account"], started)
    except (CryptoError, ValueError, KeyError, TypeError):
        raise Unreadable("The stored credential of this connection could not be read, so nothing was started.") from None
    connector.built_with = started  # what it began from: only what it renews itself is written back
    connector.keeper = partial(keep_rotated, db, tenant_id, connection_id, connector)
    if getattr(connector, "grant", None) is not None:
        connector.grant.hold = partial(_held, db, tenant_id, connection_id, connector)
    return connector


class Renewing(ConnectorError):
    """Another run has been renewing this connection's access for longer than a renewal takes."""

    retryable = True
    code = "renewal_busy"


class _Held:
    """The stored fields as one renewal found them at the start of its turn, and the way to write the new token."""

    def __init__(self, db, cipher: CredentialCipher, tenant_id: str, connection_id: str, values: dict[str, str]):
        self.values, self.written = values, {}
        self._db, self._cipher, self._ids = db, cipher, (tenant_id, connection_id)

    async def write(self, changed: dict[str, str]) -> None:
        """A person may save or disconnect while the vendor is being asked, since nothing is locked: what they did is newer, and stays."""
        if not self.values.get("refresh_token"):
            return  # a person replaced it with a bare access token, which stays
        tenant_id, connection_id = self._ids
        try:
            row = await _row(self._db, tenant_id, connection_id)
            if row is None or not row["credentials_enc"]:
                return
            now = _open(self._cipher, tenant_id, connection_id, row)
            if now.get("refresh_token") != self.values["refresh_token"]:
                return
            blob = seal(self._cipher, tenant_id, connection_id, row["platform"], {**now, **changed})
            async with self._db.unscoped() as conn:
                written = await conn.fetchval("update platform_connection set credentials_enc = $2 where id = $1::uuid and credentials_enc = $3 returning true",
                                              connection_id, blob, row["credentials_enc"])
        except Exception:  # noqa: BLE001  the run has the new token, and it is written again when the run ends
            log.exception("a renewed token could not be stored at once", extra={"event": "token_keep_failed"})
            return
        if written:
            self.written = dict(changed)


@contextlib.asynccontextmanager
async def _held(db, tenant_id: str, connection_id: str, connector: Connector):
    """One renewal at a time for one connection, across every run and process, from before the token is spent until the new one is stored. No database
    connection is held meanwhile (app/holds.py)."""
    cipher = CredentialCipher()
    try:
        async with holds.turn(db, "platform_connection", tenant_id, connection_id):
            row = await _row(db, tenant_id, connection_id)
            try:
                values = _open(cipher, tenant_id, connection_id, row)
            except (CryptoError, ValueError, KeyError, TypeError):
                values = {}  # disconnected while this run was going: nothing to take up and nothing to write
            held = _Held(db, cipher, tenant_id, connection_id, values)
            # A stored refresh token is what this run goes on from, so only what it renews after this is written back. Where a person has since saved a
            # bare access token there is none, `built_with` stays as it was, and nothing of this run is written over what they saved.
            if values.get("refresh_token"):
                connector.built_with = {**connector.built_with, **{key: values.get(key) for key in ("client_id", "client_secret", "refresh_token")}}
            yield held
    except holds.StillHeld as exc:
        raise Renewing(str(exc)) from None
    if held.written:
        connector.built_with = {**connector.built_with, **held.written}
        log.info("a renewed token was stored", extra={"event": "token_rotated"})


async def keep_rotated(db, tenant_id: str, connection_id: str, connector: object) -> bool:
    """Some platforms give a refresh token that works once. The new one is written over the old, or the next sync cannot sign in. A credential a
    person saved while the run was going is newer than anything the run holds, and stays."""
    started = getattr(connector, "built_with", None)
    changed = {k: v for k, v in getattr(connector, "rotated_credentials", dict)().items() if started is None or started.get(k) != v}
    if not changed:
        return False
    row = await _row(db, tenant_id, connection_id)
    if row is None:
        return False
    cipher = CredentialCipher()
    values = _open(cipher, tenant_id, connection_id, row)
    if all(values.get(key) == value for key, value in changed.items()):
        return False
    if started is not None and any(values.get(key) != started.get(key) for key in changed):
        return False
    blob = seal(cipher, tenant_id, connection_id, row["platform"], {**values, **changed})
    async with db.unscoped() as conn:
        written = await conn.fetchval(
            "update platform_connection set credentials_enc = $2 where id = $1::uuid and credentials_enc = $3 returning true",
            connection_id, blob, row["credentials_enc"],
        )
    if not written:
        return False
    if started is not None:
        connector.built_with = {**started, **changed}
    log.info("a renewed token was stored", extra={"event": "token_rotated"})
    return True
