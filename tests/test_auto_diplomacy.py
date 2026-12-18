"""Tests for end_turn._auto_clear_diplomacy — the silent session/deal
auto-resolve.

War declarations and denouncements are not reported from here: they reach
the agent as the game's own notifications, and a meeting from the change
tracker.
"""

import asyncio

from civ_mcp import end_turn
from civ_mcp.lua.models import DiplomacySession, PendingDeal


class _FakeConn:
    """Dispatches execute_write by builder signature."""

    def __init__(self, sessions=None):
        self._sessions = sessions or []

    async def execute_write(self, lua, timeout=5.0, perspective=True):
        if 'print("SESSION|"' in lua:
            if not self._sessions:
                return ["NONE"]
            return [
                f"SESSION|{s.other_player_id}|{s.other_civ_name}|"
                f"{s.other_leader_name}"
                for s in self._sessions
            ]
        if "CloseSession" in lua and "AddResponse" not in lua:
            # build_diplomacy_respond EXIT path
            return ["OK:SESSION_CLOSED", "---END---"]
        return []


class _FakeGS:
    def __init__(self, sessions=None, deals=None):
        self.conn = _FakeConn(sessions)
        self._deals = deals or []
        self.declined: list[int] = []
        self.cleanup_scheduled = False

    async def get_pending_deals(self):
        return list(self._deals)

    async def get_diplomacy_sessions(self):
        return list(self.conn._sessions)

    async def respond_to_deal(self, other_player_id, accept):
        assert accept is False
        self.declined.append(other_player_id)
        return f"OK:DEAL_REJECTED|P{other_player_id}"

    async def _cleanup_diplo_screen(self):
        self.cleanup_scheduled = True


def _run(gs):
    async def go():
        result = await end_turn._auto_clear_diplomacy(gs)
        await asyncio.sleep(0)  # let the scheduled cleanup task run
        return result

    return asyncio.run(go())


class TestSilentResolve:
    def test_pending_deal_declined_and_session_closed(self):
        gs = _FakeGS(
            sessions=[DiplomacySession(3, "Brazil", "Pedro II")],
            deals=[
                PendingDeal(
                    other_player_id=3,
                    other_player_name="Brazil",
                    other_leader_name="Pedro II",
                )
            ],
        )
        assert _run(gs) is True
        assert gs.declined == [3]
        assert gs.cleanup_scheduled  # view dismissal was scheduled

    def test_open_session_is_closed(self):
        gs = _FakeGS(sessions=[DiplomacySession(2, "Rome", "Trajan")])
        assert _run(gs) is True
        assert gs.cleanup_scheduled

    def test_nothing_pending(self):
        gs = _FakeGS()
        assert _run(gs) is False
        assert not gs.cleanup_scheduled


class TestAfterABatch:
    def test_sessions_are_closed(self):
        gs = _FakeGS(sessions=[DiplomacySession(2, "Rome", "Trajan")])

        async def go():
            await end_turn.clear_diplomacy_after_batch(gs)
            await asyncio.sleep(0)  # let the scheduled cleanup task run

        asyncio.run(go())
        assert gs.cleanup_scheduled is True

    def test_a_failure_is_swallowed(self):
        class _Broken:
            conn = None

        assert asyncio.run(end_turn.clear_diplomacy_after_batch(_Broken())) is None


def test_reset_after_save_load_drops_the_pending_notes():
    from civ_mcp.game_state import GameState

    gs = GameState(object())
    gs._change_notes = ["World Congress: from the abandoned timeline"]
    gs.reset_after_save_load()
    assert gs._change_notes == []
