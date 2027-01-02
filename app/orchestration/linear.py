"""A client and a ticket sink for the parts of Linear's GraphQL API the failure to ticket flow needs.

Written from the pages saved in docs/vendor-contract/linear (read 2026-12-01) and from the schema the API itself serves (introspection, saved in the same folder). A personal API key goes in the
`Authorization` header WITHOUT "Bearer" (the page says so, and the API answers a Bearer key with "Remove the Bearer prefix"). Every call is a POST of `{"query", "variables"}` to one endpoint.

What the API did when this was written against it (docs/test-runs/2026-12-01-linear-live.txt), because the pages do not say:
  * a missing or wrong key is HTTP 401 with `extensions.code` AUTHENTICATION_ERROR; a query the schema rejects is HTTP 400 (GRAPHQL_VALIDATION_FAILED);
  * a thing that does not exist ("Entity not found: Issue") is HTTP 200 with `errors` and `data: null`, so a 200 is never trusted until `errors` has been read;
  * the rate limit headers (`X-RateLimit-Requests-Remaining`, `-Reset` in epoch milliseconds, and the complexity pair) come back on the 200 answers.

Rate limits, from the saved page: "up to 2,500 requests per hour" with an API key, 3,000,000 complexity points an hour, a query over 10,000 points is always rejected, and "GraphQL requests that exceed a
rate limit return HTTP status code 429 ... the RATELIMITED error code. The Retry-After header gives the number of seconds to wait". So this client (1) waits out the window when a header says nothing is left
and the reset is near, (2) treats 429 or a RATELIMITED error code as "wait Retry-After", (3) asks for `first: 50` and named fields only so a query stays far below the complexity cap, and (4) never resends a
mutation that creates something after an unknown answer (OutcomeUnknown), because the flow looks for the fingerprint label before it creates again.
"""
from __future__ import annotations

import json
import re
import time
from typing import Any, Callable, Iterator

import httpx

from . import http
from .errors import ApiError, AuthError, OrchestrationError, OutcomeUnknown, RateLimitedError, UnreadableAnswer

DEFAULT_URL = "https://api.linear.app/graphql"
PAGE = 50
MAX_PAGES = 40

VIEWER = "query Viewer { viewer { id organization { urlKey name } } }"
FIND_TEAM = "query FindTeam($key: String!) { teams(first: 5, filter: { key: { eq: $key } }) { nodes { id key name } } }"
TEAM_STATES = "query TeamStates($team: String!) { team(id: $team) { id states(first: 50) { nodes { id name type position } } } }"
FIND_LABEL = "query FindLabel($team: ID!, $name: String!) { issueLabels(first: 5, filter: { name: { eq: $name }, team: { id: { eq: $team } } }) { nodes { id name } } }"
FIND_ISSUES = ("query FindIssues($team: ID!, $label: String!, $after: String) { issues(first: 50, after: $after, filter: { team: { id: { eq: $team } }, labels: { name: { eq: $label } } }) "
               "{ nodes { id identifier title state { id name type } } pageInfo { hasNextPage endCursor } } }")
ISSUE = "query Issue($id: String!) { issue(id: $id) { id identifier url state { id name type } } }"
CREATE_LABEL = "mutation CreateLabel($input: IssueLabelCreateInput!) { issueLabelCreate(input: $input) { success issueLabel { id name } } }"
CREATE_ISSUE = "mutation CreateIssue($input: IssueCreateInput!) { issueCreate(input: $input) { success issue { id identifier url state { id name type } } } }"
UPDATE_ISSUE = "mutation UpdateIssue($id: String!, $input: IssueUpdateInput!) { issueUpdate(id: $id, input: $input) { success issue { id identifier state { id name type } } } }"
CREATE_COMMENT = "mutation CreateComment($input: CommentCreateInput!) { commentCreate(input: $input) { success comment { id } } }"
DELETE_ISSUE = "mutation DeleteIssue($id: String!) { issueDelete(id: $id) { success } }"
CREATE_WEBHOOK = "mutation CreateWebhook($input: WebhookCreateInput!) { webhookCreate(input: $input) { success webhook { id enabled } } }"
DELETE_WEBHOOK = "mutation DeleteWebhook($id: String!) { webhookDelete(id: $id) { success } }"

