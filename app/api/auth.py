"""Authentication and role-based access control.

TWO SEPARATE QUESTIONS, kept separate on purpose. Authentication answers "which
tenant is this", and it is the answer that gets pushed into the database session so
row level security can filter. Authorization answers "may this role do this", and
it lives in the route layer. Conflating them is how a viewer ends up able to POST a
sync because the code only ever checked that the token was valid.

THE TENANT IS NEVER TAKEN FROM THE REQUEST. Not from a header, not from a query
parameter, not from a JSON body. It comes from the credential and nowhere else,
because a tenant id the caller can type is not a boundary. That is exactly the
"even if someone manually modifies an API request" case, and the only reason the
database-level policy holds is that this layer refuses to be told who to be.

API KEYS ARE STORED HASHED. A leaked database dump should not yield working keys,
so the table holds SHA-256 of the key and lookup is by hash. Comparison uses
compare_digest even though the lookup is by index, because the habit is what
survives a later refactor that turns it into a scan.
"""
from __future__ import annotations

import hashlib
import hmac
import secrets
from dataclasses import dataclass
from enum import Enum

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app import access_rules


class Role(str, Enum):
    """Ordered least to most capable. Comparison is explicit, never by value."""

    VIEWER = "viewer"
    OPERATOR = "operator"
    ADMIN = "admin"
    #: A write only key for the browser SDK (app/api/events.py). It sits in page source, so it may add events to its own tenant and nothing else.
    COLLECTOR = "collector"


#: What each role may do. A dict rather than inequality checks on an ordered enum,
#: because "operator is above viewer" stops being obviously true the moment a role
#: is added that is not on the same line, and a silent misordering grants power.
PERMISSIONS: dict[Role, frozenset[str]] = {
    Role.VIEWER: frozenset({"read:kpis", "read:runs", "read:report", "read:esign", "sign:esign", "read:jobs"}),
    Role.OPERATOR: frozenset({"read:kpis", "read:runs", "read:report", "write:sync", "write:report", "read:esign", "sign:esign", "write:esign", "read:jobs", "write:jobs"}),
    Role.ADMIN: frozenset({"read:kpis", "read:runs", "read:report", "write:sync", "write:report",
                           "write:connections", "read:credentials", "read:esign", "sign:esign", "write:esign", "read:jobs", "write:jobs"}),
    Role.COLLECTOR: frozenset(),
}


#: Inventory planning (app/api/inventory.py): every role reads the orders and the plan workbook; an operator or admin makes, moves and receives orders. Added here, after the table above,
#: so the lines of that table other code and checks point at stay as they were.
_INVENTORY: dict[Role, frozenset[str]] = {
    Role.VIEWER: frozenset({"read:inventory"}),
    Role.OPERATOR: frozenset({"read:inventory", "write:inventory"}),
    Role.ADMIN: frozenset({"read:inventory", "write:inventory"}),
    Role.COLLECTOR: frozenset(),
}
PERMISSIONS = {role: granted | _INVENTORY[role] for role, granted in PERMISSIONS.items()}


#: First party event tracking (app/api/events.py): the SDK key only sends events; people with a login read the reports; operators and admins may also send from a server.
_EVENTS: dict[Role, frozenset[str]] = {
    Role.VIEWER: frozenset({"read:events"}),
    Role.OPERATOR: frozenset({"read:events", "write:events"}),
    Role.ADMIN: frozenset({"read:events", "write:events"}),
    Role.COLLECTOR: frozenset({"write:events"}),
}
PERMISSIONS = {role: granted | _EVENTS[role] for role, granted in PERMISSIONS.items()}


#: Texting and social posts (app/api/sms.py, social.py): every person reads them; sending is write:sync and connecting is write:connections.
PERMISSIONS = {role: granted | frozenset({"read:sms", "read:social"}) if role is not Role.COLLECTOR else granted for role, granted in PERMISSIONS.items()}
#: The flows that act (app/api/automations.py): every role reads them; an operator or admin runs them and answers comments; only an admin writes to the ad account.
_WORK: dict[Role, frozenset[str]] = {
    Role.VIEWER: frozenset({"read:work"}),
    Role.OPERATOR: frozenset({"read:work", "write:work"}),
    Role.ADMIN: frozenset({"read:work", "write:work", "write:ads"}),
    Role.COLLECTOR: frozenset(),
}
PERMISSIONS = {role: granted | _WORK[role] for role, granted in PERMISSIONS.items()}


