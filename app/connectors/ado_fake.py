"""A stand-in Azure DevOps Services server, written from the pages saved in docs/vendor-contract/azure-devops (read 2026-12-01). It is not Azure DevOps.

It speaks what those pages describe: HTTP Basic with an empty user name and the personal access token as the password; `POST /{project}/_apis/wit/workitems/${type}` with a JSON Patch body of
`add /fields/...` operations (media type `application/json-patch+json`); `PATCH /_apis/wit/workitems/{id}`; `POST /{project}/_apis/wit/wiql` with a `CONTAINS` tag clause and `$top`;
`GET` and `PATCH /{project}/_apis/pipelines/approvals`; `GET /{project}/_apis/pipelines/checks/configurations`; and the build timeline and one log. A `Retry-After` can be sent on an
ordinary 200, which the rate limit page says Azure DevOps does before it delays a caller.

INVENTED by this stand-in, because the saved pages do not say: that a rejected token answers 203 with an HTML page (it is widely reported, and is NOT on a saved page, so the client's HTML check is
a guess until a real organization answers), the status for a wrong media type (415) and for a missing title (400), the work item's initial state `New`, the refusal for a requester who approves their
own run (400), and the text of every error.
"""
from __future__ import annotations

import base64
import itertools
import json
import re
from typing import Any

from .fake_http import Answer, FakeHTTP, Seen

PAT = "stand-in-ado-pat"
HTML_SIGN_IN = b"<html><head><title>Azure DevOps Services | Sign In</title></head><body>Sign in</body></html>"