#: The workflow state types Linear gives every status. A ticket in one of these is closed; any other is open.
CLOSED_TYPES = ("completed", "canceled")
#: Where a reopened issue goes, in order of preference: the first status of the first of these types the team has.
REOPEN_TYPES = ("unstarted", "started", "backlog")


class LinearApiError(ApiError):
    """A GraphQL `errors` array (or a non 2xx answer) with the error codes Linear put in `extensions.code`."""

    def __init__(self, status: int, messages: list[str], codes: list[str]):
        super().__init__(status, messages)
        self.codes = codes

    @property
    def not_found(self) -> bool:
        return any(m.startswith("Entity not found") for m in self.messages)


def _codes_and_messages(body: Any) -> tuple[list[str], list[str]]:
    errors = body.get("errors") if isinstance(body, dict) else None
    if not isinstance(errors, list):
        return [], []
    codes = [str((e.get("extensions") or {}).get("code", "")) for e in errors if isinstance(e, dict)]
    messages = [str(e.get("message", e)) if isinstance(e, dict) else str(e) for e in errors]
    return codes, messages


def _says_rate_limited(response: httpx.Response) -> bool:
    try:
        codes, _ = _codes_and_messages(response.json())
    except ValueError:
        return False
    return "RATELIMITED" in codes


