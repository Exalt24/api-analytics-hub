"""A stand-in Linear GraphQL server, written from the pages saved in docs/vendor-contract/linear (read 2026-12-01). It is not Linear.

It is not a GraphQL engine: it reads the OPERATION NAME of the request (`query FindIssues ...`) and answers the dozen operations app/orchestration/linear.py sends, with the shapes those pages and
the schema saved beside them describe. What it speaks:

  * `Authorization: <key>` WITHOUT "Bearer" (a Bearer key is answered 400 INPUT_ERROR as the real API did when this was written, a missing or wrong key is 401 AUTHENTICATION_ERROR);
  * the rate limit headers on every 200 (`X-RateLimit-Requests-Limit`, `-Remaining`, `-Reset` in epoch milliseconds), a request quota (`quota` requests per `window` seconds) that answers 429 with
    `Retry-After` and `errors[0].extensions.code` RATELIMITED, and `force_budget` to make the next answers say a budget is spent;
  * `errors` with `data: null` and HTTP 200 for a thing that does not exist ("Entity not found: Issue"), which the real API did;
  * issues, labels (a label name is unique inside a team), comments, workflow states (a new team has Backlog, Todo, In Progress, Done, Canceled, Duplicate with the types the real one reported),
    `issueUpdate` by state id, `issueDelete`, `webhookCreate` (the secret is taken from the input, an https URL is required unless `allow_loopback`) and `webhookDelete`;
  * `emit_issue_event` plays Linear's side of a delivery: a body shaped like the page's payload (`action`, `type`, `data`, `url`, `createdAt`, `organizationId`, `webhookTimestamp`, `webhookId`) with
    `Linear-Delivery`, `Linear-Event`, `Linear-Signature` (hex HMAC SHA256 of the raw body under the secret) and `Linear-Timestamp` headers.

INVENTED by this stand-in, because the saved pages do not say: the numbers in ids, the identifier counter (ORC-1, ORC-2 ...), cursors (`c<offset>`), the text of a duplicate label error, that a comment
needs an existing issue, and what `issueDelete` leaves behind (here the issue is gone).
"""
from __future__ import annotations

import hashlib
import hmac
import itertools
import json
import re
import threading
import time
import urllib.error
import urllib.request
from typing import Any

from .fake_http import Answer, FakeHTTP, Seen

KEY = "lin_api_stand_in_key_0000000000000000000000"
DEFAULT_STATES = [("Backlog", "backlog"), ("Todo", "unstarted"), ("In Progress", "started"), ("Done", "completed"), ("Canceled", "canceled"), ("Duplicate", "canceled")]
OPERATION = re.compile(r"^\s*(?:query|mutation)\s+(\w+)")


def _error(status: int, message: str, code: str, headers: dict[str, str] | None = None) -> Answer:
    return status, headers or {}, {"errors": [{"message": message, "extensions": {"code": code}}]}


