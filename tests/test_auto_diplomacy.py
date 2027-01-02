"""Tests for end_turn._auto_clear_diplomacy — the silent session/deal
auto-resolve.

War declarations and denouncements are not reported from here: they reach
the agent as the game's own notifications, and a meeting from the change
tracker.
"""

import asyncio

import pytest

from civ_mcp import end_turn
from civ_mcp.lua.models import DiplomacySession, PendingDeal
from helpers import make_game

ROME = DiplomacySession(2, "Rome", "Trajan")


class _FakeConn:
    """Takes the EXIT of a session."""

    def __init__(self):
        self.closed = 0

    async def execute_write(self, lua, timeout=5.0, perspective=True):
        assert "CloseSession" in lua and '"EXIT" == "EXIT"' in lua
        self.closed += 1
        return ["OK:SESSION_CLOSED", "---END---"]


class _FakeGS:
    def __init__(self, sessions=(), deals=()):
        self.conn = _FakeConn()
        self._sessions = list(sessions)
        self._deals = list(deals)
        self.declined: list[int] = []

    async def get_pending_deals(self):
        return self._deals

    async def get_diplomacy_sessions(self):
        return self._sessions

    async def respond_to_deal(self, other_player_id, accept):
        assert accept is False
        self.declined.append(other_player_id)
        return f"OK:DEAL_REJECTED|P{other_player_id}"


@pytest.fixture
def screens(monkeypatch):
    """Records when the leader screen is closed."""
    closed: list[int] = []

    async def close(conn):
        closed.append(conn.closed)

    monkeypatch.setattr(end_turn, "close_leader_screen", close)
    return closed


class TestSilentResolve:
    def test_pending_deal_declined_and_session_closed(self, screens):
        deal = PendingDeal(
            other_player_id=3, other_player_name="Brazil", other_leader_name="Pedro II"
        )
        gs = _FakeGS([DiplomacySession(3, "Brazil", "Pedro II")], [deal])
        assert asyncio.run(end_turn._auto_clear_diplomacy(gs)) is True
        assert gs.declined == [3]
        assert screens == [1]  # after the session

    def test_nothing_pending(self, screens):
        assert asyncio.run(end_turn._auto_clear_diplomacy(_FakeGS())) is False
        assert screens == []


class TestClearDiplomacy:
    def test_sessions_are_closed(self, screens):
        gs = _FakeGS([ROME])
        asyncio.run(end_turn.clear_diplomacy(gs))
        assert gs.conn.closed == 1
        assert screens == [1]

    def test_a_failure_is_swallowed(self):
        class _Broken:
            conn = None

        assert asyncio.run(end_turn.clear_diplomacy(_Broken())) is None


def test_reset_after_save_load_drops_the_pending_notes():
    gs = make_game(object())
    gs._change_notes = ["World Congress: from the abandoned timeline"]
    gs.reset_after_save_load()
    assert gs._change_notes == []
