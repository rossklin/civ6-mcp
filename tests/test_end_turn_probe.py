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

    def test_unknown_turn_uses_the_live_turn(self):
        code = lq.build_end_turn_probe(1, None, resend=False)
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

    def test_ready_units_are_listed_under_the_units_blocker(self):
        unit = "Slinger (UNIT_SLINGER) at (4,12) moves 1/2 [id:655363]"
        msg = end_turn._format_blockers(
            self.BLOCKERS, can_force=True, ready_units=[unit]
        )
        lines = msg.splitlines()
        units_at = next(i for i, l in enumerate(lines) if l.startswith("  - Units"))
        assert lines[units_at + 1] == "    Units that need orders:"
        assert lines[units_at + 2] == f"      {unit}"
        assert lines[units_at + 3].startswith("  - Fill Civic Slot")

    def test_units_blocker_with_no_ready_unit_says_so(self):
        msg = end_turn._format_blockers(self.BLOCKERS, can_force=True, ready_units=[])
        assert "no unit is ready to move" in msg

    def test_no_unit_list_when_not_read(self):
        msg = end_turn._format_blockers(self.BLOCKERS, can_force=True)
        assert "Units that need orders" not in msg
        assert "no unit is ready" not in msg

    def test_blockers_from_the_end_turn_request_are_explained(self):
        msg = end_turn._format_blockers(
            self.BLOCKERS, can_force=True, appeared_on_request=True
        )
        assert "queued moves and automated orders" in msg
        plain = end_turn._format_blockers(self.BLOCKERS, can_force=True)
        assert "queued moves and automated orders" not in plain


class TestUnitLuaTemplates:
    def test_ready_units_query_is_filled_in(self):
        code = lq.build_ready_units_query()
        assert "__LUA_GAME_TEXT__" not in code
        assert "__MCP_" not in code
        assert "function mcpLocText" in code
        assert "IsReadyToMove()" in code
        assert code.rstrip().endswith(f'print("{lq.SENTINEL}")')

    def test_skip_remaining_units_uses_the_strict_start_check(self):
        code = lq.build_skip_remaining_units()
        assert "CanStartOperation(unit, hash, nil, false)" in code
        assert "CanStartOperation(unit, hash, nil, true)" not in code
