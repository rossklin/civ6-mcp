"""Tests for the "%" escaping of printed Lua output.

The game's print() runs its text through a printf-style formatter when it
writes Lua.log. Printing game text with a "%" in it ("+75% Science") crashed
the game with an access violation (2026-12-05, Dark Age policy cards). Every
script is therefore sent with LUA_PRINT_PREFIX, which doubles each "%", and
the doubling is undone on receipt.
"""

import asyncio
import types

from civ_mcp import tuner_client
from civ_mcp.connection import (
    LUA_PRINT_PREFIX,
    GameConnection,
    _parse_mcpdeal_line,
    _parse_output,
    unescape_print_text,
)


def _msg(text: str) -> tuner_client.Message:
    """Wrap plain text in the wire output format."""
    return tuner_client.Message(tag=1, payload=f"O\x00InGame: {text}")


def _run_command(monkeypatch, incoming, lua_code="print('x')"):
    """Run one command against a stubbed transport. Returns (sent, lines)."""
    conn = GameConnection()
    conn._reader = object()
    conn._writer = types.SimpleNamespace(is_closing=lambda: False)
    sent: list[str] = []

    async def fake_send(writer, tag, payload):
        sent.append(payload)

    async def fake_drain(reader, timeout=0.5):
        return []

    async def fake_recv(reader, timeout=2.0):
        return incoming.pop(0) if incoming else None

    monkeypatch.setattr(tuner_client, "send_message", fake_send)
    monkeypatch.setattr(tuner_client, "drain_messages", fake_drain)
    monkeypatch.setattr(tuner_client, "recv_message_timeout", fake_recv)

    async def run():
        async with conn._lock:
            return await conn._locked_execute(1, lua_code, timeout=2.0)

    return sent, asyncio.run(run())


class TestPrintPrefix:
    def test_every_command_is_sent_with_the_prefix(self, monkeypatch):
        sent, _ = _run_command(monkeypatch, [_msg("---END---")])
        assert sent == [f"CMD:1:{LUA_PRINT_PREFIX}print('x')"]

    def test_prefix_adds_no_line(self):
        """Line numbers in Lua error messages must not shift."""
        assert "\n" not in LUA_PRINT_PREFIX

    def test_prefix_shadows_print_with_a_local(self):
        """A local is captured by listeners the script defines; a global
        replacement would change print for the game's own UI code."""
        assert LUA_PRINT_PREFIX.startswith("local print = ")
        assert LUA_PRINT_PREFIX.rstrip().endswith("(print);")

    def test_prefix_doubles_percent(self):
        # Lua pattern '%%' is a literal "%"; replacement '%%%%' is "%%".
        assert ":gsub('%%', '%%%%')" in LUA_PRINT_PREFIX


class TestUnescapeOnReceive:
    def test_unescape(self):
        assert unescape_print_text("+75%% Science") == "+75% Science"
        assert unescape_print_text("no percent") == "no percent"

    def test_command_output_is_unescaped(self, monkeypatch):
        incoming = [
            _msg("Monasticism: +75%% Science in cities with a Holy Site."),
            _msg("---END---"),
        ]
        _, lines = _run_command(monkeypatch, incoming)
        assert lines == ["Monasticism: +75% Science in cities with a Holy Site."]

    def test_parse_output_fallback_is_unescaped(self):
        assert _parse_output("O\x00100%%") == "100%"

    def test_unsolicited_listener_print_is_unescaped(self):
        event = _parse_mcpdeal_line(_msg("MCP_TRACE|rate 50%% done").payload)
        assert event == {"type": "trace", "msg": "rate 50% done"}
