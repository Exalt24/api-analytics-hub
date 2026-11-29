# LIFESPAN: permanent (the stand-in Microsoft Graph server the policy baseline tests read from)
"""A stand-in Microsoft Graph server on 127.0.0.1 for the policy baseline, written from the pages saved in docs/vendor-contract/graph-policy/.

What the pages give, and this server does:
  * `GET /v1.0/identity/conditionalAccess/policies` (permission Policy.Read.All) answering `{"@odata.context": ..., "value": [...]}`; `$top` is accepted on this one (the page lists it).
  * `GET /v1.0/identity/conditionalAccess/policies/{id}`.
  * `GET /v1.0/deviceManagement/deviceCompliancePolicies` (permission DeviceManagementConfiguration.Read.All) and `/{id}`, answering `{"value": [...]}`; no query parameter (the page lists none).
  * `@odata.nextLink`, an absolute URL, present while more remain and absent on the last page; a page of zero rows may carry a link (`empty_pages` makes it do that).
  * 429 with `Retry-After` as a number of seconds (a scripted fault: `server.faults.append(Fault(429, ..., {"Retry-After": "10"}))`).
  * `Authorization: Bearer <token>` on every call.

For the Defender for Endpoint checks, from the pages saved under docs/vendor-contract/graph-policy/ (settings-catalog-*.txt, intune-*-configuration*.txt):
  * `GET /v1.0/deviceManagement/deviceConfigurations` and `/{id}` (device configuration profiles, permission DeviceManagementConfiguration.Read.All).
  * `GET /v1.0/deviceManagement/configurationPolicies` and `/{id}` (the settings catalog: permission DeviceManagementConfiguration.Read.All or DeviceManagementEndpointSecurity.Read.All) and
    `GET .../configurationPolicies/{id}/settings` (DeviceManagementConfiguration.Read.All), answering rows of `{"id", "settingInstance": {...}}`.

What it INVENTS, because the pages are silent (listed in docs/vendor-contract/graph-policy/README.md): the default page size (`default_page`), the form of the skip token (an offset, base64), the order of rows
(insertion), the 401 and 403 and 404 bodies and that a missing permission is a 403, what a `$top` outside 1 to 999 does (400), and that a tenant with no Intune licence answers 403. For the Defender routes it also
invents that a tenant may not answer the settings catalog on v1.0 at all (`catalog_available=False` makes both settings catalog routes a 404: the pages carry the Intune /beta notice and do not say), and
that a settings call for an unknown policy is a 404. Real Graph may differ on every
one of these. The server is a test double: it implements no filter, no `$select`, no OAuth token endpoint.
"""
from __future__ import annotations

import base64
import json
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlencode

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.connectors.fake_http import Answer, FakeHTTP, Seen  # noqa: E402

CA_PERMISSION = "Policy.Read.All"
INTUNE_PERMISSION = "DeviceManagementConfiguration.Read.All"
ENDPOINT_PERMISSION = "DeviceManagementEndpointSecurity.Read.All"


@dataclass
class Tenant:
    token: str
    ca: list[dict[str, Any]] = field(default_factory=list)
    compliance: list[dict[str, Any]] = field(default_factory=list)
    permissions: set[str] = field(default_factory=lambda: {CA_PERMISSION, INTUNE_PERMISSION})
    licensed: bool = True
    #: Device configuration profiles, settings catalog policies, and each catalog policy's settings rows by policy id.
    device_configs: list[dict[str, Any]] = field(default_factory=list)
    catalog: list[dict[str, Any]] = field(default_factory=list)
    catalog_settings: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    catalog_available: bool = True


