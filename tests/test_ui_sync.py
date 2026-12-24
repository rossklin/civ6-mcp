"""Tests for the wait until InGame has caught up with GameCore (ui_sync)."""

import asyncio
import logging

import pytest

from civ_mcp import ui_sync
from civ_mcp.lua import SENTINEL, build_sync_snapshot, parse_sync_snapshot

FRESH = {"gold": "155.81", "unit 7 moves": "3.00"}
STALE = {"gold": "155.81", "unit 7 moves": "0.00"}


def _lines(values, active=True):
    return [f"SEAT_ACTIVE|{str(active).lower()}"] + [
        f"VALUE|{name}|{value}" for name, value in values.items()
    ]


class FakeConn:
    """GameCore always answers ``core``; InGame answers ``ui`` in order and
    then keeps giving the last one."""

    def __init__(self, ui, core=FRESH, active=True):
        self.end_turn_lock = asyncio.Lock()
        self.ui = list(ui)
        self.core = core
        self.active = active
        self.ui_reads = 0

    async def execute_read(self, lua, perspective=True):
        assert perspective is False
        assert self.end_turn_lock.locked()
        return _lines(self.core, self.active)

    async def execute_write(self, lua, perspective=True):
        assert perspective is False
        self.ui_reads += 1
        values = self.ui.pop(0) if len(self.ui) > 1 else self.ui[0]
        return _lines(values)


@pytest.fixture
def popups(monkeypatch):
    """What dismiss_popup answers, in order; nothing to close after that."""
    answers: list[str] = []
    calls: list[str] = []

    async def fake_dismiss(conn):
        answer = answers.pop(0) if answers else "No popups to dismiss."
        calls.append(answer)
        return answer

    monkeypatch.setattr(ui_sync, "dismiss_popup", fake_dismiss)
    monkeypatch.setattr(ui_sync, "SETTLE_POLL_SECONDS", 0)
    answers_and_calls = type("Popups", (), {"answers": answers, "calls": calls})
    return answers_and_calls


def _settle(conn):
    return asyncio.run(ui_sync.settle_ui(conn, 1))


class TestSettleUi:
    def test_one_round_when_the_contexts_agree(self, popups):
        conn = FakeConn([FRESH])
        assert _settle(conn) == []
        assert conn.ui_reads == 1
        assert not conn.end_turn_lock.locked()

    def test_closes_the_popup_and_waits_for_the_ui(self, popups):
        popups.answers.append("Dismissed: WonderBuiltPopup")
        conn = FakeConn([STALE, STALE, FRESH])
        assert _settle(conn) == []
        assert conn.ui_reads == 3

    def test_looks_again_after_closing_a_popup(self, popups):
        """The compared values can agree although the popup held an event."""
        popups.answers.append("Dismissed: WonderBuiltPopup")
        conn = FakeConn([FRESH])
        assert _settle(conn) == []
        assert conn.ui_reads == 2

    def test_closes_a_second_popup_that_the_first_one_held_back(self, popups):
        popups.answers += [
            "Dismissed: WonderBuiltPopup",
            "Dismissed: EraCompletePopup",
        ]
        conn = FakeConn([STALE, STALE, FRESH])
        assert _settle(conn) == []
        assert popups.calls[:2] == [
            "Dismissed: WonderBuiltPopup",
            "Dismissed: EraCompletePopup",
        ]

    def test_gives_up_with_the_differences(self, popups, monkeypatch, caplog):
        monkeypatch.setattr(ui_sync, "SETTLE_TIMEOUT_SECONDS", 0)
        with caplog.at_level(logging.WARNING):
            left = _settle(FakeConn([STALE]))
        assert left == ["unit 7 moves: 0.00 in the interface, 3.00 in the game"]
        assert "still behind for P1" in caplog.text

    def test_touches_nothing_when_the_seat_is_not_on_turn(self, popups):
        """An InGame query while other players move can stall them."""
        conn = FakeConn([STALE], active=False)
        assert _settle(conn) == []
        assert conn.ui_reads == 0
        assert popups.calls == []

    def test_a_failing_check_is_logged_and_does_not_raise(self, popups, caplog):
        conn = FakeConn([FRESH])

        async def broken(lua, perspective=True):
            return ["ERR|boom"]

        conn.execute_read = broken
        with caplog.at_level(logging.WARNING):
            assert _settle(conn) == []
        assert "UI sync check for P1 failed" in caplog.text
        assert "boom" in caplog.text


class TestDifferences:
    def test_a_unit_only_one_context_knows_is_a_difference(self):
        assert ui_sync.snapshot_differences({"unit 8 moves": "2.00"}, {}) == [
            "unit 8 moves: missing in the interface, 2.00 in the game"
        ]

    def test_the_warning_shortens_a_long_list(self):
        text = ui_sync.stale_state_warning([f"d{i}" for i in range(8)])
        assert "d4; and 3 more" in text
        assert "d5" not in text


class TestSnapshotLua:
    def test_placeholders_are_filled(self):
        lua = build_sync_snapshot(2)
        assert "local seat = 2" in lua
        assert "__MCP_" not in lua
        assert SENTINEL in lua

    def test_parse(self):
        assert parse_sync_snapshot(_lines(FRESH)) == (True, FRESH)
        assert parse_sync_snapshot(_lines({}, active=False)) == (False, {})

    @pytest.mark.parametrize("lines", [[], ["VALUE|gold|1"], ["SEAT_ACTIVE|true", "ERR|x"]])
    def test_an_incomplete_reply_is_refused(self, lines):
        with pytest.raises(ValueError):
            parse_sync_snapshot(lines)
