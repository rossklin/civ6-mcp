"""Tests for the print wrapper put in front of every Lua script.

The wrapper does two things:

- It doubles each "%", and the doubling is undone on receipt. The game's
  print() runs its text through a printf-style formatter when it writes
  Lua.log, and printing game text with a "%" in it ("+75% Science") crashed
  the game with an access violation (2026-12-05, Dark Age policy cards).
- It puts the command's id in front of the text, which tells a command's own
  output from every other print in the game (test_connection_unsolicited.py).
"""

from fake_tuner import run_command

from civ_mcp.connection import (
    OutputLine,
    _new_command_id,
    _parse_output,
    lua_print_prefix,
)


class TestPrintPrefix:
    def test_every_command_is_sent_with_the_prefix(self, monkeypatch):
        result = run_command(monkeypatch, [("own", "---END---")], lua_code="print('x')")
        assert result.sent == [
            f"CMD:1:{lua_print_prefix(result.command_id)}print('x')"
        ]

    def test_prefix_adds_no_line(self):
        """Line numbers in Lua error messages must not shift."""
        assert "\n" not in lua_print_prefix("ab-1")

    def test_prefix_shadows_print_with_a_local(self):
        """A local is captured by listeners the script defines; a global
        replacement would change print for the game's own UI code."""
        prefix = lua_print_prefix("ab-1")
        assert prefix.startswith("local print = ")
        assert prefix.rstrip().endswith("(print);")

    def test_prefix_doubles_percent(self):
        # Lua pattern '%%' is a literal "%"; replacement '%%%%' is "%%".
        assert ":gsub('%%', '%%%%')" in lua_print_prefix("ab-1")

    def test_prefix_tags_the_text(self):
        assert "'@mcp:ab-1@'" in lua_print_prefix("ab-1")

    def test_ids_differ_per_command_and_are_recognised(self):
        first, second = _new_command_id(), _new_command_id()
        assert first != second
        line = _parse_output(f"O\x00InGame: @mcp:{first}@OK")
        assert line == OutputLine("InGame", first, "OK")


class TestParseOutput:
    def test_command_output_is_unescaped(self, monkeypatch):
        result = run_command(
            monkeypatch,
            [
                ("own", "Monasticism: +75%% Science in cities with a Holy Site."),
                ("own", "---END---"),
            ],
        )
        assert result.lines == [
            "Monasticism: +75% Science in cities with a Holy Site."
        ]

    def test_listener_print_is_unescaped(self):
        line = _parse_output("O\x00InGame: @mcp:ab-1@MCP_TRACE|rate 50%% done")
        assert line == OutputLine("InGame", "ab-1", "MCP_TRACE|rate 50% done")

    def test_print_without_id(self):
        """Prints of the game and of mods do not go through our wrapper."""
        line = _parse_output("O\x00TradeOverview: Updated route A-B: 100%%")
        assert line == OutputLine("TradeOverview", None, "Updated route A-B: 100%%")

    def test_print_without_context(self):
        assert _parse_output("O\x00hello") == OutputLine("", None, "hello")

    def test_id_only_counts_at_the_start(self):
        """Text that quotes a tag, such as a chat message, is not tagged by it."""
        line = _parse_output("O\x00InGame: he said @mcp:ab-1@OK")
        assert line.command_id is None

    def test_text_with_line_breaks_is_kept_whole(self):
        line = _parse_output("O\x00InGame: @mcp:ab-1@one\ntwo: 2")
        assert line.text == "one\ntwo: 2"

    def test_other_messages_are_not_output(self):
        assert _parse_output("") is None
        assert _parse_output("ERR:something went wrong") is None
