"""A stand-in Jira Cloud server, written from Atlassian's OpenAPI description of the platform API and the pages saved in docs/vendor-contract/jira (read 2026-12-30). It is not Jira.

What it speaks, for the operations app/orchestration/jira.py sends:

  * HTTP Basic with email and API token; anything else is 401 with `errorMessages`;
  * `POST /rest/api/3/issue` (201 with `id`, `key`, `self`; 400 with `errors` naming the field for an unknown project or issue type, a missing or over long summary, a label with a space, or a
    description that is not an Atlassian Document Format document);
  * `GET /rest/api/3/issue/{idOrKey}` (404 for one that is not there), `POST .../comment` (ADF only), `GET .../transitions` and `POST .../transitions` (204; 400 for a transition not on offer);
  * `POST /rest/api/3/search/jql` with `nextPageToken` and `isLast`, only the requested `fields`, a 400 for a query with no restriction, and `index_lag`: a new issue stays out of the next n
    searches, the way the page warns that "recent updates might not be immediately visible";
  * a three status workflow (To Do in category `new`, In Progress in `indeterminate`, Done in `done`), and `deliver` plays Jira's side of a webhook with `X-Hub-Signature`.

INVENTED by this stand-in, because the documents do not say: the ids and keys, the page token format (`p<offset>`), the wording of the error messages, the JQL it can read (`project = "K" AND
labels = "x" ORDER BY created DESC` and its two halves alone, not JQL), and the status and transition ids.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import itertools
import json
import re
import urllib.error
import urllib.request
import uuid
from typing import Any

from .fake_http import Answer, FakeHTTP, Seen

EMAIL = "ci@example.test"
TOKEN = "stand-in-api-token"
STATUSES = {"To Do": ("10000", "new"), "In Progress": ("10001", "indeterminate"), "Done": ("10002", "done")}
TRANSITIONS = {"11": "To Do", "21": "In Progress", "31": "Done"}
ISSUE_TYPES = ("Bug", "Task", "Story")
CLAUSE = re.compile(r'^\s*(project|labels)\s*=\s*"([^"]*)"\s*$', re.I)


def _error(status: int, messages: list[str] | None = None, errors: dict[str, str] | None = None) -> Answer:
    return status, {}, {"errorMessages": messages or [], "errors": errors or {}}


def is_adf(value: Any) -> bool:
    if not (isinstance(value, dict) and value.get("type") == "doc" and value.get("version") == 1 and isinstance(value.get("content"), list)):
        return False
    for block in value["content"]:
        for node in block.get("content", []):
            if node.get("type") == "text" and not node.get("text"):
                return False
    return True


def text_of(doc: dict[str, Any]) -> str:
    """The words of an ADF document, a newline for each hardBreak and a blank line between paragraphs."""
    return "\n\n".join("".join("\n" if n["type"] == "hardBreak" else n.get("text", "") for n in block.get("content", [])) for block in doc.get("content", []))


class FakeJira(FakeHTTP):
    def __init__(self, email: str = EMAIL, token: str = TOKEN, *, project_key: str = "OPS", index_lag: int = 0, page_cap: int = 100):
        super().__init__()
        self.auth = "Basic " + base64.b64encode(("%s:%s" % (email, token)).encode("utf-8")).decode("ascii")
        self.project_key, self.index_lag, self.page_cap = project_key, index_lag, page_cap
        self.issues: dict[str, dict[str, Any]] = {}
        #: Which transitions each status offers (ids). The default workflow lets any status reach any other.
        self.workflow: dict[str, list[str]] = {name: [t for t, to in TRANSITIONS.items() if to != name] for name in STATUSES}
        self._ids = itertools.count(10001)
        self._numbers = itertools.count(1)
        self._searches = 0
        #: The next n state changing requests are APPLIED and then their answer is dropped, so the caller cannot tell whether they happened.
        self.lose_answers = 0

    # -- world, as a person would change it
    def set_status(self, issue_id: str, name: str) -> None:
        self.issues[issue_id]["status"] = name

    def delete(self, issue_id: str) -> None:
        del self.issues[issue_id]

    def issues_with_label(self, label: str) -> list[str]:
        return [i for i, issue in self.issues.items() if label in issue["labels"]]

    def _find(self, id_or_key: str) -> str | None:
        if id_or_key in self.issues:
            return id_or_key
        return next((i for i, issue in self.issues.items() if issue["key"] == id_or_key), None)

    def _status(self, name: str) -> dict[str, Any]:
        sid, category = STATUSES[name]
        return {"id": sid, "name": name, "statusCategory": {"key": category}}

    def _bean(self, issue_id: str, fields: list[str]) -> dict[str, Any]:
        issue = self.issues[issue_id]
        every = {"summary": issue["summary"], "status": self._status(issue["status"]), "labels": issue["labels"], "description": issue["description"]}
        return {"id": issue_id, "key": issue["key"], "fields": {k: v for k, v in every.items() if k in fields}}

    # -- http
    def _handle(self, seen: Seen):
        result = super()._handle(seen)
        wrote = seen.method == "POST" and not seen.path.endswith("/search/jql") and result[0] in (201, 204)
        if self.lose_answers and wrote:
            self.lose_answers -= 1
            return 0, {}, b"", True
        return result

    def answer(self, seen: Seen) -> Answer:
        if seen.headers.get("authorization") != self.auth:
            return _error(401, ["Client must be authenticated to access this resource."])
        if not seen.path.startswith("/rest/api/3/"):
            return _error(404, ["Not found"])
        parts = seen.path[len("/rest/api/3/"):].split("/")
        body = json.loads(seen.body) if seen.body else {}
        if seen.method == "GET" and parts == ["myself"]:
            return 200, {}, {"accountId": "stand-in-account", "active": True}
        if seen.method == "POST" and parts == ["issue"]:
            return self._create(body.get("fields") or {})
        if seen.method == "POST" and parts == ["search", "jql"]:
            return self._search(body)
        if len(parts) in (2, 3) and parts[0] == "issue":
            issue_id = self._find(parts[1])
            if issue_id is None:
                return _error(404, ["Issue does not exist or you do not have permission to see it."])
            tail = parts[2] if len(parts) == 3 else ""
            if seen.method == "GET" and not tail:
                return 200, {}, self._bean(issue_id, seen.query.get("fields", "summary,status,labels,description").split(","))
            if seen.method == "POST" and tail == "comment":
                if not is_adf(body.get("body")):
                    return _error(400, errors={"comment": "Comment body is not valid!"})
                self.issues[issue_id]["comments"].append(text_of(body["body"]))
                return 201, {}, {"id": str(next(self._ids)), "body": body["body"]}
            offered = self.workflow[self.issues[issue_id]["status"]]
            if seen.method == "GET" and tail == "transitions":
                return 200, {}, {"transitions": [{"id": t, "name": TRANSITIONS[t], "to": self._status(TRANSITIONS[t])} for t in offered]}
            if seen.method == "POST" and tail == "transitions":
                wanted = str((body.get("transition") or {}).get("id"))
                if wanted not in offered:
                    return _error(400, ["It is not possible to perform this transition."])
                self.issues[issue_id]["status"] = TRANSITIONS[wanted]
                return 204, {}, b""
        return _error(404, ["Not found"])

    def _create(self, fields: dict[str, Any]) -> Answer:
        errors: dict[str, str] = {}
        if (fields.get("project") or {}).get("key") != self.project_key:
            errors["project"] = "valid project is required"
        if (fields.get("issuetype") or {}).get("name") not in ISSUE_TYPES:
            errors["issuetype"] = "Specify a valid issue type"
        summary = fields.get("summary")
        if not summary or "\n" in summary or len(summary) > 255:
            errors["summary"] = "Summary must be one line of 1 to 255 characters."
        if any(" " in label for label in fields.get("labels") or []):
            errors["labels"] = "A label cannot contain spaces."
        if "description" in fields and not is_adf(fields["description"]):
            errors["description"] = "Operation value must be an Atlassian Document (see the Atlassian Document Format)"
        if errors:
            return _error(400, errors=errors)
        issue_id, key = str(next(self._ids)), "%s-%d" % (self.project_key, next(self._numbers))
        self.issues[issue_id] = {"key": key, "summary": summary, "description": fields.get("description"), "labels": list(fields.get("labels") or []), "status": "To Do",
                                 "comments": [], "visible_after": self._searches + self.index_lag}
        return 201, {}, {"id": issue_id, "key": key, "self": "%s/rest/api/3/issue/%s" % (self.url, issue_id)}

    def _search(self, body: dict[str, Any]) -> Answer:
        jql = str(body.get("jql") or "")
        where = re.split(r"\border\s+by\b", jql, flags=re.I)[0].strip()
        clauses = [CLAUSE.match(c) for c in re.split(r"\band\b", where, flags=re.I)] if where else []
        if not clauses or not all(clauses):
            return _error(400, ["Unbounded JQL queries are not allowed here, or the query could not be read."])
        self._searches += 1
        hits = [i for i, issue in self.issues.items() if issue["visible_after"] < self._searches
                and all((issue["key"].split("-")[0] == c[2]) if c[1].lower() == "project" else (c[2] in issue["labels"]) for c in clauses)]
        hits.sort(key=int, reverse=True)
        start = int(str(body.get("nextPageToken") or "p0")[1:])
        size = min(int(body.get("maxResults") or 50), self.page_cap)
        chosen = hits[start:start + size]
        out: dict[str, Any] = {"issues": [self._bean(i, list(body.get("fields") or [])) for i in chosen], "isLast": start + size >= len(hits)}
        if not out["isLast"]:
            out["nextPageToken"] = "p%d" % (start + size)
        return 200, {}, out

    # -- Jira's side of a webhook
    def issue_event(self, issue_id: str, event: str = "jira:issue_updated", *, with_status: bool = True) -> dict[str, Any]:
        issue = self.issues.get(issue_id)
        fields = {"status": self._status(issue["status"])} if issue and with_status else {}
        return {"timestamp": 1606480436302, "webhookEvent": event, "issue": {"id": issue_id, "key": issue["key"] if issue else "OPS-0", "fields": fields}}

    @staticmethod
    def deliver(url: str, event: dict[str, Any], secret: str, *, identifier: str | None = None, signature: str | None = None) -> int:
        """POST one payload to a receiver. Returns the status it answered with."""
        raw = json.dumps(event).encode("utf-8")
        headers = {"Content-Type": "application/json", "X-Atlassian-Webhook-Identifier": identifier or str(uuid.uuid4()),
                   "X-Hub-Signature": signature if signature is not None else "sha256=" + hmac.new(secret.encode("utf-8"), raw, hashlib.sha256).hexdigest()}
        request = urllib.request.Request(url, data=raw, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status
        except urllib.error.HTTPError as exc:
            return exc.code