class FakeAdo(FakeHTTP):
    def __init__(self, pat: str = PAT, *, project: str = "demo", user: str = "owner@example.test", initial_state: str = "New"):
        super().__init__()
        self.pat, self.project, self.user, self.initial_state = pat, project, user, initial_state
        self._ids = itertools.count(1)
        self.items: dict[int, dict[str, Any]] = {}
        self.history: dict[int, list[str]] = {}
        self.approvals: dict[str, dict[str, Any]] = {}
        self.checks: list[dict[str, Any]] = []
        self.records: list[dict[str, Any]] = []
        self.logs: dict[int, str] = {}
        self.retry_after_on_ok: str | None = None
        self.separation = True
        #: The next n state changing requests are APPLIED and then their answer is dropped, so the caller cannot tell whether they happened.
        self.lose_answers = 0

    def add_approval(self, approval_id: str, requester: str, approver: str | None = None) -> None:
        self.approvals[approval_id] = {"id": approval_id, "status": "pending", "requester": requester, "approver": approver or self.user}

    def _handle(self, seen: Seen):
        result = super()._handle(seen)
        if self.lose_answers and seen.method in ("POST", "PUT", "PATCH") and not seen.path.endswith("/wiql") and result[0] < 300 and result[0] != 0:
            self.lose_answers -= 1
            return 0, {}, b"", True
        return result

    def answer(self, seen: Seen) -> Answer:
        want = "Basic " + base64.b64encode((":" + self.pat).encode()).decode()
        if seen.headers.get("authorization") != want:
            return 203, {"Content-Type": "text/html"}, HTML_SIGN_IN
        status, headers, body = self._route(seen)
        if status == 200 and self.retry_after_on_ok:
            headers = {**headers, "Retry-After": self.retry_after_on_ok}
        return status, headers, body

    @staticmethod
    def _error(status: int, message: str) -> Answer:
        return status, {}, {"message": message}

    def _route(self, seen: Seen) -> Answer:
        path, m = seen.path, None
        if (m := re.fullmatch(r"/([^/]+)/_apis/wit/workitems/\$([A-Za-z ]+)", path)) and seen.method == "POST":
            return self._create(m.group(2), seen)
        if (m := re.fullmatch(r"/_apis/wit/workitems/(\d+)", path)):
            item = self.items.get(int(m.group(1)))
            if item is None:
                return self._error(404, "TF401232: Work item %s does not exist" % m.group(1))
            if seen.method == "PATCH":
                return self._patch(int(m.group(1)), seen)
            return 200, {}, item
        if (m := re.fullmatch(r"/([^/]+)/_apis/wit/wiql", path)) and seen.method == "POST":
            return self._wiql(seen)
        if (m := re.fullmatch(r"/([^/]+)/_apis/pipelines/approvals", path)):
            return self._approvals(seen)
        if re.fullmatch(r"/([^/]+)/_apis/pipelines/checks/configurations", path) and seen.method == "GET":
            return 200, {}, {"count": len(self.checks), "value": self.checks}
        if (m := re.fullmatch(r"/([^/]+)/_apis/build/builds/(\d+)/timeline", path)):
            return 200, {}, {"records": self.records}
        if (m := re.fullmatch(r"/([^/]+)/_apis/build/builds/(\d+)/logs/(\d+)", path)):
            return 200, {"Content-Type": "text/plain"}, self.logs.get(int(m.group(3)), "").encode("utf-8")
        return self._error(404, "no such route")

    def _create(self, wtype: str, seen: Seen) -> Answer:
        if "application/json-patch+json" not in seen.headers.get("content-type", ""):
            return self._error(415, "the body must be application/json-patch+json")
        fields = {}
        for op in json.loads(seen.body.decode("utf-8")):
            if op.get("op") == "add" and str(op.get("path", "")).startswith("/fields/"):
                fields[op["path"][len("/fields/"):]] = op["value"]
        if not fields.get("System.Title"):
            return self._error(400, "TF401320: Rule Error for field Title. Error code: Required")
        wid = next(self._ids)
        fields.setdefault("System.State", self.initial_state)
        fields["System.WorkItemType"] = wtype
        self.items[wid] = {"id": wid, "rev": 1, "fields": fields, "url": "%s/_apis/wit/workItems/%d" % (self.url, wid)}
        return 200, {}, self.items[wid]

    def _patch(self, wid: int, seen: Seen) -> Answer:
        if "application/json-patch+json" not in seen.headers.get("content-type", ""):
            return self._error(415, "the body must be application/json-patch+json")
        item = self.items[wid]
        for op in json.loads(seen.body.decode("utf-8")):
            name = str(op.get("path", ""))[len("/fields/"):]
            if name == "System.History":
                self.history.setdefault(wid, []).append(op["value"])
            else:
                item["fields"][name] = op["value"]
        item["rev"] += 1
        return 200, {}, item

    def _wiql(self, seen: Seen) -> Answer:
        query = json.loads(seen.body.decode("utf-8")).get("query", "")
        tag = re.search(r"\[System\.Tags\] CONTAINS '((?:[^']|'')*)'", query)
        if not tag:
            return self._error(400, "TF51005: the query is not one this stand-in understands")
        wanted = tag.group(1).replace("''", "'")
        hits = [i for i in sorted(self.items, reverse=True) if wanted in [t.strip() for t in str(self.items[i]["fields"].get("System.Tags", "")).split(";")]]
        top = int(seen.query.get("$top", "0") or 0)
        hits = hits[:top] if top else hits
        return 200, {}, {"queryType": "flat", "workItems": [{"id": i, "url": self.items[i]["url"]} for i in hits]}

    def _approvals(self, seen: Seen) -> Answer:
        if seen.method == "GET":
            state = seen.query.get("state")
            rows = [self._approval_json(a) for a in self.approvals.values() if not state or a["status"] == state]
            return 200, {}, {"count": len(rows), "value": rows}
        if seen.method == "PATCH":
            out = []
            for upd in json.loads(seen.body.decode("utf-8")):
                a = self.approvals.get(upd.get("approvalId"))
                if a is None:
                    return self._error(404, "the approval does not exist")
                if self.separation and a["requester"] == self.user:
                    return self._error(400, "the requester cannot approve their own run")
                a["status"], a["comment"] = upd["status"], upd.get("comment", "")
                out.append(self._approval_json(a))
            return 200, {}, {"count": len(out), "value": out}
        return self._error(405, "method")

    @staticmethod
    def _approval_json(a: dict[str, Any]) -> dict[str, Any]:
        return {"id": a["id"], "status": a["status"], "steps": [{"assignedApprover": {"uniqueName": a["approver"]}, "status": a["status"], "comment": a.get("comment", "")}]}
