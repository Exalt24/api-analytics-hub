"""A server that answers 200 with something that is not the platform's answer (a maintenance page, a captive portal, an empty body) must be
said as that. Read as JSON with nothing around it, it left the connector as a ValueError or an AttributeError and reached the person as
"Something went wrong on the server"."""
from __future__ import annotations

import asyncio
import re
import ssl
from datetime import date

import httpx
import pytest

from app.automations import tools
from app.automations.words import passing, why
from app.connectors.base import ConnectorError
from app.connectors.registry import registry
from app.conversions import meta
from app.conversions.meta import ConversionFailed
from app.jobs.llm import LLM, LLMError
from app.orchestration.errors import ApiError, AuthError, OrchestrationError
from app.social import PublishError, service as social

ANSWERS = {"a page": ("<html><body>Down for maintenance</body></html>", "text/html"), "a list": ("[]", "application/json"),
           "a word": ('"ok"', "application/json"), "null": ("null", "application/json"), "nothing": ("", "application/json")}
DAYS = (date(2026, 10, 1), date(2026, 10, 3))

VALUES = {"shop_domain": "vendor-test.myshopify.com", "base_url": "https://vendor.example", "api_url": "https://vendor.example/v4_6_release/apis/3.0",
          "instance_url": "https://vendor.example", "username": "api@example.com", "site_url": "sc-domain:example.com", "currency": "USD", "country": "sg",
          "epoch_unit": "seconds", "time_zone": "America/New_York", "tenant_id": "11111111-1111-4111-8111-111111111111", "contact": "api@example.com"}
OWN = {"servicetitan": {"tenant_id": "123456"}}
BARE_LISTS = {"connectwise", "ninjaone", "odoo", "servicem8"}


def _ways_in(platform: str) -> dict[str, dict[str, str]]:
    """The connection as it is stored: with a token pasted in, and, where the platform renews its own, with what renews it."""
    spec = registry.get(platform)
    values = {f.key: OWN.get(platform, {}).get(f.key) or VALUES.get(f.key, "1234567890") for f in spec.credential_fields if f.key != "code"}
    if platform == "shopify":
        values["shop_domain"] = VALUES["shop_domain"]
        return {"token": {"shop_domain": values["shop_domain"], "access_token": "shpat_x"},
                "app": {"shop_domain": values["shop_domain"], "client_id": "id", "client_secret": "secret"}}
    if spec.renews is None:
        return {"token": values}
    return {"token": {k: v for k, v in values.items() if k not in ("client_id", "client_secret", "refresh_token")},
            "renewing": {k: v for k, v in values.items() if k != "access_token"}}


CASES = [(platform, way, answer) for platform in sorted(registry.platforms()) for way in _ways_in(platform) for answer in ANSWERS]


@pytest.fixture
def answering(monkeypatch):
    def install(name: str, signed_in: bool = False) -> None:
        text, kind = ANSWERS[name]

        def reply(request):
            # with `signed_in` the sign-in itself works, so the answers after it are the ones that are wrong
            if signed_in and re.search(r"token|oauth", request.url.path):
                return httpx.Response(200, json={"access_token": "at", "refresh_token": "rt", "expires_in": 3600, "token_type": "bearer"}, request=request)
            return httpx.Response(200, content=text.encode(), headers={"content-type": kind}, request=request)

        async def asynchronous(self, request, **_):
            return reply(request)

        # nothing leaves the machine, and reading the certificate bundle for each new client was most of a minute and a half of this file
        monkeypatch.setattr(ssl.SSLContext, "load_verify_locations", lambda *_, **__: None)
        monkeypatch.setattr(httpx.AsyncClient, "send", asynchronous)
        monkeypatch.setattr(httpx.Client, "send", lambda self, request, **_: reply(request))

    return install


