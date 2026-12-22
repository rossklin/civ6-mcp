"""Tests for the end-turn probe, the recovery of a request that does not go
through, and the blocker refusal text."""

import asyncio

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

    def test_in_flight_is_only_overridden_on_request(self):
        plain = lq.build_end_turn_probe(1, 85, resend=True)
        assert "local resendInFlight = false\n" in plain
        fallback = lq.build_end_turn_probe(1, 85, resend=True, resend_in_flight=True)
        assert "local resendInFlight = true\n" in fallback
        assert "UI.HasSentTurnComplete() and not resendInFlight" in fallback


class _Conn:
    """Answers the blocker query; the only Lua _settle_request sends itself."""

    def __init__(self, blocking):
        self.blocking = blocking

    async def execute_write(self, lua, **_kw):
        return self.blocking


class _Game:
    def __init__(self, popups=(), blocking=("NONE",)):
        self.conn = _Conn(list(blocking))
        self.popups = list(popups)
        self.dismiss_calls = 0
        self._pending_end_turn = True
        self._pending_end_turn_from = 29

    async def dismiss_popup(self):
        self.dismiss_calls += 1
        if self.popups:
            return f"Dismissed: {self.popups.pop(0)}"
        return "No popups to dismiss."


class _Seat:
    player_id = 3


class TestSettleRequest:
    """The recovery of an end-turn request the engine holds up or takes back."""

    @staticmethod
    def _patch(monkeypatch, state_of, congress=False, gamecore_active=False):
        """``state_of(resent)`` gives the probe state after so many re-sends."""
        resent: list[bool] = []

        async def reactivated(gs, seat, turn_before):
            return gamecore_active

        async def probe(gs, seat, turn_before, resend, resend_in_flight=False):
            if resend:
                resent.append(resend_in_flight)
                return "RESENT", 29
            return state_of(len(resent)), 29

        async def congress_open(gs, seat):
            return congress

        async def blockers_message(gs, blockers, **kw):
            return end_turn._format_blockers(blockers, **kw)

        async def no_sleep(_seconds):
            return None

        monkeypatch.setattr(end_turn, "_probe_end_turn", probe)
        monkeypatch.setattr(end_turn, "_seat_turn_reactivated", reactivated)
        monkeypatch.setattr(end_turn, "_congress_session_open", congress_open)
        monkeypatch.setattr(end_turn, "_blockers_message", blockers_message)
        monkeypatch.setattr(end_turn.asyncio, "sleep", no_sleep)
        return resent

    @staticmethod
    def _run(gs, force=False):
        watch = end_turn._RequestWatch(force=force)
        return asyncio.run(end_turn._settle_request(gs, _Seat(), 29, watch))

    def test_a_popup_holding_the_request_is_closed(self, monkeypatch):
        gs = _Game(popups=["NaturalWonderPopup"])
        resent = self._patch(
            monkeypatch, lambda n: "IN_FLIGHT" if gs.popups else "ADVANCED"
        )
        assert self._run(gs) == ("ADVANCED", 29, None)
        assert resent == []

    def test_taken_back_after_the_popup_without_a_blocker_is_resent(self, monkeypatch):
        gs = _Game(popups=["NaturalWonderPopup"])

        def state_of(resends):
            if gs.popups:
                return "IN_FLIGHT"
            return "ADVANCED" if resends else "SWALLOWED"

        resent = self._patch(monkeypatch, state_of)
        assert self._run(gs) == ("ADVANCED", 29, None)
        assert resent == [False]

    def test_blockers_after_the_popup_go_to_the_agent(self, monkeypatch):
        gs = _Game(
            popups=["NaturalWonderPopup"], blocking=["BLOCKING|ENDTURN_BLOCKING_UNITS|"]
        )
        resent = self._patch(monkeypatch, lambda n: "SWALLOWED")
        _, _, message = self._run(gs)
        assert message.startswith(end_turn.BLOCKERS_PREFIX) and "Units" in message
        assert gs.popups == []
        assert resent == []
        assert gs._pending_end_turn is False

    def test_force_resends_despite_blockers(self, monkeypatch):
        gs = _Game(blocking=["BLOCKING|ENDTURN_BLOCKING_UNITS|"])
        resent = self._patch(monkeypatch, lambda n: "ADVANCED" if n else "SWALLOWED")
        assert self._run(gs, force=True) == ("ADVANCED", 29, None)
        assert resent == [False]

    def test_stuck_in_flight_without_a_popup_is_resent(self, monkeypatch):
        gs = _Game()
        resent = self._patch(monkeypatch, lambda n: "ADVANCED" if n else "IN_FLIGHT")
        assert self._run(gs) == ("ADVANCED", 29, None)
        assert resent == [True]

    def test_gives_up_with_a_message(self, monkeypatch):
        for state in ("SWALLOWED", "IN_FLIGHT"):
            gs = _Game()
            resent = self._patch(monkeypatch, lambda n, s=state: s)
            _, _, message = self._run(gs)
            assert "reports no blocker" in message
            assert len(resent) == end_turn._MAX_RESENDS
            assert gs._pending_end_turn is False

    def test_a_popup_that_keeps_coming_back_is_not_closed_forever(self, monkeypatch):
        gs = _Game(popups=["NaturalWonderPopup"] * 100)
        self._patch(monkeypatch, lambda n: "SWALLOWED")
        _, _, message = self._run(gs)
        assert "reports no blocker" in message
        assert gs.dismiss_calls == end_turn._MAX_POPUP_ROUNDS

    def test_ended_in_ingame_but_active_in_gamecore_closes_the_popup(self, monkeypatch):
        """Seen live: the wonder popup keeps InGame from learning that the
        turn was re-activated."""
        gs = _Game(popups=["NaturalWonderPopup"])

        def state_of(resends):
            if gs.popups:
                return "ENDED"
            return "ADVANCED" if resends else "SWALLOWED"

        resent = self._patch(monkeypatch, state_of, gamecore_active=True)
        assert self._run(gs) == ("ADVANCED", 29, None)
        assert gs.popups == []
        assert resent == [False]

    def test_held_up_without_a_known_popup_goes_to_the_long_wait(self, monkeypatch):
        gs = _Game()
        resent = self._patch(monkeypatch, lambda n: "ENDED", gamecore_active=True)
        assert self._run(gs) == ("ENDED", 29, None)
        assert gs.dismiss_calls == 4
        assert resent == []

    def test_nothing_is_touched_once_the_turn_has_ended(self, monkeypatch):
        gs = _Game(popups=["NaturalWonderPopup"])
        resent = self._patch(monkeypatch, lambda n: "ENDED")
        assert self._run(gs) == ("ENDED", 29, None)
        assert gs.dismiss_calls == 0
        assert resent == []


