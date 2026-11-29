# LIFESPAN: permanent (the stand-in Microsoft Graph server the PowerShell module's onboarding and offboarding tests talk to)
"""A stand-in Microsoft Graph server on 127.0.0.1 for user lifecycle work, written from the pages saved in docs/vendor-contract/graph-users/.

What the pages give, and this server does (every route is under `/v1.0`, every call needs `Authorization: Bearer <token>`):
  * `POST /users` (create a user): accountEnabled, displayName, mailNickname, passwordProfile and userPrincipalName are required, the UPN's domain must be one of the tenant's verified domains,
    201 with the user, and only the default properties in the answer (the page's sample shows exactly those).
  * `GET /users/{id | userPrincipalName}` and `GET /users`: only the default property set (businessPhones, displayName, givenName, id, jobTitle, mail, mobilePhone, officeLocation,
    preferredLanguage, surname, userPrincipalName) unless `$select` names more; accountEnabled, assignedLicenses, licenseAssignmentStates, usageLocation and signInSessionsValidFromDateTime
    "require $select to retrieve". 404 for a user that does not exist. The list pages with `@odata.nextLink`, its default page is 100 and its largest `$top` 999, and `$skip` is not supported.
  * `PATCH /users/{id}`: 204 with no body. accountEnabled needs the combination User.EnableDisableAccount.All and User.Read.All (or a higher permission).
  * `POST /users/{id}/assignLicense` with `addLicenses` and a REQUIRED `removeLicenses` (which may be empty): 200 with the user. assignedLicenses lists directly assigned AND group inherited licences
    ("this property doesn't differentiate"), licenseAssignmentStates tells them apart.
  * `POST /users/{id}/revokeSignInSessions`: resets signInSessionsValidFromDateTime to the current time; the page's example is 200 with `{"value": true}`.
  * `POST /groups/{id}/members/$ref` (204; 400 when the object is already a member) and `DELETE /groups/{id}/members/{id}/$ref` (204; a group with dynamic membership cannot lose a member).
  * `PUT /users/{id}/manager/$ref` (204) and `GET /users/{id}/manager`.
  * `GET /users/{id}/memberOf` and `/memberOf/microsoft.graph.group` (a collection of directoryObjects, groups carrying groupTypes), `GET /users/{id}/licenseDetails`, `GET /subscribedSkus`
    (skuId, skuPartNumber, appliesTo, capabilityStatus, consumedUnits, prepaidUnits.enabled) and `GET /users/{id}/mailboxSettings`.
  * 429 with `Retry-After` in seconds as a scripted fault (`server.faults.append(Fault(429, ..., {"Retry-After": "2"}))`).

What it INVENTS, because the pages are silent (listed in docs/vendor-contract/graph-users/README.md): every error body and the status of every refusal that is not named above (400 for a
bad body, a duplicate UPN, an unknown SKU, a user with no usageLocation, no free unit, removing a licence the user does not hold, a dynamic group; 403 for a missing permission; 404 for an
unknown group or a non member); that a group's licences reach its members at once (the group page says processing is asynchronous: QueuedForProcessing, ProcessingInProgress,
ProcessingComplete); that a mailbox exists once the user holds a licence marked `grantsMailbox` (and appears only after `mailbox_delay` reads); the form of the skip token (an offset,
base64); and the order of rows (insertion). Real Graph may differ on every one of these. The server is a test double: it implements no `$filter`, no `$expand`, no batch, no token endpoint.
"""
from __future__ import annotations

import base64
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlencode

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.connectors.fake_http import Answer, FakeHTTP, Seen  # noqa: E402

DEFAULT_PROPS = ("id", "businessPhones", "displayName", "givenName", "jobTitle", "mail", "mobilePhone", "officeLocation", "preferredLanguage", "surname", "userPrincipalName")
SELECTABLE_EXTRA = ("accountEnabled", "assignedLicenses", "licenseAssignmentStates", "usageLocation", "signInSessionsValidFromDateTime", "department", "mailNickname")