#: The account's own keys (app/api/access.py): only an admin makes and revokes them.
PERMISSIONS = {role: granted | frozenset({"write:keys"}) if role is Role.ADMIN else granted for role, granted in PERMISSIONS.items()}


@dataclass(frozen=True)
class Principal:
    tenant_id: str
    role: Role
    key_id: str
    #: This key's own limits (app/access_rules.py). None and True are no limit.
    stops_on: str | None = None
    downloads: bool = True
    reports_from: str | None = None
    #: The time zone `stops_on` was chosen in; None is UTC.
    stops_zone: str | None = None

    def may(self, permission: str) -> bool:
        return permission in PERMISSIONS[self.role]


def hash_key(raw: str) -> str:
    """SHA-256 hex of an API key. No salt on purpose: keys are high-entropy random
    strings, so a rainbow table is not a threat, and a deterministic hash is what
    lets the lookup be an index hit rather than a scan of every row."""
    return hashlib.sha256(raw.encode()).hexdigest()


def generate_key() -> str:
    """A new API key. 32 bytes of urandom, prefixed so it is greppable in a leak
    report and recognisable in a support ticket."""
    return "aah_" + secrets.token_urlsafe(32)


bearer = HTTPBearer(auto_error=False)


class Authenticator:
    """Resolves a bearer token to a Principal, against the database."""

    def __init__(self, db):
        self._db = db

    async def resolve(self, raw_key: str) -> Principal:
        digest = hash_key(raw_key)
        async with self._db.unscoped() as conn:
            row = await conn.fetchrow(
                """
                select id, tenant_id, role, revoked_at,
                       to_jsonb(api_key) ->> 'stops_on' as stops_on,
                       coalesce((to_jsonb(api_key) ->> 'downloads')::boolean, true) as downloads,
                       to_jsonb(api_key) ->> 'reports_from' as reports_from,
                       to_jsonb(api_key) ->> 'stops_zone' as stops_zone
                  from api_key
                 where key_hash = $1
                """,
                digest,
            )
        if row is None or not hmac.compare_digest(hash_key(raw_key), digest):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid credentials"
            )
        if row["revoked_at"] is not None:
            # Distinct from "invalid" in the log, identical to the caller. A
            # revoked key is a security event worth seeing; telling the holder
            # which of the two it was helps nobody but them.
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid credentials"
            )
        try:
            role = Role(row["role"])
        except ValueError:
            # An unknown role must fail closed. Defaulting to viewer would be the
            # tempting choice and it silently grants access after a typo in a
            # migration.
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN, detail="unknown role"
            )
        principal = Principal(str(row["tenant_id"]), role, str(row["id"]), row["stops_on"], row["downloads"], row["reports_from"], row["stops_zone"])
        if not access_rules.check(principal, access_rules.USE).allowed:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid credentials"
            )
        # to the minute, so that a busy page does not write on every request
        async with self._db.unscoped() as conn:
            await conn.execute("update api_key set last_used_at = now() where id = $1 and (last_used_at is null or last_used_at < now() - interval '1 minute')", row["id"])
        return principal


async def current_principal(
    request: Request,
    creds: HTTPAuthorizationCredentials | None = Depends(bearer),
) -> Principal:
    if creds is None or not creds.credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="missing bearer token"
        )
    auth: Authenticator = request.app.state.authenticator
    principal = await auth.resolve(creds.credentials)
    request.state.tenant_id = principal.tenant_id      # read by the request log line; an opaque uuid, never the token
    return principal


def requires(permission: str):
    """Route dependency enforcing one permission.

    Written as a factory so the permission appears in the route signature and is
    visible when reading the endpoint, rather than being buried in the body where
    a later edit can drop it without the diff looking dangerous.
    """

    async def guard(principal: Principal = Depends(current_principal)) -> Principal:
        if not principal.may(permission):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="role %s may not %s" % (principal.role.value, permission),
            )
        return principal

    return guard