class TestPollOrRecover:
    """The long wait goes back to the request only on the seat's own turn."""

    @staticmethod
    def _run(monkeypatch, advanced, active, settled=("ADVANCED", 29, None)):
        calls = []

        async def poll(gs, turn_before, seat):
            return 29, advanced

        async def reactivated(gs, seat, turn_before):
            return active

        async def settle(gs, seat, turn_before, watch):
            calls.append(watch)
            return settled

        monkeypatch.setattr(end_turn, "_poll_advanced", poll)
        monkeypatch.setattr(end_turn, "_seat_turn_reactivated", reactivated)
        monkeypatch.setattr(end_turn, "_settle_request", settle)
        watch = end_turn._RequestWatch(force=False)
        result = asyncio.run(end_turn._poll_or_recover(_Game(), _Seat(), 29, watch))
        return result, len(calls)

    def test_other_civs_playing(self, monkeypatch):
        assert self._run(monkeypatch, False, False) == ((29, False, None), 0)

    def test_advanced(self, monkeypatch):
        assert self._run(monkeypatch, True, True) == ((29, True, None), 0)

    def test_own_turn_active_is_recovered(self, monkeypatch):
        assert self._run(monkeypatch, False, True) == ((29, True, None), 1)

    def test_message_is_passed_on(self, monkeypatch):
        settled = ("SWALLOWED", 29, "Turn NOT ended")
        assert self._run(monkeypatch, False, True, settled) == (
            (29, False, "Turn NOT ended"),
            1,
        )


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