class FakeLinear(FakeHTTP):
    def __init__(self, key: str = KEY, *, quota: int | None = None, window: float = 3600.0, retry_after: int = 11, allow_loopback: bool = True, limit: int = 2500, auto_deliver: bool = False):
        super().__init__()
        self.key = key
        self.quota, self.window, self.retry_after, self.allow_loopback, self.limit, self.auto_deliver = quota, window, retry_after, allow_loopback, limit, auto_deliver
        self._stamps: list[float] = []
        self._ids = itertools.count(1)
        self._numbers = itertools.count(1)
        self.org = {"id": "org-1", "urlKey": "stand-in-lab", "name": "Stand-in Lab"}
        self.team_id = "team-1"
        self.states = [{"id": "state-%d" % i, "name": n, "type": t, "position": float(i)} for i, (n, t) in enumerate(DEFAULT_STATES, 1)]
        self.labels: dict[str, dict[str, Any]] = {}
        self.issues: dict[str, dict[str, Any]] = {}
        self.comments: dict[str, list[dict[str, Any]]] = {}
        self.webhooks: dict[str, dict[str, Any]] = {}
        #: The next n state changing requests are APPLIED and then their answer is dropped, so the caller cannot tell whether they happened.
        self.lose_answers = 0
        #: When set (for example "CreateIssue"), only a mutation of that name loses its answer; otherwise any mutation can.
        self.lose_on: str | None = None
        #: (remaining, reset_epoch_ms) the next 200 answers carry, until cleared with None; used to say a budget is spent.
        self.force_budget: tuple[int, int] | None = None

    # -- world
    def _id(self, prefix: str) -> str:
        return "%s-%d" % (prefix, next(self._ids))

    def state_named(self, name: str) -> dict[str, Any]:
        return next(s for s in self.states if s["name"] == name)

    def issues_with_label(self, name: str) -> list[str]:
        ids = {i for i, label in self.labels.items() if label["name"] == name}
        return [g for g, issue in self.issues.items() if ids & set(issue["labelIds"])]

    def human_sets_state(self, issue_id: str, state_name: str) -> None:
        self.issues[issue_id]["stateId"] = self.state_named(state_name)["id"]

    def is_closed(self, issue_id: str) -> bool:
        return self._state(self.issues[issue_id])["type"] in ("completed", "canceled")

    def _state(self, issue: dict[str, Any]) -> dict[str, Any]:
        return next(s for s in self.states if s["id"] == issue["stateId"])

    def _issue_out(self, issue: dict[str, Any]) -> dict[str, Any]:
        s = self._state(issue)
        return {"id": issue["id"], "identifier": issue["identifier"], "title": issue["title"], "url": "https://linear.app/stand-in/issue/%s" % issue["identifier"],
                "state": {"id": s["id"], "name": s["name"], "type": s["type"]}}

    # -- the wire
    def _handle(self, seen: Seen):
        result = super()._handle(seen)
        wanted = re.escape(self.lose_on).encode() if self.lose_on else rb"\w+"
        if self.lose_answers and seen.method == "POST" and result[0] == 200 and re.search(rb'"query":\s*"\s*mutation\s+' + wanted + rb"\b", seen.body):
            self.lose_answers -= 1
            return 0, {}, b"", True
        return result

    def _budget_headers(self) -> dict[str, str]:
        now_ms = int(time.time() * 1000)
        if self.force_budget is not None:
            remaining, reset = self.force_budget
        else:
            remaining, reset = max(self.limit - len(self._stamps), 0), now_ms + int(self.window * 1000)
        return {"X-RateLimit-Requests-Limit": str(self.limit), "X-RateLimit-Requests-Remaining": str(remaining), "X-RateLimit-Requests-Reset": str(reset)}

    def answer(self, seen: Seen) -> Answer:
        if seen.path != "/graphql" or seen.method != "POST":
            return 404, {}, {"errors": [{"message": "Not found"}]}
        auth = seen.headers.get("authorization", "")
        if auth.lower().startswith("bearer "):
            return _error(400, "It looks like you're trying to use an API key as a Bearer token. Remove the Bearer prefix from the Authorization header.", "INPUT_ERROR")
        if auth != self.key:
            return _error(401, "Authentication required, not authenticated", "AUTHENTICATION_ERROR")
        if self.quota is not None:
            now = time.monotonic()
            self._stamps = [t for t in self._stamps if now - t < self.window]
            self._stamps.append(now)
            if len(self._stamps) > self.quota:
                return _error(429, "Rate limit exceeded", "RATELIMITED", {"Retry-After": str(self.retry_after)})
        try:
            body = json.loads(seen.body.decode("utf-8"))
            query, variables = body["query"], body.get("variables") or {}
        except (ValueError, KeyError):
            return _error(400, "Must provide query string.", "GRAPHQL_VALIDATION_FAILED")
        m = OPERATION.match(query)
        op = m.group(1) if m else ""
        handler = getattr(self, "op_" + op, None)
        if handler is None:
            return _error(400, "Cannot query field \"%s\" on type \"Query\"." % (op or "?"), "GRAPHQL_VALIDATION_FAILED")
        status, data = handler(variables)
        if status != 200:
            return 200, self._budget_headers(), data
        return 200, self._budget_headers(), {"data": data}

    # -- operations (each returns (200, data) or (200, an errors body))
    @staticmethod
    def _not_found(what: str) -> tuple[int, dict[str, Any]]:
        return 400, {"errors": [{"message": "Entity not found: %s" % what, "extensions": {"code": "INPUT_ERROR", "userError": True}}], "data": None}

    def op_Viewer(self, v: dict[str, Any]):
        return 200, {"viewer": {"id": "user-1", "organization": {"urlKey": self.org["urlKey"], "name": self.org["name"]}}}

    def op_FindTeam(self, v: dict[str, Any]):
        nodes = [{"id": self.team_id, "key": "ORC", "name": "Orchestration Lab"}] if v.get("key") == "ORC" else []
        return 200, {"teams": {"nodes": nodes}}

    def op_TeamStates(self, v: dict[str, Any]):
        if v.get("team") not in (self.team_id, "ORC"):
            return self._not_found("Team")
        return 200, {"team": {"id": self.team_id, "states": {"nodes": [dict(s) for s in self.states]}}}

    def op_FindLabel(self, v: dict[str, Any]):
        nodes = [{"id": i, "name": label["name"]} for i, label in self.labels.items() if label["name"] == v.get("name") and label["teamId"] == v.get("team")]
        return 200, {"issueLabels": {"nodes": nodes[:5]}}

    def op_CreateLabel(self, v: dict[str, Any]):
        inp = v.get("input") or {}
        name = inp.get("name")
        if not isinstance(name, str) or not 1 <= len(name) <= 80:
            return 400, {"errors": [{"message": "Argument Validation Error", "extensions": {"code": "INVALID_INPUT"}}], "data": None}
        if any(label["name"] == name and label["teamId"] == inp.get("teamId") for label in self.labels.values()):
            return 400, {"errors": [{"message": "Duplicate label name", "extensions": {"code": "INVALID_INPUT"}}], "data": None}
        gid = self._id("label")
        self.labels[gid] = {"name": name, "teamId": inp.get("teamId")}
        return 200, {"issueLabelCreate": {"success": True, "issueLabel": {"id": gid, "name": name}}}

    def op_CreateIssue(self, v: dict[str, Any]):
        inp = v.get("input") or {}
        if inp.get("teamId") != self.team_id:
            return self._not_found("Team")
        if not isinstance(inp.get("title"), str) or not inp["title"]:
            return 400, {"errors": [{"message": "Argument Validation Error", "extensions": {"code": "INVALID_INPUT"}}], "data": None}
        for lid in inp.get("labelIds") or []:
            if lid not in self.labels:
                return self._not_found("IssueLabel")
        gid = self._id("issue")
        issue = {"id": gid, "identifier": "ORC-%d" % next(self._numbers), "title": inp["title"], "description": inp.get("description", ""), "labelIds": list(inp.get("labelIds") or []),
                 "stateId": next(s for s in self.states if s["type"] == "backlog")["id"]}
        self.issues[gid] = issue
        self.comments[gid] = []
        self._announce(gid, "create")
        return 200, {"issueCreate": {"success": True, "issue": self._issue_out(issue)}}

    def op_UpdateIssue(self, v: dict[str, Any]):
        issue = self.issues.get(v.get("id", ""))
        if issue is None:
            return self._not_found("Issue")
        inp = v.get("input") or {}
        if "stateId" in inp:
            if inp["stateId"] not in {s["id"] for s in self.states}:
                return self._not_found("WorkflowState")
            issue["stateId"] = inp["stateId"]
        self._announce(issue["id"], "update")
        return 200, {"issueUpdate": {"success": True, "issue": self._issue_out(issue)}}

    def _announce(self, issue_id: str, action: str) -> None:
        """With `auto_deliver` on, Linear's side tells every enabled webhook about an Issue change, a moment after the answer (on its own thread, as the real service does not hold the request)."""
        if not self.auto_deliver:
            return
        event = self.issue_event(issue_id, action)
        hooks = [h for h, hook in self.webhooks.items() if hook["enabled"] and "Issue" in hook["resourceTypes"]]

        def send() -> None:
            for hook in hooks:
                if hook in self.webhooks:
                    self.deliver(hook, event)

        threading.Thread(target=send, daemon=True).start()

    def op_CreateComment(self, v: dict[str, Any]):
        inp = v.get("input") or {}
        if inp.get("issueId") not in self.issues:
            return self._not_found("Issue")
        if not isinstance(inp.get("body"), str) or not inp["body"]:
            return 400, {"errors": [{"message": "Argument Validation Error", "extensions": {"code": "INVALID_INPUT"}}], "data": None}
        cid = self._id("comment")
        self.comments[inp["issueId"]].append({"id": cid, "body": inp["body"]})
        return 200, {"commentCreate": {"success": True, "comment": {"id": cid}}}

    def op_DeleteIssue(self, v: dict[str, Any]):
        if v.get("id") not in self.issues:
            return self._not_found("Issue")
        del self.issues[v["id"]]
        return 200, {"issueDelete": {"success": True}}

    def op_Issue(self, v: dict[str, Any]):
        issue = self.issues.get(v.get("id", ""))
        if issue is None:
            return self._not_found("Issue")
        return 200, {"issue": self._issue_out(issue)}

    def op_FindIssues(self, v: dict[str, Any]):
        names = {i for i, label in self.labels.items() if label["name"] == v.get("label") and label["teamId"] == v.get("team")}
        hits = [self._issue_out(i) for i in self.issues.values() if names & set(i["labelIds"])]
        start = 0
        if v.get("after"):
            try:
                start = int(str(v["after"]).lstrip("c"))
            except ValueError:
                return 400, {"errors": [{"message": "Invalid cursor", "extensions": {"code": "INVALID_INPUT"}}], "data": None}
        page = hits[start:start + 50]
        more = start + 50 < len(hits)
        return 200, {"issues": {"nodes": page, "pageInfo": {"hasNextPage": more, "endCursor": "c%d" % (start + 50) if more else None}}}

    def op_CreateWebhook(self, v: dict[str, Any]):
        inp = v.get("input") or {}
        url = inp.get("url", "")
        if not url.startswith("https://") and not (self.allow_loopback and url.startswith("http://127.0.0.1")):
            return 400, {"errors": [{"message": "url must be a public HTTPS URL", "extensions": {"code": "INVALID_INPUT"}}], "data": None}
        if not inp.get("teamId") and not inp.get("allPublicTeams"):
            return 400, {"errors": [{"message": "teamId or allPublicTeams is required", "extensions": {"code": "INVALID_INPUT"}}], "data": None}
        gid = self._id("hook")
        self.webhooks[gid] = {"id": gid, "url": url, "secret": inp.get("secret") or "generated-secret", "enabled": True, "resourceTypes": inp.get("resourceTypes") or []}
        return 200, {"webhookCreate": {"success": True, "webhook": {"id": gid, "enabled": True}}}

    def op_DeleteWebhook(self, v: dict[str, Any]):
        if v.get("id") not in self.webhooks:
            return self._not_found("Webhook")
        del self.webhooks[v["id"]]
        return 200, {"webhookDelete": {"success": True}}

    # -- Linear's side of a delivery
    def deliver(self, webhook_id: str, event: dict[str, Any], *, delivery_id: str | None = None, timestamp_ms: int | None = None, secret: str | None = None,
                signature: str | None = None, extra_headers: dict[str, str] | None = None) -> int:
        """POST one payload to the webhook's URL. Returns the status the receiver answered with. `event` gets `webhookTimestamp` and `webhookId` filled in unless already set."""
        hook = self.webhooks[webhook_id]
        stamp = timestamp_ms if timestamp_ms is not None else int(time.time() * 1000)
        payload = {"webhookTimestamp": stamp, "webhookId": webhook_id, "organizationId": self.org["id"], **event}
        raw = json.dumps(payload).encode("utf-8")
        sig = signature if signature is not None else hmac.new((secret or hook["secret"]).encode(), raw, hashlib.sha256).hexdigest()
        headers = {"Content-Type": "application/json; charset=utf-8", "Linear-Signature": sig, "Linear-Event": str(event.get("type", "")), "Linear-Timestamp": str(stamp),
                   "Linear-Delivery": delivery_id or self._id("delivery"), "User-Agent": "Linear-Webhook", **(extra_headers or {})}
        request = urllib.request.Request(hook["url"], data=raw, method="POST", headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=10) as resp:  # nosec - the target is the test's own receiver on loopback
                return resp.status
        except urllib.error.HTTPError as err:
            return err.code

    def issue_event(self, issue_id: str, action: str = "update") -> dict[str, Any]:
        """The payload Linear would send for an Issue change (the page's shape: action, type, actor, data, url, createdAt)."""
        issue = self.issues[issue_id]
        return {"action": action, "type": "Issue", "actor": {"id": "user-1", "type": "user", "name": "Stand-in User"},
                "data": {"id": issue_id, "identifier": issue["identifier"], "title": issue["title"], "stateId": issue["stateId"], "state": {k: self._state(issue)[k] for k in ("id", "name", "type")}},
                "url": "https://linear.app/stand-in/issue/%s" % issue["identifier"], "createdAt": "2026-12-01T10:00:00.000Z"}
