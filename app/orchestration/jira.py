"""A client and a ticket sink for the parts of the Jira Cloud REST API v3 the failure to ticket flow needs.

Written from Atlassian's published OpenAPI description of the platform API and the pages saved in docs/vendor-contract/jira, and tested against the stand-in in app/connectors/jira_fake.py. It has not
been run against a Jira site.

What those documents say that shapes this code:

  * Authentication for a script is HTTP Basic with the account's email address and an API token.
  * `description` and a comment `body` take Atlassian Document Format, not a string, so `adf()` builds one.
  * Search is `POST /rest/api/3/search/jql`. It needs a bounded query, pages with `nextPageToken` until `isLast`, and returns only the fields that were asked for.
  * "Recent updates might not be immediately visible" in search results, so an issue whose create answer was lost may not be found for a moment. The flow waits out its 30 second lease before it
    looks, which narrows that window and does not close it.
  * A status is not set directly. An issue moves through a transition, and the transitions on offer depend on the status it is in and the project's workflow.
  * Rate limits answer 429 with `Retry-After`; the shared request loop waits exactly that long, and never resends a create whose answer was lost.
"""
from __future__ import annotations

import base64
import re
import time
from typing import Any, Callable, Iterator
from urllib.parse import quote, urlsplit

import httpx

from . import http
from .errors import OrchestrationError, UnreadableAnswer

API = "/rest/api/3"
PAGE = 50
MAX_PAGES = 40
SUMMARY_LIMIT = 255
#: The status category Jira gives every finished status, whatever the workflow calls it ("Done", "Released", "Won't do").
DONE = "done"
#: Where a reopened issue goes, in order of preference, by the status category the transition leads to.
REOPEN_CATEGORIES = ("new", "indeterminate")
PROJECT_KEY = re.compile(r"[A-Z][A-Z0-9_]{1,9}")
LOOPBACK = ("127.0.0.1", "localhost", "::1")


def adf(text: str) -> dict[str, Any]:
    """Plain text as an Atlassian Document Format document: a paragraph per blank-line block, a hardBreak between the lines inside one. A text node is never empty."""
    content: list[dict[str, Any]] = []
    for block in re.split(r"\n[ \t]*\n", text.replace("\r\n", "\n")):
        nodes: list[dict[str, Any]] = []
        for line in block.split("\n"):
            if not line:
                continue
            if nodes:
                nodes.append({"type": "hardBreak"})
            nodes.append({"type": "text", "text": line})
        if nodes:
            content.append({"type": "paragraph", "content": nodes})
    return {"type": "doc", "version": 1, "content": content or [{"type": "paragraph"}]}


def status_category(issue: dict[str, Any]) -> str:
    return str((((issue.get("fields") or {}).get("status") or {}).get("statusCategory") or {}).get("key") or "")