class LinearClient:
    def __init__(self, api_key: str, url: str = DEFAULT_URL, *, transport: httpx.BaseTransport | None = None, sleep: Callable[[float], None] = time.sleep,
                 clock: Callable[[], float] = time.time, max_retries: int = 4, max_wait: float = 60.0, timeout: float = 30.0):
        if api_key.lower().startswith("bearer "):
            raise ValueError("a personal API key goes in the Authorization header without 'Bearer'")
        self._url = url
        self._client = httpx.Client(headers={"Authorization": api_key, "Content-Type": "application/json"}, transport=transport, timeout=timeout)
        self._sleep, self._clock, self._max_retries, self._max_wait = sleep, clock, max_retries, max_wait
        #: What the last answer's headers said is left: {"requests": (remaining, reset_epoch_ms), "complexity": (...)}.
        self.budget: dict[str, tuple[int, int]] = {}

    def close(self) -> None:
        self._client.close()

    # -- plumbing
    def _wait_for_budget(self) -> None:
        """If the last answer said a budget is spent, sleep until its reset (a reset further away than max_wait is handed back, not slept)."""
        for name, (remaining, reset_ms) in list(self.budget.items()):
            if remaining > 0:
                continue
            wait = reset_ms / 1000.0 - self._clock()
            if wait <= 0:
                del self.budget[name]
                continue
            if wait > self._max_wait:
                raise RateLimitedError(wait, ["the %s budget is spent and resets in %.0f s" % (name, wait)])
            self._sleep(wait)
            del self.budget[name]

    def _note_budget(self, response: httpx.Response) -> None:
        h = response.headers
        for name, remaining_key, reset_key in (("requests", "x-ratelimit-requests-remaining", "x-ratelimit-requests-reset"),
                                               ("complexity", "x-ratelimit-complexity-remaining", "x-ratelimit-complexity-reset")):
            try:
                self.budget[name] = (int(h[remaining_key]), int(h[reset_key]))
            except (KeyError, ValueError):
                self.budget.pop(name, None)

    def gql(self, query: str, variables: dict[str, Any] | None = None, *, idempotent: bool = False) -> dict[str, Any]:
        """Send one operation and return its `data`. A 2xx answer whose body carries `errors` is an error, whatever the status says."""
        self._wait_for_budget()
        payload: dict[str, Any] = {"query": query}
        if variables:
            payload["variables"] = variables
        try:
            response = http.send(self._client, "POST", self._url, sleep=self._sleep, max_retries=self._max_retries, max_wait=self._max_wait, idempotent=idempotent,
                                 rate_limited=_says_rate_limited, json=payload)
        except AuthError:
            raise
        except ApiError as exc:
            # a 4xx other than 401 and 403 (a schema error is a 400): keep the codes Linear put in the body
            try:
                codes, _ = _codes_and_messages(json.loads(exc.body))
            except ValueError:
                codes = []
            if 400 <= exc.status < 500 and codes:
                raise LinearApiError(exc.status, exc.messages, codes) from exc
            raise
        self._note_budget(response)
        try:
            body = response.json()
        except ValueError as exc:
            raise UnreadableAnswer(response.status_code, ["the answer is not JSON"]) from exc
        codes, messages = _codes_and_messages(body)
        if messages:
            if any(c in ("AUTHENTICATION_ERROR", "FORBIDDEN") for c in codes):
                raise AuthError(response.status_code, messages)
            raise LinearApiError(response.status_code, messages, codes)
        data = body.get("data") if isinstance(body, dict) else None
        if not isinstance(data, dict):
            raise ApiError(response.status_code, ["the answer has no data object"])
        return data

    def _ok(self, data: dict[str, Any], field: str) -> dict[str, Any]:
        result = data.get(field)
        if not isinstance(result, dict) or result.get("success") is not True:
            raise ApiError(200, ["%s did not report success" % field])
        return result

    # -- reads
    def viewer(self) -> dict[str, Any]:
        return self.gql(VIEWER, idempotent=True)["viewer"]

    def team_by_key(self, key: str) -> dict[str, Any] | None:
        nodes = self.gql(FIND_TEAM, {"key": key}, idempotent=True)["teams"]["nodes"]
        return nodes[0] if nodes else None

    def team_states(self, team_id: str) -> list[dict[str, Any]]:
        team = self.gql(TEAM_STATES, {"team": team_id}, idempotent=True)["team"]
        return list((team.get("states") or {}).get("nodes") or [])

    def find_label(self, team_id: str, name: str) -> str | None:
        nodes = self.gql(FIND_LABEL, {"team": team_id, "name": name}, idempotent=True)["issueLabels"]["nodes"]
        return nodes[0]["id"] if nodes else None

    def iter_issues_with_label(self, team_id: str, label: str) -> Iterator[dict[str, Any]]:
        after: str | None = None
        for _ in range(MAX_PAGES):
            page = self.gql(FIND_ISSUES, {"team": team_id, "label": label, "after": after}, idempotent=True)["issues"]
            yield from page["nodes"]
            info = page.get("pageInfo") or {}
            if not info.get("hasNextPage") or not info.get("endCursor"):
                return
            after = info["endCursor"]

    def get_issue(self, issue_id: str) -> dict[str, Any]:
        return self.gql(ISSUE, {"id": issue_id}, idempotent=True)["issue"]

    # -- writes
    def create_label(self, team_id: str, name: str, color: str = "#EB5757") -> str:
        return self._ok(self.gql(CREATE_LABEL, {"input": {"teamId": team_id, "name": name, "color": color}}), "issueLabelCreate")["issueLabel"]["id"]

    def create_issue(self, team_id: str, title: str, description: str, label_ids: list[str] | None = None) -> dict[str, Any]:
        """Never resent after an unknown answer (OutcomeUnknown)."""
        issue_input: dict[str, Any] = {"teamId": team_id, "title": title, "description": description}
        if label_ids:
            issue_input["labelIds"] = label_ids
        return self._ok(self.gql(CREATE_ISSUE, {"input": issue_input}), "issueCreate")["issue"]

    def update_issue(self, issue_id: str, **fields: Any) -> dict[str, Any]:
        """A state change is the same whether it is sent once or twice, so this one may be resent after a dropped answer."""
        return self._ok(self.gql(UPDATE_ISSUE, {"id": issue_id, "input": fields}, idempotent=True), "issueUpdate")["issue"]

    def add_comment(self, issue_id: str, body: str) -> str:
        return self._ok(self.gql(CREATE_COMMENT, {"input": {"issueId": issue_id, "body": body}}), "commentCreate")["comment"]["id"]

    def delete_issue(self, issue_id: str) -> None:
        self._ok(self.gql(DELETE_ISSUE, {"id": issue_id}, idempotent=True), "issueDelete")

    def create_webhook(self, url: str, team_id: str, secret: str, resource_types: list[str] | None = None, label: str = "failure tickets") -> str:
        """Linear does not call the URL first (there is no handshake), so the signing secret is chosen here and given in the input, which is what lets the receiver be set up before the webhook."""
        hook = self._ok(self.gql(CREATE_WEBHOOK, {"input": {"url": url, "teamId": team_id, "secret": secret, "resourceTypes": resource_types or ["Issue"], "label": label}}), "webhookCreate")["webhook"]
        return hook["id"]

    def delete_webhook(self, webhook_id: str) -> None:
        self._ok(self.gql(DELETE_WEBHOOK, {"id": webhook_id}, idempotent=True), "webhookDelete")