READ_USER = {"User.Read.All", "Directory.Read.All", "User.ReadWrite.All", "Directory.ReadWrite.All"}
READ_SKU = {"LicenseAssignment.Read.All", "Directory.Read.All", "Directory.ReadWrite.All", "Organization.Read.All"}
READ_MEMBEROF = {"Directory.Read.All", "Directory.ReadWrite.All", "GroupMember.Read.All"}
CREATE_USER = {"User.Create", "User.ReadWrite.All", "Directory.ReadWrite.All"}
PATCH_USER = {"User.ReadWrite.All", "Directory.ReadWrite.All"}
ASSIGN_LICENSE = {"LicenseAssignment.ReadWrite.All", "User.ReadWrite.All", "Directory.ReadWrite.All"}
REVOKE = {"User.RevokeSessions.All", "User.ReadWrite.All", "Directory.ReadWrite.All"}
GROUP_MEMBER_WRITE = {"GroupMember.ReadWrite.All", "Group.ReadWrite.All", "Directory.ReadWrite.All"}
MANAGER_WRITE = {"User.ReadWrite.All", "Directory.ReadWrite.All"}
MAILBOX_READ = {"MailboxSettings.Read", "MailboxSettings.ReadWrite"}
ALL_PERMISSIONS = frozenset(READ_USER | READ_SKU | READ_MEMBEROF | CREATE_USER | PATCH_USER | ASSIGN_LICENSE | REVOKE | GROUP_MEMBER_WRITE | MANAGER_WRITE | MAILBOX_READ
                            | {"User.EnableDisableAccount.All"})


def _err(status: int, code: str, message: str) -> Answer:
    return status, {}, {"error": {"code": code, "message": message}}


