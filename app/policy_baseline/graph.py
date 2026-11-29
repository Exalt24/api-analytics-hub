"""Reads Conditional Access and Intune compliance policies from Microsoft Graph, read only.

Written from Microsoft's public documentation, saved in docs/vendor-contract/graph-policy/, and tested only against a stand-in server (tests/graph_policy_fake.py) written from the same
pages. It has never talked to a Microsoft tenant, and nothing here signs in to one: the access token is given by the caller (an environment variable in the command line tool).

WHAT IT CALLS. `GET {base}/v1.0/identity/conditionalAccess/policies` (permission Policy.Read.All) and `GET {base}/v1.0/deviceManagement/deviceCompliancePolicies` (permission
DeviceManagementConfiguration.Read.All, and an Intune licence, which the page says is required). Every request carries `Authorization: Bearer <token>` and `Accept: application/json`.
For the Defender for Endpoint items it also calls `GET {base}/v1.0/deviceManagement/configurationPolicies` (the settings catalog, which carries the endpoint security policies; permission
DeviceManagementConfiguration.Read.All or DeviceManagementEndpointSecurity.Read.All), `GET .../configurationPolicies/{id}/settings` for each antivirus policy the baseline needs settings of, and
`GET {base}/v1.0/deviceManagement/deviceConfigurations` (device configuration profiles). The settings catalog pages carry Microsoft's notice about Intune /beta APIs, so whether a tenant answers
them on v1.0 is unstated: a 404 is read as "not available here" (GraphNotFound) and the Defender items are reported as skipped, never as drift.

PAGING, from the paging page. A page may hold zero or more results. While a response carries `@odata.nextLink` the next call uses that whole URL as given, with no other header than the
Authorization one; the link is followed only when it is on the same scheme, host and port as the base address and under `/v1.0/`, so the token cannot be sent elsewhere. A policy id that appears
twice, a link that names a URL already read and more than `MAX_PAGES` pages are refused, so a cursor that loops cannot run for ever. The page warns that a token from a RETRIED request may not be
valid for the next page; this client follows the link of the first 200 answer it receives, because a failed attempt gives no link, and the page's own worked example for that rule contradicts
itself (docs/vendor-contract/graph-policy/README.md).

THROTTLING, from the throttling page. A 429 carries a `Retry-After` number of seconds and the call is tried again after that wait; with no header it backs off. A wait longer than the retrier's cap
is handed back as RateLimited, never slept. The page names no limit for these two collections, so none is assumed. A 500, 502, 503 or 504 is retried with a bound.

The token never appears in a message: only the HTTP status is quoted.
"""
from __future__ import annotations

import json
from typing import Any, Callable
from urllib.parse import quote, urlparse

import httpx

from app.connectors.base import RateLimited
from app.connectors.common import Retrier, Retry, retry_after

__all__ = ["GraphPolicyClient", "GraphRefused", "GraphBroken", "GraphNotFound", "RateLimited", "MAX_PAGES", "CA_POLICIES_PATH", "COMPLIANCE_POLICIES_PATH", "DEVICE_CONFIGURATIONS_PATH",
           "CONFIGURATION_POLICIES_PATH"]

CA_POLICIES_PATH = "/v1.0/identity/conditionalAccess/policies"
COMPLIANCE_POLICIES_PATH = "/v1.0/deviceManagement/deviceCompliancePolicies"
DEVICE_CONFIGURATIONS_PATH = "/v1.0/deviceManagement/deviceConfigurations"
CONFIGURATION_POLICIES_PATH = "/v1.0/deviceManagement/configurationPolicies"
MAX_PAGES = 1000
DEFAULT_HOSTS = frozenset({"graph.microsoft.com"})
LOOPBACK = ("127.0.0.1", "localhost")
RETRYABLE = {500, 502, 503, 504}


class GraphRefused(Exception):
    """A 401 or 403: the token is wrong, expired, or lacks the permission. A person must fix the app registration or the consent."""


class GraphBroken(Exception):
    """An answer this client cannot read as the documented shape."""


class GraphNotFound(GraphBroken):
    """A 404: the resource is not there for this tenant (for the settings catalog: not answered on v1.0). The report treats it as "not read" for the Defender items."""


def checked_origin(base_url: str, allowed_hosts: frozenset[str]) -> str:
    parsed = urlparse(base_url.strip())
    loopback = parsed.hostname in LOOPBACK
    if not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.path.strip("/"):
        raise ValueError("the Graph address must be a bare scheme and host, got %r" % base_url)
    if parsed.scheme != "https" and not (loopback and parsed.scheme == "http"):
        raise ValueError("the Graph address must use https")
    if not loopback and parsed.hostname not in allowed_hosts:
        raise ValueError("the Graph host %r is not one this tool was given (allowed: %s)" % (parsed.hostname, ", ".join(sorted(allowed_hosts))))
    return "%s://%s" % (parsed.scheme, parsed.netloc)


