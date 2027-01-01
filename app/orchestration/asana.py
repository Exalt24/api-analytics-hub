"""A client for the parts of Asana's REST API the failure to ticket flow needs.

Written from the pages saved in docs/vendor-contract/asana (read 2026-12-01). Authentication is a personal access token as `Authorization: Bearer`. Every body is `{"data": {...}}` and
every answer is `{"data": ...}`. A list is paged with `limit` (1 to 100) and `next_page.offset`; an offset is only valid as it was returned, so it is passed back untouched.
"""
from __future__ import annotations

import time
from typing import Any, Callable, Iterator

import httpx

from . import http
from .errors import ApiError, UnreadableAnswer

DEFAULT_BASE = "https://app.asana.com/api/1.0"
#: The documented ceiling of `limit`. A larger value is clamped, never sent, so the answer is never a 400.
MAX_PAGE = 100
#: Pages read before a listing gives up. Asana truncates a query at about 1,000 objects anyway; this is the guard against a next_page that never ends.
MAX_PAGES = 50


class AsanaClient:
    def __init__(self, token: str, base_url: str = DEFAULT_BASE, *, transport: httpx.BaseTransport | None = None, sleep: Callable[[float], None] = time.sleep,
                 max_retries: int = 4, max_wait: float = 60.0, timeout: float = 20.0):
        if not token:
            raise ValueError("an Asana personal access token is required")
        self._client = httpx.Client(base_url=base_url.rstrip("/"), transport=transport, timeout=timeout,
                                    headers={"Authorization": "Bearer " + token, "Accept": "application/json"})
        self._sleep, self._max_retries, self._max_wait = sleep, max_retries, max_wait

    def close(self) -> None:
        self._client.close()

    # -- plumbing
    def _call(self, method: str, path: str, *, params: dict[str, Any] | None = None, data: dict[str, Any] | None = None) -> dict[str, Any]:
        kwargs: dict[str, Any] = {"params": params}
        if data is not None:
            kwargs["json"] = {"data": data}
        response = http.send(self._client, method, path, sleep=self._sleep, max_retries=self._max_retries, max_wait=self._max_wait, **kwargs)
        try:
            body = response.json()
        except ValueError as exc:
            raise UnreadableAnswer(response.status_code, ["the answer is not JSON"]) from exc
        if not isinstance(body, dict):
            raise UnreadableAnswer(response.status_code, ["the answer is not an object"])
        return body

    def _data(self, method: str, path: str, **kw: Any) -> Any:
        body = self._call(method, path, **kw)
        if "data" not in body:
            raise ApiError(200, ["the answer has no data key"])
        return body["data"]

    # -- reads
    def me(self) -> dict[str, Any]:
        return self._data("GET", "/users/me")

    def get_task(self, task_gid: str, opt_fields: str = "name,completed,notes,permalink_url") -> dict[str, Any]:
        return self._data("GET", "/tasks/%s" % task_gid, params={"opt_fields": opt_fields})

    def iter_project_tasks(self, project_gid: str, opt_fields: str = "name,completed", limit: int = MAX_PAGE) -> Iterator[dict[str, Any]]:
        """Every task of a project, a page at a time. Asks only for the fields given, because Asana's cost limiter charges for every field requested."""
        params: dict[str, Any] = {"opt_fields": opt_fields, "limit": max(1, min(int(limit), MAX_PAGE))}
        for _ in range(MAX_PAGES):
            body = self._call("GET", "/projects/%s/tasks" % project_gid, params=params)
            yield from body.get("data") or []
            nxt = body.get("next_page")
            if not nxt or not nxt.get("offset"):
                return
            params = {**params, "offset": nxt["offset"]}
        raise ApiError(200, ["next_page never ended after %d pages" % MAX_PAGES])

    def list_project_tasks(self, project_gid: str, opt_fields: str = "name,completed", limit: int = MAX_PAGE) -> list[dict[str, Any]]:
        return list(self.iter_project_tasks(project_gid, opt_fields, limit))

    # -- writes
    def create_task(self, name: str, *, project_gid: str | None = None, notes: str | None = None, custom_fields: dict[str, Any] | None = None,
                    workspace_gid: str | None = None) -> dict[str, Any]:
        """POST /tasks. A task needs a workspace, which a project implies. Never retried by this client on a 5xx (OutcomeUnknown)."""
        if not project_gid and not workspace_gid:
            raise ValueError("a task needs a project or a workspace")
        data: dict[str, Any] = {"name": name}
        if project_gid:
            data["projects"] = [project_gid]
        if workspace_gid:
            data["workspace"] = workspace_gid
        if notes is not None:
            data["notes"] = notes
        if custom_fields:
            data["custom_fields"] = custom_fields
        return self._data("POST", "/tasks", data=data, params={"opt_fields": "name,completed,permalink_url"})

    def update_task(self, task_gid: str, **fields: Any) -> dict[str, Any]:
        return self._data("PUT", "/tasks/%s" % task_gid, data=fields, params={"opt_fields": "name,completed"})

    def set_custom_field(self, task_gid: str, field_gid: str, value: Any) -> dict[str, Any]:
        """A text field takes the string, an enum field the GID of the option (Asana: 'not the text name of the enum option')."""
        return self.update_task(task_gid, custom_fields={field_gid: value})

    def add_comment(self, task_gid: str, text: str) -> dict[str, Any]:
        return self._data("POST", "/tasks/%s/stories" % task_gid, data={"text": text})

    def create_webhook(self, resource_gid: str, target: str, filters: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        """The call stays open while Asana POSTs the handshake to `target`, so the receiver must already be serving."""
        data: dict[str, Any] = {"resource": resource_gid, "target": target}
        if filters:
            data["filters"] = filters
        return self._data("POST", "/webhooks", data=data)

    def delete_webhook(self, webhook_gid: str) -> None:
        self._call("DELETE", "/webhooks/%s" % webhook_gid)