class LinearSink:
    """The failure to ticket flow's Sink for Linear: the fingerprint is a LABEL on the issue (`fp-<hash>`), so the issue is found again by the label when the ledger is lost."""

    name = "linear"

    def __init__(self, client: LinearClient, team_id: str, *, label_color: str = "#EB5757"):
        self.client, self.team_id, self.label_color = client, team_id, label_color
        self._reopen_state: str | None = None

    def _tag(self, fingerprint: str) -> str:
        return "fp-" + fingerprint

    def _label_id(self, fingerprint: str) -> str:
        tag = self._tag(fingerprint)
        found = self.client.find_label(self.team_id, tag)
        return found if found is not None else self.client.create_label(self.team_id, tag, self.label_color)

    def create(self, title: str, body: str, fingerprint: str) -> str:
        issue = self.client.create_issue(self.team_id, title, body, [self._label_id(fingerprint)])
        return str(issue["id"])

    def gone(self, exc: ApiError) -> bool:
        """Linear has no 404: a deleted issue is a 200 that says it was not found. A missing status or label is not a deleted ticket."""
        return any(re.match(r"Entity not found: Issue\b", m) for m in getattr(exc, "messages", []))

    def comment(self, ref: str, text: str) -> None:
        self.client.add_comment(ref, text)

    def find(self, fingerprint: str) -> tuple[str, bool] | None:
        for issue in self.client.iter_issues_with_label(self.team_id, self._tag(fingerprint)):
            return str(issue["id"]), issue["state"]["type"] in CLOSED_TYPES
        return None

    def is_closed(self, ref: str) -> bool:
        return self.client.get_issue(ref)["state"]["type"] in CLOSED_TYPES

    def _reopen_state_id(self) -> str:
        if self._reopen_state is None:
            states = self.client.team_states(self.team_id)
            for wanted in REOPEN_TYPES:
                of_type = sorted((s for s in states if s.get("type") == wanted), key=lambda s: s.get("position", 0))
                if of_type:
                    self._reopen_state = str(of_type[0]["id"])
                    break
            else:
                raise OrchestrationError("the team has no status of type %s to reopen an issue into" % "/".join(REOPEN_TYPES))
        return self._reopen_state

    def reopen(self, ref: str) -> None:
        self.client.update_issue(ref, stateId=self._reopen_state_id())


__all__ = ["LinearClient", "LinearSink", "LinearApiError", "OutcomeUnknown", "CLOSED_TYPES", "REOPEN_TYPES"]
