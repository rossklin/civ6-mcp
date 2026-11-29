"""Tests for the end-turn probe builder/parser and the blocker refusal text."""

from civ_mcp import end_turn
from civ_mcp import lua as lq


class TestBuildEndTurnProbe:
    def test_seated_values_are_substituted(self):
        code = lq.build_end_turn_probe(1, 85, resend=True)
        assert "local seat = 1\n" in code
        assert "local turnBefore = 85\n" in code
        assert "local resend = true\n" in code
        assert "__MCP_" not in code
        assert code.rstrip().endswith(f'print("{lq.SENTINEL}")')

    def test_unseated_uses_live_values(self):
        code = lq.build_end_turn_probe(None, None, resend=False)
        assert "local seat = Game.GetLocalPlayer()\n" in code
        assert "local turnBefore = Game.GetCurrentGameTurn()\n" in code
        assert "local resend = false\n" in code

    def test_resend_is_guarded_by_local_player_and_turn(self):
        """The request may only be re-sent after the script has checked that
        the seat still holds the slot and the turn has not moved on."""
        code = lq.build_end_turn_probe(1, 85, resend=True)
        guard = code.index("if lp ~= seat or turn > turnBefore then")
        send = code.index("UI.RequestAction(ActionTypes.ACTION_ENDTURN)")
        assert guard < send
        assert code.count("UI.RequestAction(") == 1


class TestParseEndTurnProbe:
    def test_state_and_turn(self):
        assert lq.parse_end_turn_probe(
            ["TURN|85", "LOCAL|1", "ENDTURN|SWALLOWED"]
        ) == ("SWALLOWED", 85)

    def test_error_output_is_unknown(self):
        assert lq.parse_end_turn_probe(["ERR|attempt to index nil"]) == (
            "UNKNOWN",
            None,
        )

    def test_empty_output_is_unknown(self):
        assert lq.parse_end_turn_probe([]) == ("UNKNOWN", None)

    def test_bad_turn_is_none(self):
        assert lq.parse_end_turn_probe(["TURN|nil", "ENDTURN|ADVANCED"]) == (
            "ADVANCED",
            None,
        )


class TestFormatBlockers:
    BLOCKERS = [
        ("ENDTURN_BLOCKING_UNITS", ""),
        ("ENDTURN_BLOCKING_FILL_CIVIC_SLOT", "Fill policy slots"),
    ]

    def test_refusal_names_blockers_and_offers_force(self):
        msg = end_turn._format_blockers(self.BLOCKERS, can_force=True)
        assert msg.startswith(end_turn.BLOCKERS_PREFIX)
        assert "Units" in msg
        assert "Fill Civic Slot (Fill policy slots)" in msg
        assert "end_turn(force=true)" in msg

    def test_refusal_when_force_is_not_possible(self):
        msg = end_turn._format_blockers(self.BLOCKERS, can_force=False)
        assert msg.startswith(end_turn.BLOCKERS_PREFIX)
        assert "end_turn(force=true)" not in msg
