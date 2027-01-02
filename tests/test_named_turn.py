"""The turn for work that has no row of its own (app/holds.py named_turn): what happens on a database that cannot give one."""
from __future__ import annotations

import asyncio
import contextlib

import asyncpg
import pytest
from fastapi import HTTPException

from app import holds
from app.api.automations import answered


def test_a_database_without_migration_082_does_the_work_without_a_turn():
    class NoTable:
        @contextlib.asynccontextmanager
        async def tenant(self, tenant_id):
            class Conn:
                async def fetchval(self, *args):
                    raise asyncpg.UndefinedTableError('relation "work_turn" does not exist')

            yield Conn()

    async def go():
        async with holds.named_turn(NoTable(), "tenant", "campaign:Spring"):
            return "done"

    assert asyncio.run(go()) == "done"


def test_a_turn_held_too_long_is_said_in_words_and_not_as_a_server_fault():
    with pytest.raises(HTTPException) as refused:
        with answered("Meta"):
            raise holds.StillHeld("another run has had this turn")
    assert refused.value.status_code == 409 and "still being made" in refused.value.detail