class JiraClient:
    def __init__(self, site_url: str, email: str, api_token: str, *, transport: httpx.BaseTransport | None = None, sleep: Callable[[float], None] = time.sleep,
                 max_retries: int = 4, max_wait: float = 60.0, timeout: float = 30.0):
        if not email or not api_token:
            raise ValueError("a Jira account email and an API token are both required")
        parts = urlsplit(site_url)
        if parts.scheme != "https" and not (parts.scheme == "http" and parts.hostname in LOOPBACK):
            raise ValueError("the site URL must be https: Basic auth would send the token in the clear")
        auth = base64.b64encode(("%s:%s" % (email, api_token)).encode("utf-8")).decode("ascii")
        self._client = httpx.Client(base_url=site_url.rstrip("/"), transport=transport, timeout=timeout,
                                    headers={"Authorization": "Basic " + auth, "Accept": "application/json"})
        self._sleep, self._max_retries, self._max_wait = sleep, max_retries, max_wait

    def close(self) -> None:
        self._client.close()

    def _call(self, method: str, path: str, *, json: Any = None, params: dict[str, Any] | None = None, idempotent: bool = False) -> Any:
        kwargs: dict[str, Any] = {}
        if json is not None:
            kwargs["json"] = json
        if params:
            kwargs["params"] = params
        response = http.send(self._client, method, API + path, sleep=self._sleep, max_retries=self._max_retries, max_wait=self._max_wait, idempotent=idempotent, **kwargs)
        if not response.content:
            return None
        try:
            return response.json()
        except ValueError as exc:
            raise UnreadableAnswer(response.status_code, ["the answer is not JSON"]) from exc

    def myself(self) -> dict[str, Any]:
        return self._call("GET", "/myself")

    def create_issue(self, project_key: str, summary: str, description: str, *, issue_type: str = "Bug", labels: list[str] | None = None) -> dict[str, Any]:
        """Never resent after an unknown answer (OutcomeUnknown)."""
        fields: dict[str, Any] = {"project": {"key": project_key}, "issuetype": {"name": issue_type},
                                  "summary": " ".join(summary.split())[:SUMMARY_LIMIT], "description": adf(description)}
        if labels:
            fields["labels"] = labels
        return self._call("POST", "/issue", json={"fields": fields})

    def get_issue(self, issue_id: str, fields: str = "status") -> dict[str, Any]:
        return self._call("GET", "/issue/%s" % quote(issue_id, safe=""), params={"fields": fields})

    def search(self, jql: str, fields: list[str], *, page_size: int = PAGE) -> Iterator[dict[str, Any]]:
        """Every issue a query matches, page by page. A POST that only reads, so it is retried like a GET."""
        token: str | None = None
        for _ in range(MAX_PAGES):
            body: dict[str, Any] = {"jql": jql, "fields": fields, "maxResults": page_size}
            if token:
                body["nextPageToken"] = token
            page = self._call("POST", "/search/jql", json=body, idempotent=True)
            yield from page.get("issues") or []
            token = page.get("nextPageToken")
            if page.get("isLast") or not token:
                return
        raise OrchestrationError("the search did not end after %d pages" % MAX_PAGES)

    def add_comment(self, issue_id: str, text: str) -> str:
        return str(self._call("POST", "/issue/%s/comment" % quote(issue_id, safe=""), json={"body": adf(text)})["id"])

    def transitions(self, issue_id: str) -> list[dict[str, Any]]:
        return list(self._call("GET", "/issue/%s/transitions" % quote(issue_id, safe="")).get("transitions") or [])

    def transition(self, issue_id: str, transition_id: str) -> None:
        self._call("POST", "/issue/%s/transitions" % quote(issue_id, safe=""), json={"transition": {"id": transition_id}})


class JiraSink:
    """The failure to ticket flow's Sink for Jira: the fingerprint is a LABEL (`fp-<hash>`), so the issue is found again with JQL when the ledger is lost.

    The reference kept in the ledger is the issue id, which stays the same when an issue is moved to another project and its key changes.
    """

    name = "jira"
    #: A 404 on a remembered issue means a person deleted it, so the flow forgets the reference and looks or creates again.
    recreate_when_gone = True

    def __init__(self, client: JiraClient, project_key: str, *, issue_type: str = "Bug"):
        if not PROJECT_KEY.fullmatch(project_key):
            raise ValueError("a Jira project key is 2 to 10 capitals, digits or underscores, starting with a letter")
        self.client, self.project_key, self.issue_type = client, project_key, issue_type

    def create(self, title: str, body: str, fingerprint: str) -> str:
        return str(self.client.create_issue(self.project_key, title, body, issue_type=self.issue_type, labels=["fp-" + fingerprint])["id"])

    def comment(self, ref: str, text: str) -> None:
        self.client.add_comment(ref, text)

    def find(self, fingerprint: str) -> tuple[str, bool] | None:
        jql = 'project = "%s" AND labels = "fp-%s" ORDER BY created DESC' % (self.project_key, fingerprint)
        for issue in self.client.search(jql, ["status"], page_size=1):
            return str(issue["id"]), status_category(issue) == DONE
        return None

    def is_closed(self, ref: str) -> bool:
        return status_category(self.client.get_issue(ref)) == DONE

    def reopen(self, ref: str) -> None:
        """Move a finished issue back through whatever transition the workflow offers. An issue a person already reopened is left where they put it."""
        if not self.is_closed(ref):
            return
        offered = self.client.transitions(ref)
        for wanted in REOPEN_CATEGORIES:
            for t in offered:
                if ((t.get("to") or {}).get("statusCategory") or {}).get("key") == wanted:
                    self.client.transition(ref, str(t["id"]))
                    return
        raise OrchestrationError("the workflow offers no transition from this finished status back to an open one")