class GraphTenant:
    def __init__(self, token: str, domains: list[str], permissions: set[str] | None, mailbox_delay: int = 0):
        self.token = token
        self.domains = [d.lower() for d in domains]
        self.permissions = set(ALL_PERMISSIONS if permissions is None else permissions)
        self.mailbox_delay = mailbox_delay
        self.users: dict[str, dict[str, Any]] = {}
        self.groups: dict[str, dict[str, Any]] = {}
        self.skus: dict[str, dict[str, Any]] = {}
        self.mailbox_reads: dict[str, int] = {}
        self.writes: list[tuple[str, str, Any]] = []
        #: Group ids whose "add member" is answered 204 and then does not take effect (the pages say a new group can lag): the knob that proves a completion report trusts a read back, not an answer.
        self.lossy_groups: set[str] = set()
        #: Answer a revokeSignInSessions 200 without moving signInSessionsValidFromDateTime (the page says tokens are revoked "after a small delay of a few minutes"): proves the report reads the time back.
        self.lossy_revoke = False

    # ------------------------------------------------------------------ derived

    def find_user(self, key: str) -> dict[str, Any] | None:
        key = unquote(key)
        if key in self.users:
            return self.users[key]
        lowered = key.lower()
        return next((u for u in self.users.values() if u["userPrincipalName"].lower() == lowered), None)

    def inherited(self, uid: str) -> dict[str, str]:
        """sku id -> the group id it comes from (the first group, in insertion order, that carries it)."""
        out: dict[str, str] = {}
        for gid, group in self.groups.items():
            if uid in group["members"]:
                for sku in group["licenses"]:
                    out.setdefault(sku, gid)
        return out

    def effective_skus(self, user: dict[str, Any]) -> list[str]:
        direct = list(user["licenses"])
        return direct + [s for s in self.inherited(user["id"]) if s not in direct]

    def consumed(self, sku_id: str) -> int:
        return sum(1 for u in self.users.values() if sku_id in self.effective_skus(u))

    def present(self, user: dict[str, Any], select: list[str] | None) -> dict[str, Any]:
        full: dict[str, Any] = {k: user.get(k) for k in DEFAULT_PROPS}
        full["businessPhones"] = []
        full["mail"] = user.get("mail") or user["userPrincipalName"]
        full["accountEnabled"] = user["accountEnabled"]
        full["usageLocation"] = user.get("usageLocation")
        full["department"] = user.get("department")
        full["mailNickname"] = user.get("mailNickname")
        full["signInSessionsValidFromDateTime"] = user.get("signInSessionsValidFromDateTime")
        direct = user["licenses"]
        full["assignedLicenses"] = [{"disabledPlans": list(direct[s]), "skuId": s} for s in direct] + [{"disabledPlans": [], "skuId": s} for s in self.effective_skus(user) if s not in direct]
        states = [{"skuId": s, "assignedByGroup": None, "state": "Active", "error": "None"} for s in direct]
        inherited = self.inherited(user["id"])
        states += [{"skuId": s, "assignedByGroup": g, "state": "Active", "error": "None"} for s, g in inherited.items()]
        full["licenseAssignmentStates"] = states
        if select is None:
            return {k: full[k] for k in DEFAULT_PROPS}
        wanted = ["id"] + [s for s in select if s != "id"]
        return {k: full[k] for k in wanted}

    # ------------------------------------------------------------------ seeding and reading, for the control server and the tests

    def seed(self, spec: dict[str, Any]) -> None:
        self.lossy_groups |= set(spec.get("lossyGroups", []))
        self.lossy_revoke = bool(spec.get("lossyRevoke", self.lossy_revoke))
        for s in spec.get("skus", []):
            self.skus[s["skuId"]] = {"skuId": s["skuId"], "skuPartNumber": s["partNumber"], "enabled": int(s.get("enabled", 10)), "appliesTo": s.get("appliesTo", "User"),
                                     "capabilityStatus": s.get("capabilityStatus", "Enabled"), "grantsMailbox": bool(s.get("grantsMailbox", False))}
        for g in spec.get("groups", []):
            self.groups[g["id"]] = {"id": g["id"], "displayName": g.get("name", g["id"]), "dynamic": bool(g.get("dynamic", False)), "licenses": list(g.get("licenses", [])), "members": set(g.get("members", []))}
        for u in spec.get("users", []):
            upn = u["upn"]
            self.users[u["id"]] = {"id": u["id"], "userPrincipalName": upn, "displayName": u.get("displayName", upn.split("@")[0]), "accountEnabled": bool(u.get("enabled", True)),
                                   "usageLocation": u.get("usageLocation"), "licenses": {x["skuId"]: list(x.get("disabledPlans", [])) for x in u.get("licenses", [])},
                                   "manager": u.get("manager"), "signInSessionsValidFromDateTime": u.get("sessionsValidFrom", "2026-01-01T00:00:00Z"), "mailNickname": upn.split("@")[0],
                                   "givenName": None, "surname": None, "jobTitle": u.get("jobTitle")}

    def state(self) -> dict[str, Any]:
        return {
            "users": {uid: {"upn": u["userPrincipalName"], "enabled": u["accountEnabled"], "usageLocation": u.get("usageLocation"), "direct": {k: list(v) for k, v in sorted(u["licenses"].items())},
                            "effective": sorted(self.effective_skus(u)), "manager": u.get("manager"), "sessionsValidFrom": u.get("signInSessionsValidFromDateTime"),
                            "groups": sorted(g for g, gr in self.groups.items() if uid in gr["members"]), "displayName": u["displayName"]} for uid, u in self.users.items()},
            "skus": {s: {"consumed": self.consumed(s), "enabled": v["enabled"]} for s, v in self.skus.items()},
            "writes": [{"method": m, "route": r, "body": b} for m, r, b in self.writes],
        }


