"""A connection that fails because the other side is busy or down is not said to be a wrong key, and a refusal is said in words."""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

pytest.importorskip("fastapi")
pytest.importorskip("asyncpg")

from fastapi import HTTPException  # noqa: E402

from app.api import automations, platforms  # noqa: E402
from app.connectors.base import AuthRevoked, RateLimited, UpstreamBroken  # noqa: E402
from app.orchestration.errors import ApiError, AuthError, OutcomeUnknown, RateLimitedError  # noqa: E402


def connect_tool(monkeypatch, failure: Exception) -> HTTPException:
    async def fails(*args, **kwargs):
        raise failure

    monkeypatch.setattr(automations.tools, "connect", fails)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(db=None, worker_db=None)))
    with pytest.raises(HTTPException) as raised:
        asyncio.run(automations.connect_tool("track17", automations.ToolFields(fields={"key": "k"}), request, SimpleNamespace(tenant_id="t")))
    return raised.value


def test_a_key_a_tool_refuses_is_said_with_the_tools_name_and_no_code_words(monkeypatch):
    answer = connect_tool(monkeypatch, AuthError(401))
    assert (answer.status_code, answer.detail) == (422, "17TRACK did not accept that. Check what you typed and try again.")


@pytest.mark.parametrize("failure", [ApiError(503), RateLimitedError(30), OutcomeUnknown("no answer")])
def test_a_tool_that_is_busy_or_down_is_said_to_be_and_not_to_refuse_the_key(monkeypatch, failure):
    answer = connect_tool(monkeypatch, failure)
    assert (answer.status_code, answer.detail) == (424, "17TRACK is busy or down, so nothing was saved. Try again in a moment.")


def test_another_refusal_of_a_tool_keeps_its_number(monkeypatch):
    answer = connect_tool(monkeypatch, ApiError(404))
    assert (answer.status_code, answer.detail) == (424, "17TRACK refused the request (error 404), so nothing was saved. Check what you typed.")


def check_platform(monkeypatch, failure: Exception) -> HTTPException:
    class Connector:
        external_account = "shop"

        async def verify(self):
            raise failure

        async def aclose(self):
            pass

    monkeypatch.setattr(platforms.stored, "clean_fields", lambda platform, typed: typed)
    monkeypatch.setattr(platforms.stored, "build", lambda platform, account, values: Connector())
    monkeypatch.setattr(platforms, "CredentialCipher", lambda: None)
    with pytest.raises(HTTPException) as raised:
        asyncio.run(platforms._checked("odoo", {"api_key": "k"}))
    return raised.value


@pytest.mark.parametrize("failure", [RateLimited(None, "gave up after 3 attempts: HTTP 503")])
def test_a_platform_that_is_busy_or_down_is_not_said_to_refuse_the_key(monkeypatch, failure):
    answer = check_platform(monkeypatch, failure)
    assert (answer.status_code, answer.detail) == (424, "The platform is busy or down, so nothing was saved. Try again in a moment.")


@pytest.mark.parametrize("failure", [AuthRevoked("the key was refused"), UpstreamBroken("not what was expected")])
def test_a_platform_that_refuses_is_still_said_to(monkeypatch, failure):
    assert check_platform(monkeypatch, failure).status_code == 422


def test_a_refusal_names_the_platform_and_says_what_to_do(monkeypatch):
    answer = check_platform(monkeypatch, AuthRevoked("the key was refused"))
    assert (answer.status_code, answer.detail) == (422, "Odoo did not accept that: the key was refused. Check what you typed and try again.")


def test_a_refusal_that_already_says_who_refused_is_not_named_twice(monkeypatch):
    answer = check_platform(monkeypatch, AuthRevoked("Shopify did not take the client ID or client secret."))
    assert (answer.status_code, answer.detail) == (422, "Shopify did not take the client ID or client secret. Check what you typed and try again.")
