"""A client for the parts of ClickUp's API v2 a shipping flow needs: tasks, comments, a webhook, and the check of a webhook's signature.

Written from the pages saved in docs/vendor-contract/clickup (read 2026-12-10; Get Task 2027-01-01).

  * Authentication: a personal token is sent as `Authorization: {personal_token}`, with no `Bearer` word (the authentication page). An OAuth token is not handled here.
  * Rate limit: "The ClickUp API applies rate limits per token" (100 a minute on the Free, Unlimited and Business plans); a 429 carries `X-RateLimit-Reset`, "Time when the rate limit will reset, in
    Unix timestamp format". The client waits until that moment (`now` is injected so a test can fix it), capped by `max_wait`.
  * Create: `POST /list/{list_id}/task`, update: `PUT /task/{task_id}`, comment: `POST /task/{task_id}/comment` (`comment_text`), find: `GET /list/{list_id}/task` with `tags[]` and `page` ("Page to fetch
    (starts at 0)", "Responses are limited to 100 tasks per page"). The pages document NO idempotency key for a create, so a create is never resent after a 5xx or a lost answer (OutcomeUnknown) and
    `ensure_task` looks for the task by its tag first.
  * Webhook: `POST /team/{team_id}/webhook` returns a secret; each delivery carries `X-Signature`, "created by hashing the request body using the provided secret and the SHA-256 algorithm", "always
    digested in hexadecimal format"; "Use {{webhook_id}}:{{history_item_id}} as an idempotency key".
"""
from __future__ import annotations

import hashlib
import hmac
import json
import time
from typing import Any, Callable, Iterator, Mapping

import httpx

from . import http
from .errors import ApiError, UnreadableAnswer
from .webhook import MAX_BODY, Reply

DEFAULT_BASE = "https://api.clickup.com/api/v2"
#: "Responses are limited to 100 tasks per page" and pages start at 0. The guard against a listing that never ends.
MAX_PAGES = 50
#: "Responses are limited to 100 tasks per page": a page of fewer is the last.
PAGE_SIZE = 100


def sign(secret: str, body: bytes) -> str:
    """The `X-Signature` of a delivery: hex SHA-256 HMAC of the raw body under the webhook's secret."""
    return hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()


def verify_signature(secret: str, body: bytes, header: str | None) -> bool:
    """Constant time check of an `X-Signature` over the RAW bytes (a re-serialised body can differ by a space and fail)."""
    return bool(header) and hmac.compare_digest(sign(secret, body), header.strip().lower())