class FakeGraphPolicy(FakeHTTP):
    def __init__(self, *, default_page: int = 100):
        super().__init__()
        self.default_page = default_page
        self.tenants: dict[str, Tenant] = {}
        #: A URL for `@odata.nextLink` to name instead of the real one (the test that the token never leaves).
        self.next_override: str | None = None
        #: Every page after the first repeats the first page's link (a changed cursor that loops).
        self.loop_back = False
        #: This many pages at the start hold no rows but still carry a link (the paging page says a page may hold zero results).
        self.empty_pages = 0

    def add_tenant(self, token: str, ca=(), compliance=(), *, permissions=None, licensed: bool = True, device_configs=(), catalog=(), catalog_settings=None, catalog_available: bool = True) -> Tenant:
        tenant = Tenant(token, list(ca), list(compliance), set(permissions) if permissions is not None else {CA_PERMISSION, INTUNE_PERMISSION}, licensed, list(device_configs), list(catalog),
                        {k: list(v) for k, v in (catalog_settings or {}).items()}, catalog_available)
        self.tenants[token] = tenant
        return tenant

    # ------------------------------------------------------------------ routing

    def answer(self, seen: Seen) -> Answer:
        if seen.method != "GET":
            return 405, {}, {"error": {"code": "MethodNotAllowed", "message": "method not allowed"}}
        auth = seen.headers.get("authorization", "")
        tenant = self.tenants.get(auth[7:]) if auth.startswith("Bearer ") else None
        if tenant is None:
            return 401, {}, {"error": {"code": "InvalidAuthenticationToken", "message": "token not accepted"}}
        path = seen.path
        if path == "/v1.0/identity/conditionalAccess/policies":
            return self._collection(tenant, seen, tenant.ca, CA_PERMISSION, top_allowed=True, context="conditionalAccess/policies")
        if path.startswith("/v1.0/identity/conditionalAccess/policies/"):
            return self._one(tenant, tenant.ca, CA_PERMISSION, path.rsplit("/", 1)[1])
        if path == "/v1.0/deviceManagement/deviceCompliancePolicies":
            return self._collection(tenant, seen, tenant.compliance, INTUNE_PERMISSION, top_allowed=False, context=None)
        if path.startswith("/v1.0/deviceManagement/deviceCompliancePolicies/"):
            return self._one(tenant, tenant.compliance, INTUNE_PERMISSION, path.rsplit("/", 1)[1])
        if path == "/v1.0/deviceManagement/deviceConfigurations":
            return self._collection(tenant, seen, tenant.device_configs, INTUNE_PERMISSION, top_allowed=False, context=None)
        if path.startswith("/v1.0/deviceManagement/deviceConfigurations/"):
            return self._one(tenant, tenant.device_configs, INTUNE_PERMISSION, path.rsplit("/", 1)[1])
        if path.startswith("/v1.0/deviceManagement/configurationPolicies"):
            if not tenant.catalog_available:
                return 404, {}, {"error": {"code": "ResourceNotFound", "message": "no such resource"}}
            rest = path[len("/v1.0/deviceManagement/configurationPolicies"):].strip("/")
            if not rest:
                return self._collection(tenant, seen, tenant.catalog, {INTUNE_PERMISSION, ENDPOINT_PERMISSION}, top_allowed=False, context=None)
            if "/" not in rest:
                return self._one(tenant, tenant.catalog, {INTUNE_PERMISSION, ENDPOINT_PERMISSION}, rest)
            ident, tail = rest.split("/", 1)
            if tail == "settings":
                if not any(p.get("id") == ident for p in tenant.catalog):
                    return 404, {}, {"error": {"code": "ResourceNotFound", "message": "no such policy"}}
                return self._collection(tenant, seen, tenant.catalog_settings.get(ident, []), INTUNE_PERMISSION, top_allowed=False, context=None)
        return 404, {}, {"error": {"code": "ResourceNotFound", "message": "no such resource"}}

    def _denied(self, tenant: Tenant, permission: "str | set[str]") -> Answer | None:
        wanted = {permission} if isinstance(permission, str) else set(permission)
        needs_licence = bool(wanted & {INTUNE_PERMISSION, ENDPOINT_PERMISSION})
        if not (wanted & tenant.permissions) or (needs_licence and not tenant.licensed):
            return 403, {}, {"error": {"code": "Forbidden", "message": "insufficient privileges"}}
        return None

    def _one(self, tenant: Tenant, rows: list[dict[str, Any]], permission: "str | set[str]", ident: str) -> Answer:
        denied = self._denied(tenant, permission)
        if denied:
            return denied
        for row in rows:
            if row.get("id") == ident:
                return 200, {}, row
        return 404, {}, {"error": {"code": "ResourceNotFound", "message": "no such policy"}}

    def _collection(self, tenant: Tenant, seen: Seen, rows: list[dict[str, Any]], permission: "str | set[str]", *, top_allowed: bool, context: str | None) -> Answer:
        denied = self._denied(tenant, permission)
        if denied:
            return denied
        size = self.default_page
        if top_allowed and "$top" in seen.query:
            try:
                size = int(seen.query["$top"])
            except ValueError:
                size = -1
            if not 1 <= size <= 999:
                return 400, {}, {"error": {"code": "BadRequest", "message": "bad $top"}}
        offset, empties = 0, self.empty_pages
        if "$skiptoken" in seen.query:
            try:
                kind, left, at = base64.urlsafe_b64decode(seen.query["$skiptoken"].encode()).decode().split(":")
                offset, empties = int(at), int(left)
            except Exception:
                return 400, {}, {"error": {"code": "BadRequest", "message": "bad skip token"}}
        first_page = "$skiptoken" not in seen.query
        params: dict[str, str] = {}
        if top_allowed and "$top" in seen.query:
            params["$top"] = seen.query["$top"]

        def link(left: int, at: int) -> str:
            tok = base64.urlsafe_b64encode(("t:%d:%d" % (left, at)).encode()).decode()
            return self.next_override or "%s%s?%s" % (self.url, seen.path, urlencode({**params, "$skiptoken": tok}))

        body: dict[str, Any] = {}
        if context:
            body["@odata.context"] = "https://graph.microsoft.com/v1.0/$metadata#" + context
        if empties > 0:
            body["value"] = []
            body["@odata.nextLink"] = link(empties - 1, 0)
            return 200, {}, body
        chunk = rows[offset: offset + size]
        body["value"] = chunk
        more = offset + size < len(rows)
        if more:
            body["@odata.nextLink"] = link(0, offset + size)
        elif self.loop_back and not first_page:
            body["@odata.nextLink"] = link(0, 0)
        return 200, {}, body