async def _outcome(work) -> str:
    try:
        await asyncio.wait_for(work(), 20)
    except ConnectorError as exc:
        return "said: %s" % type(exc).__name__
    except Exception as exc:  # noqa: BLE001  what is being looked for
        return "broke: %s: %s" % (type(exc).__name__, str(exc)[:120])
    return "took it for an answer"


@pytest.mark.parametrize("signed_in", [False, True], ids=["at-once", "after-sign-in"])
@pytest.mark.parametrize("platform,way,answer", CASES, ids=["-".join(c) for c in CASES])
@pytest.mark.asyncio
async def test_an_answer_that_is_not_the_platforms_is_said_as_that(answering, platform, way, answer, signed_in):
    answering(answer, signed_in)

    async def check():
        await registry.get(platform).factory(**_ways_in(platform)[way]).verify()

    async def read():
        connector = registry.get(platform).factory(**_ways_in(platform)[way])
        async for _ in connector.fetch(window_start=DAYS[0], window_end=DAYS[1]):
            pass

    got = {"connect": await _outcome(check), "sync": await _outcome(read)}
    # these answer with a bare list, so an empty one is a true answer of nothing
    allowed = ("took it for an answer",) if answer == "a list" and platform in BARE_LISTS else ()
    assert {name: outcome for name, outcome in got.items() if not outcome.startswith("said:") and outcome not in allowed} == {}

# The other places a person pastes a credential and the server signs in once to check it.
TOOL_VALUES = {"region": "us-east-1", "ad_account_id": "123456", "page_id": "123456", "list_id": "123456", "inbox_folder": "/in", "filed_folder": "/filed"}


@pytest.mark.parametrize("name", sorted(tools.TOOLS))
@pytest.mark.parametrize("answer", sorted(ANSWERS))
def test_a_tool_says_an_answer_that_is_not_the_vendors(answering, name, answer):
    answering(answer)
    tool = tools.TOOLS[name]
    values = {f.key: TOOL_VALUES.get(f.key, "x1234567890") for f in tool.fields if f.key != "code"}
    with pytest.raises((OrchestrationError, ConnectorError)) as said:
        tool.check(tool.build(values), values)
    # a wrong answer says nothing about what was typed, so it must not be shown as a refused key, nor a receipt marked unreadable for it
    assert not isinstance(said.value, AuthError)
    assert getattr(said.value, "retryable", False)


@pytest.mark.parametrize("network", sorted(social.FIELDS))
@pytest.mark.parametrize("answer", sorted(ANSWERS))
def test_a_social_account_says_an_answer_that_is_not_the_networks(answering, network, answer):
    answering(answer)
    with pytest.raises(PublishError):
        social.check_account(network, {field[0]: "x1234567890" for field in social.FIELDS[network]})

@pytest.mark.parametrize("answer", sorted(ANSWERS))
def test_a_receipt_is_not_marked_unreadable_for_the_readers_wrong_answer(answering, answer):
    """receipts.read keeps a file for another go only when the fault is one that waiting can mend."""
    answering(answer)
    client = tools.TOOLS["textract"].build({"access_key": "AKIA1", "secret_key": "s", "region": "us-east-1"})
    with pytest.raises(ApiError) as said:
        client.analyze_expense(b"a picture")
    assert said.value.retryable
    assert why("Amazon Textract", said.value) == "Amazon Textract gave an answer that could not be read."
    assert passing(said.value)


@pytest.mark.parametrize("answer", sorted(ANSWERS))
@pytest.mark.asyncio
async def test_a_conversion_and_a_model_reply_say_what_came_back(answering, monkeypatch, answer):
    monkeypatch.setenv("META_DATASET_ID", "1")
    monkeypatch.setenv("META_CAPI_TOKEN", "token")
    monkeypatch.setenv("META_TEST_EVENT_CODE", "TEST1")
    answering(answer)
    with pytest.raises(ConversionFailed):
        await meta.send_event({"event_name": "Purchase"})
    with pytest.raises(LLMError):
        LLM(api_key="k", base_url="https://model.example/v1", model="m").chat_json("system", "user", {"type": "object"})