def idempotency_key(event: Mapping[str, Any]) -> list[str]:
    """`{webhook_id}:{history_item_id}` for each history item of a delivery, the key the webhooks page names. A delivery with no history item (a list event) falls back to a hash of its body."""
    webhook = str(event.get("webhook_id", ""))
    items = event.get("history_items") or []
    keys = ["%s:%s" % (webhook, item.get("id")) for item in items if isinstance(item, dict) and item.get("id")]
    return keys or ["%s:%s" % (webhook, hashlib.sha256(json.dumps(event, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest())]


class ClickUpClient:
    def __init__(self, token: str, base_url: str = DEFAULT_BASE, *, transport: httpx.BaseTransport | None = None, sleep: Callable[[float], None] = time.sleep,
                 now: Callable[[], float] = time.time, max_retries: int = 4, max_wait: float = 60.0, timeout: float = 20.0):
        if not token:
            raise ValueError("a ClickUp token is required")
        self._client = httpx.Client(base_url=base_url.rstrip("/"), transport=transport, timeout=timeout, headers={"Authorization": token, "Accept": "application/json"})
        self._sleep, self._now, self._max_retries, self._max_wait = sleep, now, max_retries, max_wait

    def close(self) -> None:
        self._client.close()

    def _wait_until_reset(self, response: httpx.Response) -> float | None:
        reset = response.headers.get("X-RateLimit-Reset")
        try:
            return max(0.0, float(reset) - self._now()) if reset else None
        except ValueError:
            return None

    def _call(self, method: str, path: str, *, params: dict[str, Any] | None = None, body: dict[str, Any] | None = None) -> Any:
        kwargs: dict[str, Any] = {"params": params}
        if body is not None:
            kwargs["json"] = body
        response = http.send(self._client, method, path, sleep=self._sleep, max_retries=self._max_retries, max_wait=self._max_wait, wait_from=self._wait_until_reset, **kwargs)
        try:
            data = response.json()
        except ValueError as exc:
            raise UnreadableAnswer(response.status_code, ["the answer is not JSON"]) from exc
        if not isinstance(data, dict):
            raise UnreadableAnswer(response.status_code, ["the answer is not an object"])
        return data

    # -- reads
    def me(self) -> dict[str, Any]:
        """GET /user, the authorised user: the one harmless read that proves a token works."""
        return self._call("GET", "/user").get("user", {})

    def closed_status(self, list_id: str) -> str | None:
        """GET /list/{list_id}: the name of the status that closes a task there. Each list names its own statuses, so "complete" is not one every list has."""
        statuses = self._call("GET", "/list/%s" % list_id).get("statuses") or []
        return next((str(s["status"]) for s in statuses if s.get("type") == "closed"), None)

    def open_status(self, list_id: str) -> str | None:
        """The name of the status a new task starts in on that list."""
        statuses = self._call("GET", "/list/%s" % list_id).get("statuses") or []
        return next((str(s["status"]) for s in statuses if s.get("type") == "open"), None)

    def get_task(self, task_id: str) -> dict[str, Any] | None:
        """GET /task/{task_id}: the task as it is now, or None when ClickUp no longer has it (a person deleted it)."""
        try:
            return self._call("GET", "/task/%s" % task_id)
        except ApiError as exc:
            if exc.status == 404:
                return None
            raise

    def iter_tasks(self, list_id: str, *, tags: list[str] | None = None, include_closed: bool = False) -> Iterator[dict[str, Any]]:
        params: dict[str, Any] = {"include_closed": "true" if include_closed else "false"}
        if tags:
            params["tags[]"] = tags
        for page in range(MAX_PAGES):
            data = self._call("GET", "/list/%s/task" % list_id, params={**params, "page": page})
            tasks = data.get("tasks") or []
            yield from tasks
            if len(tasks) < PAGE_SIZE:  # the page does not name a last page, so a short page is the end
                return
        raise ApiError(200, ["the task listing never ended after %d pages" % MAX_PAGES])

    def find_task_by_tag(self, list_id: str, tag: str) -> dict[str, Any] | None:
        for task in self.iter_tasks(list_id, tags=[tag], include_closed=True):
            return task
        return None

    # -- writes
    def create_task(self, list_id: str, name: str, *, description: str | None = None, status: str | None = None, priority: int | None = None, tags: list[str] | None = None,
                    assignees: list[int] | None = None, due_date_ms: int | None = None, custom_fields: list[dict[str, Any]] | None = None, notify_all: bool = False) -> dict[str, Any]:
        """POST /list/{list_id}/task. Never resent by this client after a 5xx or a lost answer."""
        if not name:
            raise ValueError("a task needs a name")
        body: dict[str, Any] = {"name": name, "notify_all": notify_all}
        for key, value in (("description", description), ("status", status), ("priority", priority), ("tags", tags), ("assignees", assignees), ("due_date", due_date_ms),
                           ("custom_fields", custom_fields)):
            if value is not None:
                body[key] = value
        return self._call("POST", "/list/%s/task" % list_id, body=body)

    def ensure_task(self, list_id: str, tag: str, name: str, **fields: Any) -> tuple[dict[str, Any], bool]:
        """One task per tag: find it, else create it carrying the tag. Returns (task, created). This is the idempotency the create call itself does not offer."""
        found = self.find_task_by_tag(list_id, tag)
        if found is not None:
            return found, False
        tags = list(fields.pop("tags", None) or [])
        if tag not in tags:
            tags.append(tag)
        return self.create_task(list_id, name, tags=tags, **fields), True

    def update_task(self, task_id: str, **fields: Any) -> dict[str, Any]:
        """PUT /task/{task_id} with any of name, description, status, priority, due_date, assignees."""
        if not fields:
            raise ValueError("nothing to update")
        return self._call("PUT", "/task/%s" % task_id, body=fields)

    def add_comment(self, task_id: str, text: str, *, notify_all: bool = False) -> dict[str, Any]:
        if not text:
            raise ValueError("a comment needs text")
        return self._call("POST", "/task/%s/comment" % task_id, body={"comment_text": text, "notify_all": notify_all})

    def create_webhook(self, team_id: str, endpoint: str, events: list[str], *, list_id: str | None = None) -> dict[str, Any]:
        """POST /team/{team_id}/webhook: returns the webhook, whose `secret` signs every delivery. Keep it private; it is never logged here."""
        body: dict[str, Any] = {"endpoint": endpoint, "events": events}
        if list_id:
            body["list_id"] = list_id
        return self._call("POST", "/team/%s/webhook" % team_id, body=body)


class ClickUpWebhookReceiver:
    """Receives deliveries at /hooks/clickup/<hook_id> (`webhook.serve(receiver, prefix="clickup")`): signature over the raw body first, then each history item handled once.

    The page's idempotency key is `{webhook_id}:{history_item_id}`; a delivery whose items were all handled before is answered 200 and handled again by nobody. A handler that raises is answered 500 so
    ClickUp delivers again, and the key is only recorded after the handler returned. The pages do not say how ClickUp retries a failed delivery (UNSTATED).
    """

    def __init__(self, hook_id: str, secret: str, handler: Callable[[dict[str, Any]], None]):
        self.hook_id, self.secret, self.handler = hook_id, secret, handler
        self.handled: set[str] = set()
        self.refused: list[str] = []

    def handle(self, hook_id: str, headers: Mapping[str, str], body: bytes) -> Reply:
        h = {k.lower(): v for k, v in headers.items()}
        if hook_id != self.hook_id:
            self.refused.append("unknown_hook")
            return Reply(404)
        if len(body) > MAX_BODY:
            self.refused.append("too_large")
            return Reply(413)
        if not verify_signature(self.secret, body, h.get("x-signature")):
            self.refused.append("bad_signature")
            return Reply(401)
        try:
            event = json.loads(body.decode("utf-8"))
            if not isinstance(event, dict) or not event.get("event"):
                raise ValueError("not an event")
        except (ValueError, UnicodeDecodeError):
            self.refused.append("malformed")
            return Reply(400)
        keys = idempotency_key(event)
        if all(k in self.handled for k in keys):
            return Reply(200)
        try:
            self.handler(event)
        except Exception:  # noqa: BLE001 - any handler failure asks ClickUp to deliver again
            return Reply(500)
        self.handled.update(keys)
        return Reply(200)