class FakeGraphUsers(FakeHTTP):
    def __init__(self, *, default_page: int = 100):
        super().__init__()
        self.default_page = default_page
        self.tenants: dict[str, GraphTenant] = {}
        self._tick = 0
        #: A URL for `@odata.nextLink` to name instead of the real one (the test that the token never leaves).
        self.next_override: str | None = None
        #: Every page after the first repeats the first page's link (a cursor that loops).
        self.loop_back = False

    def add_tenant(self, token: str, *, domains: list[str] | None = None, permissions: set[str] | None = None, mailbox_delay: int = 0) -> GraphTenant:
        tenant = GraphTenant(token, domains or ["acme.example"], permissions, mailbox_delay)
        self.tenants[token] = tenant
        return tenant

    def now(self) -> str:
        self._tick += 1
        return (datetime(2026, 11, 29, 12, 0, 0, tzinfo=timezone.utc) + timedelta(seconds=self._tick)).strftime("%Y-%m-%dT%H:%M:%SZ")

    # ------------------------------------------------------------------ routing

    def answer(self, seen: Seen) -> Answer:
        auth = seen.headers.get("authorization", "")
        tenant = self.tenants.get(auth[7:]) if auth.startswith("Bearer ") else None
        if tenant is None:
            return _err(401, "InvalidAuthenticationToken", "token not accepted")
        if not seen.path.startswith("/v1.0/"):
            return _err(404, "ResourceNotFound", "no such resource")
        route = seen.path[len("/v1.0"):]
        parts = [p for p in route.strip("/").split("/")]
        try:
            return self._route(tenant, seen, parts)
        except KeyError:
            return _err(400, "BadRequest", "the body is missing a required property")

    def _need(self, tenant: GraphTenant, accepted: set[str], *, also: set[str] | None = None) -> Answer | None:
        have = tenant.permissions
        if have & accepted or (also is not None and also <= have):
            return None
        return _err(403, "Authorization_RequestDenied", "insufficient privileges")

    def _body(self, seen: Seen) -> Any:
        try:
            return json.loads(seen.body.decode("utf-8")) if seen.body else None
        except ValueError:
            return None

    def _route(self, t: GraphTenant, seen: Seen, parts: list[str]) -> Answer:
        m = seen.method
        if parts == ["subscribedSkus"] and m == "GET":
            return self._need(t, READ_SKU) or (200, {}, {"value": [self._sku(t, s) for s in t.skus.values()]})
        if parts == ["users"] and m == "GET":
            return self._need(t, READ_USER) or self._list_users(t, seen)
        if parts == ["users"] and m == "POST":
            return self._need(t, CREATE_USER) or self._create_user(t, self._body(seen))
        if len(parts) >= 2 and parts[0] == "users":
            return self._user_route(t, seen, parts)
        if len(parts) >= 3 and parts[0] == "groups" and parts[2] == "members":
            return self._group_members(t, seen, parts)
        return _err(404, "ResourceNotFound", "no such resource")

    def _sku(self, t: GraphTenant, s: dict[str, Any]) -> dict[str, Any]:
        return {"id": "tenant_" + s["skuId"], "skuId": s["skuId"], "skuPartNumber": s["skuPartNumber"], "appliesTo": s["appliesTo"], "capabilityStatus": s["capabilityStatus"],
                "consumedUnits": t.consumed(s["skuId"]), "prepaidUnits": {"enabled": s["enabled"], "lockedOut": 0, "suspended": 0, "warning": 0}, "servicePlans": []}

    # ------------------------------------------------------------------ users

    def _select(self, seen: Seen) -> list[str] | Answer | None:
        if "$select" not in seen.query:
            return None
        names = [n.strip() for n in seen.query["$select"].split(",") if n.strip()]
        for n in names:
            if n not in DEFAULT_PROPS and n not in SELECTABLE_EXTRA:
                return _err(400, "Request_BadRequest", "property %s is not known to this stand-in" % n)
        return names

    def _list_users(self, t: GraphTenant, seen: Seen) -> Answer:
        if "$skip" in seen.query:
            return _err(400, "Request_UnsupportedQuery", "$skip is not supported")
        select = self._select(seen)
        if isinstance(select, tuple):
            return select
        size = self.default_page          # 100 unless a test lowers it: the page names 100 as the default
        if "$top" in seen.query:
            try:
                size = int(seen.query["$top"])
            except ValueError:
                size = -1
            if not 1 <= size <= 999:
                return _err(400, "Request_BadRequest", "$top must be 1 to 999")
        rows = list(t.users.values())
        return self._page(seen, rows, size, lambda u: t.present(u, select), {"$select": seen.query["$select"]} if "$select" in seen.query else {})

    def _page(self, seen: Seen, rows: list[Any], size: int, shape, keep: dict[str, str]) -> Answer:
        offset = 0
        if "$skiptoken" in seen.query:
            try:
                offset = int(base64.urlsafe_b64decode(seen.query["$skiptoken"].encode()).decode().split(":")[1])
            except Exception:
                return _err(400, "Request_BadRequest", "bad skip token")
        chunk = rows[offset: offset + size]
        body: dict[str, Any] = {"value": [shape(r) for r in chunk]}
        more = offset + size < len(rows)
        if more or (self.loop_back and offset):
            at = offset + size if more else 0
            token = base64.urlsafe_b64encode(("o:%d" % at).encode()).decode()
            qs = urlencode({**keep, "$skiptoken": token})
            body["@odata.nextLink"] = self.next_override or "%s%s?%s" % (self.url, seen.path, qs)
        return 200, {}, body

    def _create_user(self, t: GraphTenant, body: Any) -> Answer:
        if not isinstance(body, dict):
            return _err(400, "Request_BadRequest", "a user is an object")
        for key in ("accountEnabled", "displayName", "mailNickname", "passwordProfile", "userPrincipalName"):
            if key not in body:
                return _err(400, "Request_BadRequest", "%s is required" % key)
        upn, profile = body["userPrincipalName"], body["passwordProfile"]
        if (not isinstance(body["accountEnabled"], bool) or not isinstance(body["displayName"], str) or not body["displayName"].strip() or not isinstance(upn, str) or "@" not in upn
                or not isinstance(profile, dict) or not isinstance(profile.get("password"), str) or not profile["password"]):
            return _err(400, "Request_BadRequest", "a property has the wrong type")
        if upn.rsplit("@", 1)[1].lower() not in t.domains:
            return _err(400, "Request_BadRequest", "the domain of the user principal name is not verified in this tenant")
        if t.find_user(upn) is not None:
            return _err(400, "Request_BadRequest", "another object with the same userPrincipalName already exists")
        location = body.get("usageLocation")
        if location is not None and (not isinstance(location, str) or len(location) != 2 or not location.isalpha()):
            return _err(400, "Request_BadRequest", "usageLocation is a two letter country code")
        uid = "00000000-0000-4000-8000-%012d" % (len(t.users) + 1000)
        t.users[uid] = {"id": uid, "userPrincipalName": upn, "displayName": body["displayName"], "accountEnabled": body["accountEnabled"], "usageLocation": location.upper() if location else None,
                        "licenses": {}, "manager": None, "signInSessionsValidFromDateTime": self.now(), "mailNickname": body["mailNickname"], "givenName": None, "surname": None, "jobTitle": None}
        t.writes.append(("POST", "/users", {k: v for k, v in body.items() if k != "passwordProfile"}))
        return 201, {}, {"@odata.context": "https://graph.microsoft.com/v1.0/$metadata#users/$entity", **t.present(t.users[uid], None)}

    def _user_route(self, t: GraphTenant, seen: Seen, parts: list[str]) -> Answer:
        m = seen.method
        user = t.find_user(parts[1])
        if user is None:
            return _err(404, "Request_ResourceNotFound", "the user does not exist")
        tail = "/".join(parts[2:])
        if not tail and m == "GET":
            select = self._select(seen)
            if isinstance(select, tuple):
                return select
            return self._need(t, READ_USER) or (200, {}, t.present(user, select))
        if not tail and m == "PATCH":
            return self._patch_user(t, user, self._body(seen))
        if tail == "assignLicense" and m == "POST":
            return self._need(t, ASSIGN_LICENSE) or self._assign_license(t, user, self._body(seen))
        if tail == "revokeSignInSessions" and m == "POST":
            denied = self._need(t, REVOKE)
            if denied:
                return denied
            if not t.lossy_revoke:
                user["signInSessionsValidFromDateTime"] = self.now()
            t.writes.append(("POST", "/users/%s/revokeSignInSessions" % user["id"], None))
            return 200, {}, {"@odata.context": "https://graph.microsoft.com/v1.0/$metadata#Edm.Boolean", "value": True}
        if tail in ("memberOf", "memberOf/microsoft.graph.group") and m == "GET":
            return self._need(t, READ_MEMBEROF) or self._member_of(t, user, seen, cast=tail.endswith("group"))
        if tail == "licenseDetails" and m == "GET":
            denied = self._need(t, READ_SKU | READ_USER)
            if denied:
                return denied
            return 200, {}, {"value": [{"id": "ld_" + s, "skuId": s, "skuPartNumber": t.skus[s]["skuPartNumber"], "servicePlans": []} for s in t.effective_skus(user) if s in t.skus]}
        if tail == "manager" and m == "GET":
            denied = self._need(t, READ_USER)
            if denied:
                return denied
            boss = t.users.get(user["manager"]) if user.get("manager") else None
            if boss is None:
                return _err(404, "Request_ResourceNotFound", "the user has no manager")
            return 200, {}, {"@odata.type": "#microsoft.graph.user", **t.present(boss, None)}
        if tail == "manager/$ref" and m == "PUT":
            denied = self._need(t, MANAGER_WRITE)
            if denied:
                return denied
            body = self._body(seen)
            ref = body.get("@odata.id") if isinstance(body, dict) else None
            boss = t.find_user(ref.rsplit("/", 1)[1]) if isinstance(ref, str) and "/" in ref else None
            if boss is None or boss["id"] == user["id"]:
                return _err(400, "Request_BadRequest", "the manager reference does not name another user")
            user["manager"] = boss["id"]
            t.writes.append(("PUT", "/users/%s/manager/$ref" % user["id"], body))
            return 204, {}, b""
        if tail == "mailboxSettings" and m == "GET":
            denied = self._need(t, MAILBOX_READ)
            if denied:
                return denied
            has = any(t.skus.get(s, {}).get("grantsMailbox") for s in t.effective_skus(user))
            reads = t.mailbox_reads.get(user["id"], 0)
            t.mailbox_reads[user["id"]] = reads + 1
            if not has or reads < t.mailbox_delay:
                return _err(404, "ResourceNotFound", "no mailbox is available for this user yet")
            return 200, {}, {"@odata.context": "https://graph.microsoft.com/v1.0/$metadata#Me/mailboxSettings", "timeZone": "UTC", "language": {"locale": "en-US"}}
        return _err(404, "ResourceNotFound", "no such resource")

    def _patch_user(self, t: GraphTenant, user: dict[str, Any], body: Any) -> Answer:
        if not isinstance(body, dict) or not body:
            return _err(400, "Request_BadRequest", "a patch is a non empty object")
        allowed = {"accountEnabled", "usageLocation", "displayName", "department", "jobTitle"}
        if set(body) - allowed:
            return _err(400, "Request_BadRequest", "a property is not patchable in this stand-in")
        if "accountEnabled" in body:
            if not isinstance(body["accountEnabled"], bool):
                return _err(400, "Request_BadRequest", "accountEnabled is true or false")
            denied = self._need(t, PATCH_USER, also={"User.EnableDisableAccount.All", "User.Read.All"})
            if denied:
                return denied
        elif (denied := self._need(t, PATCH_USER)):
            return denied
        loc = body.get("usageLocation")
        if "usageLocation" in body and (not isinstance(loc, str) or len(loc) != 2 or not loc.isalpha()):
            return _err(400, "Request_BadRequest", "usageLocation is a two letter country code")
        for key, value in body.items():
            user[key] = value.upper() if key == "usageLocation" else value
        t.writes.append(("PATCH", "/users/%s" % user["id"], body))
        return 204, {}, b""

    def _assign_license(self, t: GraphTenant, user: dict[str, Any], body: Any) -> Answer:
        if not isinstance(body, dict) or not isinstance(body.get("removeLicenses"), list) or not isinstance(body.get("addLicenses", []), list):
            return _err(400, "Request_BadRequest", "removeLicenses is required and may be empty")
        adds = body.get("addLicenses", [])
        removes = body["removeLicenses"]
        direct = dict(user["licenses"])
        for sku in removes:
            if sku not in direct:
                return _err(400, "Request_BadRequest", "the user does not hold %s directly" % sku)
            del direct[sku]
        needed: list[str] = []
        for add in adds:
            sku = add.get("skuId") if isinstance(add, dict) else None
            if sku not in t.skus or t.skus[sku]["appliesTo"] != "User":
                return _err(400, "Request_BadRequest", "unknown or unassignable skuId")
            if not user.get("usageLocation"):
                return _err(400, "Request_BadRequest", "the user has no usageLocation")
            if sku in direct or sku in removes:
                return _err(400, "Request_BadRequest", "the licence is already assigned or listed twice")
            direct[sku] = list(add.get("disabledPlans", []))
            if sku not in t.effective_skus(user):
                needed.append(sku)
        for sku in needed:
            if t.consumed(sku) + 1 > t.skus[sku]["enabled"]:
                return _err(400, "Request_BadRequest", "no free unit of %s" % sku)
        user["licenses"] = direct
        t.writes.append(("POST", "/users/%s/assignLicense" % user["id"], body))
        return 200, {}, t.present(user, ["accountEnabled", "assignedLicenses"])

    def _member_of(self, t: GraphTenant, user: dict[str, Any], seen: Seen, *, cast: bool) -> Answer:
        select = None
        if "$select" in seen.query:
            select = [n.strip() for n in seen.query["$select"].split(",") if n.strip()]
        rows = [g for g in t.groups.values() if user["id"] in g["members"]]

        def shape(g: dict[str, Any]) -> dict[str, Any]:
            full = {"@odata.type": "#microsoft.graph.group", "id": g["id"], "displayName": g["displayName"], "groupTypes": ["DynamicMembership"] if g["dynamic"] else [], "securityEnabled": True,
                    "mailEnabled": False}
            if select is None:
                return full
            return {"@odata.type": full["@odata.type"], **{k: full[k] for k in select if k in full}}

        keep = {"$select": seen.query["$select"]} if "$select" in seen.query else {}
        return self._page(seen, rows, self.default_page, shape, keep)

    # ------------------------------------------------------------------ group membership

    def _group_members(self, t: GraphTenant, seen: Seen, parts: list[str]) -> Answer:
        group = t.groups.get(parts[1])
        if group is None:
            return _err(404, "Request_ResourceNotFound", "the group does not exist")
        denied = self._need(t, GROUP_MEMBER_WRITE)
        if denied:
            return denied
        if seen.method == "POST" and parts[2:] == ["members", "$ref"]:
            body = self._body(seen)
            ref = body.get("@odata.id") if isinstance(body, dict) else None
            user = t.users.get(ref.rsplit("/", 1)[1]) if isinstance(ref, str) and "/" in ref else None
            if user is None:
                return _err(400, "Request_BadRequest", "the reference does not name a member this stand-in knows")
            if group["dynamic"]:
                return _err(400, "Request_BadRequest", "a group with dynamic membership takes no manual members")
            if user["id"] in group["members"]:
                return _err(400, "Request_BadRequest", "one or more added object references already exist")
            if group["id"] not in t.lossy_groups:
                group["members"].add(user["id"])
            t.writes.append(("POST", "/groups/%s/members/$ref" % group["id"], body))
            return 204, {}, b""
        if seen.method == "DELETE" and len(parts) == 5 and parts[2] == "members" and parts[4] == "$ref":
            if group["dynamic"]:
                return _err(400, "Request_BadRequest", "a member cannot be removed from a group with dynamic membership")
            if parts[3] not in group["members"]:
                return _err(404, "Request_ResourceNotFound", "the object is not a member of the group")
            group["members"].discard(parts[3])
            t.writes.append(("DELETE", "/groups/%s/members/%s/$ref" % (group["id"], parts[3]), None))
            return 204, {}, b""
        return _err(404, "ResourceNotFound", "no such resource")

