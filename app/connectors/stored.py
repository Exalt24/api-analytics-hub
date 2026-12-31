"""The step between the registry and a running sync: what a connection stores, the connector it names, and the token it hands back.

One encrypted blob per connection holds every credential field of its platform. A Shopify connection is the older shape (the token only, the shop in
`external_account`), so it is completed from the row here and nowhere else.
"""
from __future__ import annotations

import ipaddress
import json
import logging
import os
import socket
from functools import partial
from urllib.parse import urlparse

from app.connectors.base import Connector
from app.connectors.registry import registry
from app.crypto import CredentialCipher, CryptoError

log = logging.getLogger("hub")

#: Credential fields that name a server this one will call. A tenant types them, so they may not point inside the host's own network.
ADDRESS_FIELDS = frozenset({"base_url", "api_url", "instance_url"})


class Unreadable(RuntimeError):
    """The stored credential cannot be turned back into a connector. The message says why, without any of it."""


class BadCredentials(ValueError):
    """What a person typed cannot be kept. The message is for them and carries no secret."""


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
    values = {key: str(typed.get(key, "")).strip() for key in known}
    missing = [f.label for f in spec.credential_fields if not values[f.key] and not f.optional]
    if missing:
        raise BadCredentials("Give %s." % ", ".join(missing))
    for key in ADDRESS_FIELDS & set(values):
        check_address(values[key])
    return {key: value for key, value in values.items() if value}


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
    return connector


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
