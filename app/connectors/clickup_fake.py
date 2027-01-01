"""A stand-in ClickUp server, written from the pages saved in docs/vendor-contract/clickup (read 2026-12-10). It is not ClickUp.

It speaks what those pages describe: a personal token sent as `Authorization: {token}` with no `Bearer` word (anything else is 401), `POST /list/{list_id}/task` (`name` required),
`GET /list/{list_id}/task` ("Page to fetch (starts at 0)", "limited to 100 tasks per page", `tags[]` and `include_closed` filters), `GET /task/{task_id}`, `PUT /task/{task_id}`, `POST /task/{task_id}/comment`
(`comment_text`), `GET /user`, and `POST /team/{team_id}/webhook`, which returns a webhook object with a `secret`. `deliver(webhook_id, event, history_items)` plays ClickUp's side of a delivery:
a JSON body with `webhook_id`, `event` and `history_items`, and an `X-Signature` header that is the hex SHA-256 HMAC of the raw body under the secret.

A request quota (`quota` per `window` seconds) answers the request past it with 429 and the three headers the rate limit page names: `X-RateLimit-Limit`, `X-RateLimit-Remaining` and
`X-RateLimit-Reset` (a Unix timestamp). It sends no `Retry-After`, because the page names none.

INVENTED by this stand-in, because the saved pages do not say: the shape of an error body (`{"err": ..., "ECODE": ...}` and its codes), the task id format, the `url` of a task, a closed task's status
name ("complete"), the 404 for an unknown list or task, the 400 for a status the list does not have, and that a webhook delivery is made synchronously.
`GET /list/{list_id}` answers the list's statuses with their `type` (open, custom, done, closed), as a free workspace's list answered on 2026-12-30.
"""
from __future__ import annotations

import hashlib
import hmac
import itertools
import json
import re
import secrets
import time
import urllib.error
import urllib.request
from typing import Any, Callable

from .fake_http import Answer, FakeHTTP, Seen

TOKEN = "stand-in-clickup-token"
PAGE_SIZE = 100


