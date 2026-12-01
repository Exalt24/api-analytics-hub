"""A stand-in Asana server, written from the pages saved in docs/vendor-contract/asana (read 2026-12-01). It is not Asana.

It speaks what those pages describe: `Authorization: Bearer <token>` (a wrong or missing token is 401 `{"errors": [{"message": "Not Authorized"}]}`), `{"data": ...}` bodies, `POST /tasks`
with a `workspace` or `projects` (else 400 "workspace: Missing input"), `POST /tasks/{gid}/stories`, `PUT /tasks/{gid}`, `GET /projects/{gid}/tasks` paged by `limit` and `next_page.offset`, and
`POST /webhooks`, which performs the handshake before it answers: it POSTs to the target with an `X-Hook-Secret` header and only answers 201 when the target echoes the same header with a 200 or
204. `deliver(webhook_gid, events)` plays Asana's side of a delivery: a body `{"events": [...]}` with `X-Hook-Signature` = HMAC SHA256 of the raw body under the secret.

A request quota can be set (`quota`, requests per `window` seconds, Asana's free tier is 150 a minute): the request past it is answered 429 with `Retry-After`, and a rejected request still
counts, as the rate limit page says.

INVENTED by this stand-in, because the saved pages do not say: the shape of a 404, the gid numbers, `permalink_url`, that a target host of `localhost` is refused with 403 (the create webhook page says
"Invalid hostnames like localhost will receive a 403 Forbidden"), and the 400 for a malformed offset.
"""
from __future__ import annotations

import hashlib
import hmac
import itertools
import json
import re
import secrets
import time
import urllib.request
from typing import Any
from urllib.parse import urlparse

from .fake_http import Answer, FakeHTTP, Seen

TOKEN = "stand-in-asana-token"


