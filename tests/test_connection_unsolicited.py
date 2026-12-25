"""Tests for prints that arrive while a command runs but are not its output.

The tuner socket carries every print() in the game. Two bugs came from that:

- A shim print (MCPDEAL/MCPDIPLO/…) between the command send and its sentinel
  was swallowed into the command's result and never dispatched to the deal
  callbacks (observed live: the human's first "Declare friendship" click
  closed the leader screen, but the mailbox never heard the proposal).
- A mod's log lines ended up in front of an agent's get_dedications text and
  showed it other civs' trade routes (T65, Better Trade Screen).

Only lines with the command's own id are its result. Lines with another id
come from our listeners, which keep the id of the command that installed them.
"""

import logging

from fake_tuner import output, run_command

# The id of some earlier command, as its listeners and late output carry it.
LISTENER = "@mcp:0a1b-1@"
PROPOSAL = "MCPDIPLO|PROPOSED|from=0|to=1|action=DECLARE_FRIEND"
PROPOSAL_EVENT = (
    "diplo_proposed",
    {"type": "diplo_proposed", "from": 0, "to": 1, "action": "DECLARE_FRIEND"},
)


class TestForeignPrints:
    def test_mod_lines_stay_out_of_the_result(self, monkeypatch):
        """The lines seen at T65."""
        result = run_command(
            monkeypatch,
            [
                output(
                    "Updated route Västerås-Stockholm with turns remaining -1",
                    context="TradeOverview",
                ),
                output(
                    "Updated route Mikisiw-Wacîhk-Nan Madol with turns remaining -4",
                    context="TradeOverview",
                ),
                ("own", "Normal Age - Classical Era"),
                ("own", "---END---"),
            ],
        )
        assert result.lines == ["Normal Age - Classical Era"]

    def test_mod_line_from_the_commands_own_context(self, monkeypatch):
        result = run_command(
            monkeypatch,
            [output("mod log"), ("own", "OK"), ("own", "---END---")],
        )
        assert result.lines == ["OK"]

    def test_print_without_id_is_never_an_event(self, monkeypatch):
        result = run_command(monkeypatch, [output(PROPOSAL), ("own", "---END---")])
        assert result.events == []

    def test_late_output_of_another_command(self, monkeypatch):
        """Its lines are dropped and its sentinel does not end this one."""
        result = run_command(
            monkeypatch,
            [
                output(LISTENER + "late line"),
                output(LISTENER + "---END---"),
                ("own", "OK"),
                ("own", "---END---"),
            ],
        )
        assert result.lines == ["OK"]

    def test_timeout_warns_about_ignored_lines(self, monkeypatch, caplog):
        with caplog.at_level(logging.WARNING, logger="civ_mcp.connection"):
            result = run_command(
                monkeypatch, [("own", "partial"), output("mod log", context="ModPanel")]
            )
        assert result.lines == ["partial"]
        assert "ModPanel" in caplog.text
        assert "mod log" in caplog.text


class TestEventsMidCommand:
    def test_listener_print_is_dispatched_but_not_in_the_result(self, monkeypatch):
        result = run_command(
            monkeypatch,
            [
                output(LISTENER + PROPOSAL, context="DiplomacyActionView"),
                ("own", "OK|command output"),
                ("own", "---END---"),
            ],
        )
        assert result.lines == ["OK|command output"]
        assert result.events == [PROPOSAL_EVENT]

    def test_event_waiting_before_the_command_is_dispatched(self, monkeypatch):
        result = run_command(
            monkeypatch,
            [("own", "---END---")],
            stale=[output(LISTENER + "MCPDEAL_CLICK|abc123|pid=0"), output("mod log")],
        )
        assert result.lines == []
        assert result.events == [
            ("click", {"type": "click", "proposal_id": "abc123", "pid": 0})
        ]

    def test_event_printed_by_the_command_itself(self, monkeypatch):
        """Callers read trace lines from the result, so it is in both."""
        result = run_command(
            monkeypatch, [("own", "MCP_TRACE|units|oops"), ("own", "---END---")]
        )
        assert result.lines == ["MCP_TRACE|units|oops"]
        assert result.events == [("trace", {"type": "trace", "msg": "units|oops"})]

    def test_plain_output_is_not_an_event(self, monkeypatch):
        result = run_command(
            monkeypatch, [("own", "OK|command output"), ("own", "---END---")]
        )
        assert result.lines == ["OK|command output"]
        assert result.events == []

    def test_callback_exception_does_not_break_command(self, monkeypatch):
        def boom(etype, data):
            raise RuntimeError("callback bug")

        result = run_command(
            monkeypatch,
            [
                output(LISTENER + PROPOSAL),
                ("own", "OK|command output"),
                ("own", "---END---"),
            ],
            callbacks=[boom],
        )
        assert result.lines == ["OK|command output"]
        assert result.events == [PROPOSAL_EVENT]
