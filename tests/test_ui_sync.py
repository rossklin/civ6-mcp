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
    def __init__(self, ui=FRESH, active=True):
        self.end_turn_lock = asyncio.Lock()
        self.ui = ui
        self.active = active
        self.ui_reads = 0

    async def execute_read(self, lua, perspective=True):
        assert perspective is False
        assert self.end_turn_lock.locked()
        return _lines(FRESH, self.active)

    async def execute_write(self, lua, perspective=True):
        assert perspective is False
        self.ui_reads += 1
        return _lines(self.ui)


@pytest.fixture
def steps(monkeypatch):
    """Records the popup clean-up and the wait for the echo. ``steps.echo`` is
    what the wait answers: "" when the echo came."""

    class Steps(list):
        echo = ""

    steps = Steps()

    async def dismiss(conn):
        assert conn.end_turn_lock.locked()
        steps.append("popups")
        return "Dismissed: WonderBuiltPopup"

    async def echo(conn, timeout):
        assert conn.end_turn_lock.locked()
        assert timeout == ui_sync.SETTLE_TIMEOUT_SECONDS
        steps.append("echo")
        return steps.echo

    monkeypatch.setattr(ui_sync, "dismiss_popup", dismiss)
    monkeypatch.setattr(ui_sync, "await_echo", echo)
    return steps


def _settle(conn):
    return asyncio.run(ui_sync.settle_ui(conn, 1))


class TestSettleUi:
    def test_closes_popups_once_and_waits_for_the_echo(self, steps):
        conn = FakeConn()
        assert _settle(conn) is True
        assert steps == ["popups", "echo"]
        assert not conn.end_turn_lock.locked()

    def test_no_echo_is_logged_with_the_popups(self, steps, caplog):
        """Also the answer when the listeners are missing after a save load."""
        steps.echo = "ERR SYNC_NOT_INSTALLED"
        with caplog.at_level(logging.WARNING):
            assert _settle(FakeConn()) is False
        assert "SYNC_NOT_INSTALLED" in caplog.text
        assert "WonderBuiltPopup" in caplog.text

    def test_touches_nothing_when_the_seat_is_not_on_turn(self, steps):
        """An InGame query while other players move can stall them."""
        conn = FakeConn(active=False)
        assert _settle(conn) is True
        assert steps == [] and conn.ui_reads == 0

    def test_a_failing_check_is_logged_and_does_not_raise(self, steps, caplog):
        conn = FakeConn()

        async def broken(lua, perspective=True):
            return ["ERR|boom"]

        conn.execute_read = broken
        with caplog.at_level(logging.WARNING):
            assert _settle(conn) is False
        assert "UI sync check for P1 failed" in caplog.text
        assert "boom" in caplog.text

    def test_a_difference_after_the_echo_is_logged(self, steps, caplog):
        """The temporary check of the echo itself."""
        with caplog.at_level(logging.WARNING):
            assert _settle(FakeConn(ui=STALE)) is True
        assert "unit 7 moves: 0.00 in the interface, 3.00 in the game" in caplog.text


def test_a_unit_only_one_context_knows_is_a_difference():
    assert ui_sync.snapshot_differences({"unit 8 moves": "2.00"}, {}) == [
        "unit 8 moves: missing in the interface, 2.00 in the game"
    ]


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
