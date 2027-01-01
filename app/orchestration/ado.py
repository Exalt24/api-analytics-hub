"""A client for the parts of the Azure DevOps Services REST API the pipeline's failure to Boards flow and the approval gate audit need.

Written from the pages saved in docs/vendor-contract/azure-devops (read 2026-12-01). Authentication is a personal access token sent as HTTP Basic with an empty user name
(`Authorization: Basic base64(":" + PAT)`). A work item is created and changed with a JSON Patch document (`application/json-patch+json`). Query by WIQL with POST.

Two behaviours that are easy to miss: Azure DevOps may answer 200 WITH a `Retry-After` header when it is about to delay a caller ("The response still returns HTTP 200, so retry logic isn't
required"), so this client waits for it before the next request; and a rejected PAT is commonly answered with an HTML sign in page, not a 401, so an HTML body where JSON was due is
treated as an AuthError.
"""
from __future__ import annotations

import base64
import time
from typing import Any, Callable

import httpx

from . import http
from .errors import AuthError, UnreadableAnswer

PATCH_CT = {"Content-Type": "application/json-patch+json"}
API = "7.1"


class AdoClient:
    def __init__(self, organization_url: str, pat: str, *, transport: httpx.BaseTransport | None = None, sleep: Callable[[float], None] = time.sleep,
                 max_retries: int = 4, max_wait: float = 60.0, timeout: float = 30.0):
        if not pat:
            raise ValueError("an Azure DevOps personal access token is required")
        auth = base64.b64encode((":" + pat).encode("utf-8")).decode("ascii")
        self._client = httpx.Client(base_url=organization_url.rstrip("/"), transport=transport, timeout=timeout,
                                    headers={"Authorization": "Basic " + auth, "Accept": "application/json"})
        self._sleep, self._max_retries, self._max_wait = sleep, max_retries, max_wait

    def close(self) -> None:
        self._client.close()

    def _call(self, method: str, path: str, *, params: dict[str, Any] | None = None, json: Any = None, headers: dict[str, str] | None = None, api: str = API) -> Any:
        params = {**(params or {}), "api-version": api}
        kwargs: dict[str, Any] = {"params": params, "headers": headers or {}}
        if json is not None:
            kwargs["json"] = json
        response = http.send(self._client, method, path, sleep=self._sleep, max_retries=self._max_retries, max_wait=self._max_wait, **kwargs)
        if "text/html" in response.headers.get("content-type", ""):
            raise AuthError(response.status_code, ["an HTML sign in page came back instead of JSON: the token was refused or has expired"])
        advised = response.headers.get("Retry-After")
        if advised is not None:
            self._sleep(min(http.parse_retry_after(advised, 0.0), self._max_wait))
        if not response.content:
            return None
        try:
            return response.json()
        except ValueError as exc:
            raise UnreadableAnswer(response.status_code, ["the answer is not JSON"]) from exc

    # -- work items (Boards)
    def create_work_item(self, project: str, work_item_type: str, title: str, description: str, *, tags: list[str] | None = None, extra: dict[str, Any] | None = None) -> dict[str, Any]:
        ops = [{"op": "add", "path": "/fields/System.Title", "value": title}, {"op": "add", "path": "/fields/System.Description", "value": description}]
        if tags:
            ops.append({"op": "add", "path": "/fields/System.Tags", "value": "; ".join(tags)})
        for name, value in (extra or {}).items():
            ops.append({"op": "add", "path": "/fields/" + name, "value": value})
        return self._call("POST", "/%s/_apis/wit/workitems/$%s" % (project, work_item_type), json=ops, headers=PATCH_CT)

    def get_work_item(self, work_item_id: int) -> dict[str, Any]:
        return self._call("GET", "/_apis/wit/workitems/%d" % work_item_id)

    def _patch(self, work_item_id: int, ops: list[dict[str, Any]]) -> dict[str, Any]:
        return self._call("PATCH", "/_apis/wit/workitems/%d" % work_item_id, json=ops, headers=PATCH_CT)

    def add_history(self, work_item_id: int, text: str) -> dict[str, Any]:
        """A comment: Azure DevOps keeps it in System.History."""
        return self._patch(work_item_id, [{"op": "add", "path": "/fields/System.History", "value": text}])

    def set_state(self, work_item_id: int, state: str) -> dict[str, Any]:
        return self._patch(work_item_id, [{"op": "add", "path": "/fields/System.State", "value": state}])

    def find_by_tag(self, project: str, tag: str) -> dict[str, Any] | None:
        """The newest work item carrying a tag, found with WIQL, or None. The tag is a fingerprint made here, but it is still quoted safely."""
        safe = tag.replace("'", "''")
        wiql = ("SELECT [System.Id] FROM WorkItems WHERE [System.TeamProject] = @project AND [System.Tags] CONTAINS '%s' ORDER BY [System.ChangedDate] DESC" % safe)
        result = self._call("POST", "/%s/_apis/wit/wiql" % project, json={"query": wiql}, params={"$top": 1})
        items = (result or {}).get("workItems") or []
        if not items:
            return None
        item = self.get_work_item(int(items[0]["id"]))
        return {"id": item["id"], "state": item["fields"]["System.State"]}

    # -- approvals and checks (the human gate)
    def list_approvals(self, project: str, state: str = "pending") -> list[dict[str, Any]]:
        return (self._call("GET", "/%s/_apis/pipelines/approvals" % project, params={"state": state, "$expand": "steps"}) or {}).get("value", [])

    def decide_approval(self, project: str, approval_id: str, status: str, comment: str) -> dict[str, Any]:
        return self._call("PATCH", "/%s/_apis/pipelines/approvals" % project, json=[{"approvalId": approval_id, "status": status, "comment": comment}])

    def check_configurations(self, project: str, environment_id: int) -> list[dict[str, Any]]:
        params = {"resourceType": "environment", "resourceId": str(environment_id), "$expand": "settings"}
        return (self._call("GET", "/%s/_apis/pipelines/checks/configurations" % project, params=params, api="7.1-preview.1") or {}).get("value", [])

    # -- builds
    def timeline(self, project: str, build_id: int) -> list[dict[str, Any]]:
        return (self._call("GET", "/%s/_apis/build/builds/%d/timeline" % (project, build_id)) or {}).get("records", [])

    def build_log(self, project: str, build_id: int, log_id: int) -> str:
        response = http.send(self._client, "GET", "/%s/_apis/build/builds/%d/logs/%d" % (project, build_id, log_id), params={"api-version": API},
                             sleep=self._sleep, max_retries=self._max_retries, max_wait=self._max_wait)
        return response.text
