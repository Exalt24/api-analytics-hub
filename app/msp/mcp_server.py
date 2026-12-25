"""An MCP server over stdio with two help desk tools, so an agent (OpenClaw here) can work the HaloPSA, Hudu and Yeastar clients.

    python -m app.msp.mcp_server --standins [--log requests.log]     the three stand-in servers, started in this process with invented records
    python -m app.msp.mcp_server                                    the addresses and keys from the environment (see `_environment_settings`)

Only the tool subset of the protocol is here: initialize, ping, tools/list and tools/call, one JSON-RPC message per line. It opens no network
port; `--standins` binds 127.0.0.1 only. `--log` writes one line per request a stand-in received (system, method, path), never a header or a query.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from contextlib import contextmanager
from typing import Any

from app.connectors.base import ConnectorError
from app.msp.desk import as_record, open_ticket_context
from app.msp.halopsa import HaloPSAClient
from app.msp.hudu import HuduClient
from app.msp.yeastar import YeastarClient

PROTOCOL_VERSION = "2025-06-18"

TOOLS = [
    {
        "name": "open_tickets",
        "description": "Every open HaloPSA ticket, each with the client's Hudu assets and articles, the caller's PBX extension and last call, "
                       "and `gaps` naming anything that could not be matched.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "set_ticket_priority",
        "description": "Set the priority of one HaloPSA ticket. 1 is the most urgent, 4 the least.",
        "inputSchema": {
            "type": "object",
            "properties": {"ticket_id": {"type": "integer"}, "priority_id": {"type": "integer", "minimum": 1, "maximum": 4}},
            "required": ["ticket_id", "priority_id"],
            "additionalProperties": False,
        },
    },
]


class Desk:
    def __init__(self, halo: HaloPSAClient, hudu: HuduClient, pbx: YeastarClient):
        self.halo, self.hudu, self.pbx = halo, hudu, pbx

    async def call(self, name: str, arguments: dict) -> Any:
        if name == "open_tickets":
            return [as_record(c) for c in await open_ticket_context(self.halo, self.hudu, self.pbx)]
        if name == "set_ticket_priority":
            priority = arguments.get("priority_id")
            if isinstance(priority, bool) or not isinstance(priority, int) or not 1 <= priority <= 4:
                raise ValueError("priority_id must be 1, 2, 3 or 4")
            ticket = await self.halo.update_ticket(arguments.get("ticket_id"), priority_id=priority)
            return {"ticket_id": ticket.id, "priority_id": ticket.priority_id}
        raise ValueError("unknown tool %r" % name)

    async def aclose(self) -> None:
        for client in (self.halo, self.hudu, self.pbx):
            await client.aclose()


async def handle(desk: Desk, message: Any) -> dict | None:
    """The answer to one JSON-RPC message, or None for a notification."""
    if not isinstance(message, dict) or "id" not in message:
        return None
    ident, method, params = message["id"], message.get("method"), message.get("params") or {}

    def result(value: dict) -> dict:
        return {"jsonrpc": "2.0", "id": ident, "result": value}

    if method == "initialize":
        return result({"protocolVersion": params.get("protocolVersion") or PROTOCOL_VERSION, "capabilities": {"tools": {}},
                       "serverInfo": {"name": "msp-desk", "version": "1.0"}})
    if method == "ping":
        return result({})
    if method == "tools/list":
        return result({"tools": TOOLS})
    if method == "tools/call":
        try:
            value = await desk.call(params.get("name"), params.get("arguments") or {})
        except (ConnectorError, ValueError) as error:
            return result({"content": [{"type": "text", "text": "%s: %s" % (type(error).__name__, error)}], "isError": True})
        return result({"content": [{"type": "text", "text": json.dumps(value)}], "isError": False})
    return {"jsonrpc": "2.0", "id": ident, "error": {"code": -32601, "message": "method not found"}}


async def serve(desk: Desk, source, sink) -> None:
    while True:
        line = await asyncio.to_thread(source.readline)
        if not line:
            return
        try:
            message = json.loads(line)
        except ValueError:
            answer: dict | None = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}}
        else:
            answer = await handle(desk, message)
        if answer is not None:
            sink.write(json.dumps(answer) + "\n")
            sink.flush()


def _environment_settings() -> Desk:
    def need(name: str) -> str:
        value = os.environ.get(name)
        if not value:
            raise SystemExit("set %s, or start with --standins" % name)
        return value

    return Desk(
        HaloPSAClient(base_url=need("HALOPSA_URL"), client_id=need("HALOPSA_CLIENT_ID"), client_secret=need("HALOPSA_CLIENT_SECRET"),
                      tenant=os.environ.get("HALOPSA_TENANT") or None),
        HuduClient(base_url=need("HUDU_URL"), api_key=need("HUDU_API_KEY")),
        YeastarClient(base_url=need("YEASTAR_URL"), client_id=need("YEASTAR_CLIENT_ID"), client_secret=need("YEASTAR_CLIENT_SECRET")),
    )


@contextmanager
def _standin_desk(log_path: str | None):
    from app.msp.fakes import demo_world

    with demo_world() as (halo, hudu, pbx):
        if log_path:
            open(log_path, "w", encoding="utf-8").close()
            for label, server in (("halopsa", halo), ("hudu", hudu), ("yeastar", pbx)):
                server._handle = _logged(server._handle, label, log_path)
        yield Desk(HaloPSAClient(base_url=halo.url, client_id=halo.client_id, client_secret=halo.client_secret),
                   HuduClient(base_url=hudu.url, api_key=hudu.api_key),
                   YeastarClient(base_url=pbx.url, client_id=pbx.client_id, client_secret=pbx.client_secret))


def _logged(handle_request, label: str, log_path: str):
    def wrapped(seen):
        answer = handle_request(seen)
        with open(log_path, "a", encoding="utf-8") as log:
            log.write("%s %s %s -> %d\n" % (label, seen.method, seen.path, answer[0]))
        return answer

    return wrapped


async def _run(desk: Desk) -> None:
    try:
        await serve(desk, sys.stdin, sys.stdout)
    finally:
        await desk.aclose()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="MCP server for the HaloPSA, Hudu and Yeastar help desk tools")
    parser.add_argument("--standins", action="store_true", help="run against the local stand-in servers with invented records")
    parser.add_argument("--log", help="with --standins, write the requests the stand-ins received to this file")
    args = parser.parse_args(argv)
    if args.standins:
        with _standin_desk(args.log) as desk:
            asyncio.run(_run(desk))
    else:
        asyncio.run(_run(_environment_settings()))


if __name__ == "__main__":
    main()