class FakeAsana(FakeHTTP):
    def __init__(self, token: str = TOKEN, *, quota: int | None = None, window: float = 60.0, retry_after: int = 7):
        super().__init__()
        self.token = token
        self.quota, self.window, self.retry_after = quota, window, retry_after
        self._stamps: list[float] = []
        self._ids = itertools.count(1200000000000001)
        self.tasks: dict[str, dict[str, Any]] = {}
        self.stories: dict[str, list[dict[str, Any]]] = {}
        self.projects: dict[str, list[str]] = {}
        self.webhooks: dict[str, dict[str, Any]] = {}
        self.handshakes: list[dict[str, Any]] = []
        #: The next n state changing requests are APPLIED and then their answer is dropped, so the caller cannot tell whether they happened.
        self.lose_answers = 0

    # -- world
    def add_project(self, gid: str = "P1") -> str:
        self.projects.setdefault(gid, [])
        return gid

    def _gid(self) -> str:
        return str(next(self._ids))

    @staticmethod
    def _error(status: int, message: str, headers: dict[str, str] | None = None) -> Answer:
        return status, headers or {}, {"errors": [{"message": message}]}

    def _handle(self, seen: Seen):
        result = super()._handle(seen)
        if self.lose_answers and seen.method in ("POST", "PUT", "PATCH") and not seen.path.endswith("/wiql") and result[0] < 300 and result[0] != 0:
            self.lose_answers -= 1
            return 0, {}, b"", True
        return result

    def answer(self, seen: Seen) -> Answer:
        if seen.headers.get("authorization") != "Bearer " + self.token:
            return self._error(401, "Not Authorized")
        if self.quota is not None:
            now = time.monotonic()
            self._stamps = [t for t in self._stamps if now - t < self.window]
            self._stamps.append(now)  # a rejected request counts too
            if len(self._stamps) > self.quota:
                return self._error(429, "You've made too many requests and hit a rate limit. Please retry after the given amount of time.", {"Retry-After": str(self.retry_after)})
        body = json.loads(seen.body.decode("utf-8")).get("data", {}) if seen.body else {}
        path = seen.path
        m = None
        if path == "/users/me" and seen.method == "GET":
            return 200, {}, {"data": {"gid": "1", "resource_type": "user", "name": "Stand-in User"}}
        if path == "/tasks" and seen.method == "POST":
            return self._create_task(body)
        if (m := re.fullmatch(r"/tasks/(\d+)", path)):
            return self._task(m.group(1), seen, body)
        if (m := re.fullmatch(r"/tasks/(\d+)/stories", path)) and seen.method == "POST":
            if m.group(1) not in self.tasks:
                return self._error(404, "task: Unknown object: %s" % m.group(1))
            if not isinstance(body.get("text"), str) or not body["text"]:
                return self._error(400, "text: Missing input")
            story = {"gid": self._gid(), "resource_type": "story", "type": "comment", "text": body["text"]}
            self.stories.setdefault(m.group(1), []).append(story)
            return 201, {}, {"data": story}
        if (m := re.fullmatch(r"/projects/([^/]+)/tasks", path)) and seen.method == "GET":
            return self._list(m.group(1), seen)
        if path == "/webhooks" and seen.method == "POST":
            return self._create_webhook(body)
        if (m := re.fullmatch(r"/webhooks/(\d+)", path)) and seen.method == "DELETE":
            self.webhooks.pop(m.group(1), None)
            return 200, {}, {"data": {}}
        return self._error(404, "path: Unknown path")

    # -- tasks
    def _create_task(self, body: dict[str, Any]) -> Answer:
        projects = body.get("projects") or []
        if not projects and not body.get("workspace"):
            return self._error(400, "workspace: Missing input")
        if not isinstance(body.get("name"), str) or not body["name"]:
            return self._error(400, "name: Missing input")
        for p in projects:
            if p not in self.projects:
                return self._error(404, "projects: Unknown object: %s" % p)
        gid = self._gid()
        task = {"gid": gid, "resource_type": "task", "name": body["name"], "notes": body.get("notes", ""), "completed": False,
                "custom_fields": body.get("custom_fields", {}), "permalink_url": "https://app.asana.com/0/0/%s" % gid}
        self.tasks[gid] = task
        for p in projects:
            self.projects[p].append(gid)
        return 201, {}, {"data": self._compact(task)}

    def _task(self, gid: str, seen: Seen, body: dict[str, Any]) -> Answer:
        task = self.tasks.get(gid)
        if task is None:
            return self._error(404, "task: Unknown object: %s" % gid)
        if seen.method == "PUT":
            for key in ("name", "notes", "completed"):
                if key in body:
                    task[key] = body[key]
            if "custom_fields" in body:
                task["custom_fields"] = {**task["custom_fields"], **body["custom_fields"]}
        return 200, {}, {"data": self._compact(task, seen.query.get("opt_fields"))}

    @staticmethod
    def _compact(task: dict[str, Any], opt_fields: str | None = None) -> dict[str, Any]:
        wanted = {"gid", "resource_type", "name"} | set((opt_fields or "name,completed").split(","))
        return {k: v for k, v in task.items() if k in wanted}

    def _list(self, project: str, seen: Seen) -> Answer:
        if project not in self.projects:
            return self._error(404, "project: Unknown object: %s" % project)
        limit = int(seen.query.get("limit", "0") or 0)
        if limit and not 1 <= limit <= 100:
            return self._error(400, "limit: Must be between 1 and 100")
        gids = self.projects[project]
        start = 0
        if "offset" in seen.query:
            try:
                start = int(seen.query["offset"].split("o")[1])
            except (IndexError, ValueError):
                return self._error(400, "offset: Invalid offset")
        if not limit:
            page, nxt = gids[start:], None
        else:
            page = gids[start:start + limit]
            nxt = {"offset": "o%d" % (start + limit), "path": "...", "uri": "..."} if start + limit < len(gids) else None
        return 200, {}, {"data": [self._compact(self.tasks[g], seen.query.get("opt_fields")) for g in page], "next_page": nxt}

    # -- webhooks
    def _create_webhook(self, body: dict[str, Any]) -> Answer:
        target = body.get("target", "")
        host = urlparse(target).hostname or ""
        if host == "localhost":
            return self._error(403, "target: Invalid hostname")
        secret = secrets.token_hex(32)
        request = urllib.request.Request(target, data=b"{}", method="POST", headers={"X-Hook-Secret": secret, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=10) as resp:  # nosec - the target is the test's own receiver on loopback
                echoed, status = resp.headers.get("X-Hook-Secret"), resp.status
        except Exception as exc:  # noqa: BLE001
            self.handshakes.append({"target": target, "ok": False, "why": type(exc).__name__})
            return self._error(400, "target: the handshake failed (%s)" % type(exc).__name__)
        ok = status in (200, 204) and echoed == secret
        self.handshakes.append({"target": target, "ok": ok, "status": status})
        if not ok:
            return self._error(400, "target: the handshake was not echoed")
        gid = self._gid()
        self.webhooks[gid] = {"gid": gid, "resource": body.get("resource"), "target": target, "secret": secret, "active": True}
        return 201, {}, {"data": {"gid": gid, "resource_type": "webhook", "active": True, "target": target, "resource": {"gid": body.get("resource")}}, "X-Hook-Secret": secret}

    def deliver(self, webhook_gid: str, events: list[dict[str, Any]], *, secret: str | None = None, signature: str | None = None) -> int:
        """Asana's side of a delivery. Returns the HTTP status the receiver answered with."""
        hook = self.webhooks[webhook_gid]
        raw = json.dumps({"events": events}).encode("utf-8")
        sig = signature if signature is not None else hmac.new((secret or hook["secret"]).encode(), raw, hashlib.sha256).hexdigest()
        request = urllib.request.Request(hook["target"], data=raw, method="POST", headers={"X-Hook-Signature": sig, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=10) as resp:  # nosec
                return resp.status
        except urllib.error.HTTPError as err:
            return err.code