class GraphPolicyClient:
    def __init__(self, base_url: str, token: Callable[[], str], *, client: httpx.AsyncClient | None = None, retrier: Retrier | None = None,
                 allowed_hosts: frozenset[str] = DEFAULT_HOSTS, page_size: int | None = None):
        self._origin = checked_origin(base_url, allowed_hosts)
        self._token = token
        self._client = client or httpx.AsyncClient(trust_env=False, timeout=30)
        self._owns_client = client is None
        self._retrier = retrier or Retrier(max_attempts=4)
        if page_size is not None and not 1 <= page_size <= 999:
            raise ValueError("page_size must be 1 to 999")
        self._page_size = page_size
        self.requests = 0

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def conditional_access_policies(self) -> list[dict[str, Any]]:
        """Every Conditional Access policy of the tenant. `$top` is sent only when a page size was asked for: the list page says that endpoint supports it."""
        params = {"$top": str(self._page_size)} if self._page_size else None
        return await self._list(CA_POLICIES_PATH, params)

    async def device_compliance_policies(self) -> list[dict[str, Any]]:
        """Every Intune device compliance policy. No query parameter is sent: the saved list page names none."""
        return await self._list(COMPLIANCE_POLICIES_PATH, None)

    async def device_configurations(self) -> list[dict[str, Any]]:
        """Every device configuration profile of the tenant. No query parameter is sent: the saved list page names none."""
        return await self._list(DEVICE_CONFIGURATIONS_PATH, None)

    async def configuration_policies(self) -> list[dict[str, Any]]:
        """Every settings catalog policy (the endpoint security policies among them). No query parameter is sent."""
        return await self._list(CONFIGURATION_POLICIES_PATH, None)

    async def policy_settings(self, policy_id: str) -> list[dict[str, Any]]:
        """The settings of one settings catalog policy (GET .../configurationPolicies/{id}/settings), paged like every collection. The id is encoded as one path segment."""
        return await self._list("%s/%s/settings" % (CONFIGURATION_POLICIES_PATH, quote(policy_id, safe="")), None)

    async def defender_data(self, wants: dict[str, Any]) -> dict[str, Any]:
        """What the Defender items of a baseline need, and no more: the device configurations when `legacy_atp` is asked for, the settings catalog policies when `edr` or `antivirus` is, and the settings of
        each antivirus policy (read one policy at a time) when `antivirus` is."""
        data: dict[str, Any] = {}
        if wants.get("legacy_atp"):
            data["configurations"] = await self.device_configurations()
        if wants.get("edr") or wants.get("antivirus"):
            policies = await self.configuration_policies()
            if wants.get("antivirus"):
                for policy in policies:
                    ref = policy.get("templateReference")
                    if isinstance(ref, dict) and ref.get("templateFamily") == "endpointSecurityAntivirus":
                        policy["settings"] = await self.policy_settings(policy["id"])
            data["policies"] = policies
        return data

    # ------------------------------------------------------------------ internals

    def _classify(self, response: httpx.Response) -> Retry | None:
        status = response.status_code
        if status == 200:
            return None
        if status in (401, 403):
            raise GraphRefused("Graph refused the token (HTTP %d): check the app registration, its admin consent and the permission" % status)
        if status == 404:
            raise GraphNotFound("Graph answered HTTP 404: the resource is not available for this tenant")
        if status == 429:
            return Retry(retry_after(response), "HTTP 429 throttled")
        if status in RETRYABLE:
            return Retry(None, "HTTP %d" % status)
        raise GraphBroken("Graph answered HTTP %d" % status)

    def _follow_ok(self, url: str) -> bool:
        parsed = urlparse(url)
        origin = "%s://%s" % (parsed.scheme, parsed.netloc)
        return origin == self._origin and parsed.path.startswith("/v1.0/") and ".." not in parsed.path and not parsed.username and not parsed.fragment

    async def _list(self, path: str, params: dict[str, str] | None) -> list[dict[str, Any]]:
        url: str | None = self._origin + path
        first = True
        seen_ids: set[str] = set()
        seen_urls: set[str] = set()
        out: list[dict[str, Any]] = []
        for _ in range(MAX_PAGES):
            if url is None:
                return out
            headers = {"Authorization": "Bearer " + self._token(), "Accept": "application/json"}

            async def send(url=url, headers=headers, first=first) -> httpx.Response:
                self.requests += 1
                return await self._client.get(url, headers=headers, params=params if first else None)

            response, _, _ = await self._retrier.run(send, self._classify)
            try:
                body = json.loads(response.content)
            except ValueError:
                raise GraphBroken("Graph answered 200 with a body that is not JSON") from None
            if not isinstance(body, dict) or not isinstance(body.get("value"), list):
                raise GraphBroken("Graph answered with something that is not a collection")
            for row in body["value"]:
                if not isinstance(row, dict) or not isinstance(row.get("id"), str) or not row["id"]:
                    raise GraphBroken("Graph returned a policy with no id")
                if row["id"] in seen_ids:
                    raise GraphBroken("Graph returned policy %s twice" % row["id"])
                seen_ids.add(row["id"])
                out.append(row)
            link = body.get("@odata.nextLink")
            first = False
            if link is None:
                return out
            if not isinstance(link, str) or not self._follow_ok(link):
                raise GraphBroken("Graph named a next page outside its own API, so it was not followed")
            if link in seen_urls:
                raise GraphBroken("Graph named a next page it had already given")
            seen_urls.add(link)
            url = link
        raise GraphBroken("Graph still had a next page after %d pages; stopped" % MAX_PAGES)
