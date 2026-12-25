"""A stand-in for the tuner socket, for tests of GameConnection."""

import asyncio
import re
import types
from dataclasses import dataclass

from civ_mcp import tuner_client
from civ_mcp.connection import GameConnection


@dataclass
class CommandResult:
    sent: list[str]
    lines: list[str]
    events: list[tuple[str, dict]]
    command_id: str


def output(text: str, context: str = "InGame") -> tuner_client.Message:
    """A print() as it arrives over the wire, with the text as given."""
    return tuner_client.Message(tag=1, payload=f"O\x00{context}: {text}")


def run_command(
    monkeypatch,
    incoming,
    lua_code="print('x')",
    callbacks=(),
    stale=(),
) -> CommandResult:
    """Run one command while ``incoming`` arrives on the socket.

    An entry of ``incoming`` is a message, or ``("own", text)`` for text the
    command itself prints: it gets the id found in the script that was sent,
    as the game would return it. ``stale`` messages are waiting on the socket
    before the command is sent.
    """
    conn = GameConnection()
    conn._reader = object()
    conn._writer = types.SimpleNamespace(is_closing=lambda: False)
    events: list[tuple[str, dict]] = []
    for callback in callbacks:
        conn.add_deal_callback(callback)
    conn.add_deal_callback(lambda etype, data: events.append((etype, data)))
    sent: list[str] = []
    incoming = list(incoming)
    drains = [list(stale)]

    def command_id() -> str:
        return re.search(r"@mcp:([^@]+)@", sent[-1]).group(1)

    async def fake_send(writer, tag, payload):
        sent.append(payload)

    async def fake_drain(reader, timeout=0.5):
        return drains.pop(0) if drains else []

    async def fake_recv(reader, timeout=2.0):
        if not incoming:
            return None
        entry = incoming.pop(0)
        if isinstance(entry, tuple):
            return output(f"@mcp:{command_id()}@{entry[1]}")
        return entry

    monkeypatch.setattr(tuner_client, "send_message", fake_send)
    monkeypatch.setattr(tuner_client, "drain_messages", fake_drain)
    monkeypatch.setattr(tuner_client, "recv_message_timeout", fake_recv)

    async def run():
        async with conn._lock:
            return await conn._locked_execute(1, lua_code, timeout=2.0)

    lines = asyncio.run(run())
    return CommandResult(sent, lines, events, command_id())