class FakeClickUp(FakeHTTP):
    def __init__(self, token: str = TOKEN, *, quota: int | None = None, window: float = 60.0, clock: Callable[[], float] = time.time):
        super().__init__()
        self.token, self.quota, self.window, self.clock = token, quota, window, clock
        self._stamps: list[float] = []
        self._ids = itertools.count(1)
        self.lists: dict[str, list[str]] = {}
        #: list id -> its statuses as (name, type); a list not named here has "to do" and "complete"
        self.statuses: dict[str, list[tuple[str, str]]] = {}
        self.tasks: dict[str, dict[str, Any]] = {}
        self.comments: dict[str, list[dict[str, Any]]] = {}
        self.webhooks: dict[str, dict[str, Any]] = {}
        #: The next n state changing requests are APPLIED and then their answer is dropped.
        self.lose_answers = 0

    # -- world
    def add_list(self, list_id: str = "901") -> str:
        self.lists.setdefault(list_id, [])
        return list_id

    def _statuses(self, list_id: str) -> list[tuple[str, str]]:
        return self.statuses.get(list_id, [("to do", "open"), ("complete", "closed")])

    @staticmethod
    def _error(status: int, message: str, ecode: str, headers: dict[str, str] | None = None) -> Answer:
        return status, headers or {}, {"err": message, "ECODE": ecode}

    def _handle(self, seen: Seen):
        result = super()._handle(seen)
        if self.lose_answers and seen.method in ("POST", "PUT") and result[0] < 300 and result[0] != 0:
            self.lose_answers -= 1
            return 0, {}, b"", True
        return result

    # -- routing
    def answer(self, seen: Seen) -> Answer:
        if seen.headers.get("authorization") != self.token:
            return self._error(401, "Token invalid", "OAUTH_025")
        if self.quota is not None:
            now = self.clock()
            self._stamps = [t for t in self._stamps if now - t < self.window]
            self._stamps.append(now)
            if len(self._stamps) > self.quota:
                reset = int(self._stamps[0] + self.window) + 1
                return self._error(429, "Rate limit reached", "APP_002", {"X-RateLimit-Limit": str(self.quota), "X-RateLimit-Remaining": "0", "X-RateLimit-Reset": str(reset)})
        try:
            body = json.loads(seen.body.decode("utf-8")) if seen.body else {}
        except ValueError:
            return self._error(400, "Invalid JSON", "INPUT_001")
        path = seen.path
        if path == "/user" and seen.method == "GET":
            return 200, {}, {"user": {"id": 1, "username": "Stand-in User", "email": "standin@example.com"}}
        m = re.fullmatch(r"/list/([^/]+)", path)
        if m and seen.method == "GET":
            if m.group(1) not in self.lists:
                return self._error(404, "List ID invalid", "ITEM_001")
            return 200, {}, {"id": m.group(1), "statuses": [{"status": name, "type": kind} for name, kind in self._statuses(m.group(1))]}
        m = re.fullmatch(r"/list/([^/]+)/task", path)
        if m:
            return self._create_task(m.group(1), body) if seen.method == "POST" else self._list_tasks(m.group(1), seen) if seen.method == "GET" else self._error(405, "Method not allowed", "APP_001")
        m = re.fullmatch(r"/task/([^/]+)", path)
        if m and seen.method == "PUT":
            return self._update_task(m.group(1), body)
        if m and seen.method == "GET":
            task = self.tasks.get(m.group(1))
            return (200, {}, task) if task else self._error(404, "Task not found", "ITEM_013")
        m = re.fullmatch(r"/task/([^/]+)/comment", path)
        if m and seen.method == "POST":
            return self._comment(m.group(1), body)
        m = re.fullmatch(r"/team/([^/]+)/webhook", path)
        if m and seen.method == "POST":
            return self._create_webhook(m.group(1), body)
        return self._error(404, "Route not found", "APP_001")

    # -- tasks
    def _create_task(self, list_id: str, body: dict[str, Any]) -> Answer:
        if list_id not in self.lists:
            return self._error(404, "List ID invalid", "ITEM_001")
        if not isinstance(body.get("name"), str) or not body["name"].strip():
            return self._error(400, "Task name invalid", "INPUT_005")
        tid = "86s%05d" % next(self._ids)
        task = {"id": tid, "name": body["name"], "description": body.get("description", ""), "status": {"status": body.get("status") or "to do"},
                "priority": body.get("priority"), "tags": [{"name": t} for t in body.get("tags") or []], "assignees": body.get("assignees") or [], "list": {"id": list_id},
                "url": "https://app.clickup.com/t/%s" % tid, "date_closed": None}
        self.tasks[tid] = task
        self.lists[list_id].append(tid)
        return 200, {}, task

    def _list_tasks(self, list_id: str, seen: Seen) -> Answer:
        if list_id not in self.lists:
            return self._error(404, "List ID invalid", "ITEM_001")
        try:
            page = int(seen.query.get("page", "0"))
        except ValueError:
            return self._error(400, "page invalid", "INPUT_001")
        wanted = [t.lower() for t in seen.query_all.get("tags[]", [])]
        include_closed = seen.query.get("include_closed") == "true"
        rows = []
        for tid in self.lists[list_id]:
            task = self.tasks[tid]
            if (task["status"]["status"], "closed") in self._statuses(list_id) and not include_closed:
                continue
            names = {t["name"].lower() for t in task["tags"]}
            if wanted and not all(w in names for w in wanted):
                continue
            rows.append(task)
        chunk = rows[page * PAGE_SIZE:(page + 1) * PAGE_SIZE]
        return 200, {}, {"tasks": chunk}

    def _update_task(self, tid: str, body: dict[str, Any]) -> Answer:
        task = self.tasks.get(tid)
        if task is None:
            return self._error(404, "Task not found", "ITEM_013")
        for key in ("name", "description", "priority", "assignees"):
            if key in body:
                task[key] = body[key]
        if "status" in body:
            if body["status"] not in [name for name, _ in self._statuses(task["list"]["id"])]:
                return self._error(400, "Status not found", "CRTSK_001")
            task["status"] = {"status": body["status"]}
        return 200, {}, task

    def _comment(self, tid: str, body: dict[str, Any]) -> Answer:
        if tid not in self.tasks:
            return self._error(404, "Task not found", "ITEM_013")
        if not isinstance(body.get("comment_text"), str) or not body["comment_text"]:
            return self._error(400, "Comment text invalid", "INPUT_001")
        comment = {"id": str(next(self._ids)), "hist_id": secrets.token_hex(8), "date": int(self.clock() * 1000), "text": body["comment_text"]}
        self.comments.setdefault(tid, []).append(comment)
        return 200, {}, {"id": comment["id"], "hist_id": comment["hist_id"], "date": comment["date"]}

    # -- webhooks
    def _create_webhook(self, team_id: str, body: dict[str, Any]) -> Answer:
        if not body.get("endpoint") or not isinstance(body.get("events"), list):
            return self._error(400, "endpoint and events are required", "INPUT_001")
        wid = "wh-%04d" % next(self._ids)
        hook = {"id": wid, "userid": 1, "team_id": team_id, "endpoint": body["endpoint"], "events": body["events"], "secret": secrets.token_hex(32), "health": {"status": "active"}}
        self.webhooks[wid] = hook
        return 200, {}, {"id": wid, "webhook": hook}

    def deliver(self, webhook_id: str, event: str, history_items: list[dict[str, Any]], *, task_id: str | None = None, secret: str | None = None, signature: str | None = None) -> int:
        """ClickUp's side of a delivery. Returns the HTTP status the receiver answered with. The body is serialised once and signed as those exact bytes."""
        hook = self.webhooks[webhook_id]
        payload: dict[str, Any] = {"webhook_id": webhook_id, "event": event, "history_items": history_items}
        if task_id:
            payload["task_id"] = task_id
        raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        sig = signature if signature is not None else hmac.new((secret or hook["secret"]).encode(), raw, hashlib.sha256).hexdigest()
        request = urllib.request.Request(hook["endpoint"], data=raw, method="POST", headers={"X-Signature": sig, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=10) as resp:  # nosec - the endpoint is the test's own receiver on loopback
                return resp.status
        except urllib.error.HTTPError as err:
            return err.code
