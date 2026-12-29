"""The client and the stand-in against Atlassian's own OpenAPI description (the extract saved in docs/vendor-contract/jira).

Every operation is driven once; each request the client sent must be an operation the description has, with only query parameters it declares and a body its schema accepts, and each answer the
stand-in gave must satisfy the response schema. So a stand-in written by hand cannot drift from the published shapes without a red test.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

jsonschema = pytest.importorskip("jsonschema")

from app.connectors.jira_fake import EMAIL, TOKEN, FakeJira  # noqa: E402
from app.orchestration.jira import JiraClient, JiraSink  # noqa: E402

SPEC = json.loads((Path(__file__).resolve().parents[1] / "docs" / "vendor-contract" / "jira" / "jira-openapi-extract.json").read_text(encoding="utf-8"))


def operation(method: str, path: str):
    for template, methods in sorted(SPEC["paths"].items(), key=lambda kv: kv[0].count("{")):
        if re.fullmatch(re.sub(r"\{[^}]+\}", "[^/]+", template), path) and method.lower() in methods:
            return template, methods[method.lower()]
    raise AssertionError("the description has no %s %s" % (method, path))


def check(schema, value, where: str) -> None:
    root = dict(schema, components=SPEC["components"])
    problems = [e.message for e in jsonschema.Draft4Validator(root).iter_errors(value)]
    assert not problems, "%s: %s" % (where, problems[:3])


class Recording(FakeJira):
    def __init__(self):
        super().__init__(page_cap=1)
        self.answers: list[tuple] = []

    def answer(self, seen):
        result = super().answer(seen)
        self.answers.append((seen, result[0], result[2]))
        return result


def test_every_request_the_client_sends_and_every_answer_the_stand_in_gives_matches_the_published_description():
    with Recording() as server:
        client = JiraClient(server.url, EMAIL, TOKEN, sleep=lambda s: None)
        sink = JiraSink(client, "OPS")
        client.myself()
        ref = sink.create("a title", "line one\nline two\n\nlog", "abc")
        sink.create("another", "b", "abc")
        assert len(list(client.search('project = "OPS" AND labels = "fp-abc"', ["status"]))) == 2
        sink.comment(ref, "again")
        server.set_status(ref, "Done")
        sink.reopen(ref)
        answers = list(server.answers)
    used = set()
    for seen, status, payload in answers:
        template, op = operation(seen.method, seen.path)
        used.add((seen.method, template))
        declared = {p["name"] for p in op.get("parameters", []) if p.get("in") == "query"}
        assert set(seen.query) <= declared, "%s %s: undeclared query parameters %s" % (seen.method, template, set(seen.query) - declared)
        where = "%s %s" % (seen.method, template)
        if seen.body:
            check(op["requestBody"]["content"]["application/json"]["schema"], json.loads(seen.body), where + " request")
        answered = op["responses"].get(str(status))
        assert answered is not None, "%s: the description has no %d answer" % (where, status)
        content = answered.get("content", {}).get("application/json")
        if content and payload != b"":
            check(content["schema"], payload, where + " answer")
    assert len(used) == sum(len(m) for m in SPEC["paths"].values()), "an operation in the extract was never driven"


def test_the_contract_check_refuses_a_body_the_description_does_not_allow():
    schema = SPEC["paths"]["/rest/api/3/search/jql"]["post"]["requestBody"]["content"]["application/json"]["schema"]
    with pytest.raises(AssertionError):
        check(schema, {"jql": "labels = x", "startAt": 0}, "the old search's startAt")
