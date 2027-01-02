"""The command runner: start, wait for the echo, report; and what a batch does
when the echo does not come. The Lua itself is only testable live."""

import asyncio
import json

import pytest

from civ_mcp import command_executor, command_runner, handoff
from civ_mcp import lua as lq
from civ_mcp.change_tracker import Changes
from civ_mcp.command_runner import CommandSyncError, run_command
from civ_mcp.game_state import GameState
from civ_mcp.lua.command_sync import build_command_report, build_command_start

_COMMAND = "local function start() end local function report(before) end"


class _Conn:
    """Queued InGame replies; the last one repeats."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.sent: list[str] = []
        self.end_turn_lock = asyncio.Lock()

    async def execute_write(self, lua):
        self.sent.append(lua)
        return self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]


def _gs(*replies) -> GameState:
    return GameState(_Conn(*replies))


@pytest.fixture
def cleared(monkeypatch):
    """Short timeouts; records each attempt to clear the screens."""
    calls: list[str] = []

    async def dismiss(conn):
        assert conn.end_turn_lock.locked()
        calls.append("popups")
        return "No popups to dismiss."

    async def diplomacy(gs):
        calls.append("diplomacy")

    monkeypatch.setattr(command_runner, "dismiss_popup", dismiss)
    monkeypatch.setattr(command_runner, "clear_diplomacy", diplomacy)
    monkeypatch.setattr(command_runner, "POLL_SECONDS", 0)
    monkeypatch.setattr(command_runner, "SYNC_TIMEOUT_SECONDS", 0)
    monkeypatch.setattr(command_runner, "CLEARED_TIMEOUT_SECONDS", 0)
    return calls


class TestRunCommand:
    def test_waits_for_the_echo_and_returns_the_report(self, cleared, monkeypatch):
        monkeypatch.setattr(command_runner, "SYNC_TIMEOUT_SECONDS", 5)
        gs = _gs(["SENT|12"], ["WAIT|false"], ["WAIT|true"], ["OK|MOVED|a\nb"])
        assert asyncio.run(run_command(gs, _COMMAND)) == "MOVED|a\nb"
        assert _COMMAND in gs.conn.sent[0]
        assert gs.conn.sent[1:] == [build_command_report(12)] * 3
        assert cleared == []

    def test_a_refused_command_is_not_waited_for(self, cleared):
        gs = _gs(["ERR|NO_MOVES|None left."])
        assert asyncio.run(run_command(gs, _COMMAND)) == "Error: NO_MOVES|None left."
        assert len(gs.conn.sent) == 1

    def test_an_order_that_failed_is_an_error(self, cleared):
        gs = _gs(["SENT|1"], ["ERR|NOT_DONE|The game dropped it."])
        result = asyncio.run(run_command(gs, _COMMAND))
        assert result == "Error: NOT_DONE|The game dropped it."

    @pytest.mark.parametrize(
        "replies", [(["FAIL|boom"],), (["SENT|1"], ["FAIL|boom"])]
    )
    def test_a_script_error_is_logged_and_reported(self, cleared, caplog, replies):
        result = asyncio.run(run_command(_gs(*replies), _COMMAND))
        assert result.startswith("Error: SCRIPT_FAILED|") and "boom" in result
        assert "boom" in caplog.text

    def test_screens_are_closed_once_when_the_echo_is_late(self, cleared):
        gs = _gs(["SENT|1"], ["WAIT|true"], ["OK|done"])
        assert asyncio.run(run_command(gs, _COMMAND)) == "done"
        assert cleared == ["popups", "diplomacy"]

    @pytest.mark.parametrize(
        ("wait", "said"),
        [("WAIT|true", "has carried the order out"), ("WAIT|false", "order was sent")],
    )
    def test_gives_up_after_closing_the_screens(self, cleared, wait, said):
        with pytest.raises(CommandSyncError, match=said):
            asyncio.run(run_command(_gs(["SENT|1"], [wait]), _COMMAND))
        assert cleared == ["popups", "diplomacy"]

    @pytest.mark.parametrize("replies", [([],), (["SENT|1"], ["LOST"])])
    def test_an_unconfirmed_order_raises(self, cleared, replies):
        with pytest.raises(CommandSyncError):
            asyncio.run(run_command(_gs(*replies), _COMMAND))


class TestBatch:
    def _run(self, monkeypatch, replies, commands):
        async def no_changes(gs):
            return Changes(feedback_ok=False, world_ok=False)

        monkeypatch.setattr(command_executor, "collect_changes", no_changes)
        gs = _gs(*replies)
        out = asyncio.run(command_executor.execute_commands(gs, json.dumps(commands)))
        return gs, out

    _MOVES = [
        {"action": "move_unit", "params": {"unit_id": 7, "target_x": x, "target_y": 5}}
        for x in (6, 8)
    ]

    def test_moves_run_one_after_the_other(self, cleared, monkeypatch):
        gs, out = self._run(
            monkeypatch,
            [["SENT|1"], ["OK|MOVING_TO|6,5"], ["SENT|2"], ["OK|MOVING_TO|8,5"]],
            self._MOVES,
        )
        assert out == ["move_unit: MOVING_TO|6,5", "move_unit: MOVING_TO|8,5"]
        assert "local targetX, targetY = 6, 5" in gs.conn.sent[0]
        assert "local targetX, targetY = 8, 5" in gs.conn.sent[2]

    def test_a_lost_sync_stops_the_batch(self, cleared, monkeypatch):
        gs, out = self._run(
            monkeypatch,
            [["SENT|1"], ["WAIT|true"]],
            [*self._MOVES, {"action": "skip_unit", "params": {"unit_id": 7}}],
        )
        assert len(out) == 2
        assert out[0].startswith("move_unit: Error: SYNC_TIMEOUT|")
        assert out[1].startswith("NOT RUN") and out[1].endswith("move_unit, skip_unit")
        assert sum("local function start()" in lua for lua in gs.conn.sent) == 1

    def test_a_refused_move_does_not_stop_the_batch(self, cleared, monkeypatch):
        _, out = self._run(
            monkeypatch,
            [["ERR|NO_MOVES|x"], ["SENT|1"], ["OK|MOVING_TO|8,5"]],
            self._MOVES,
        )
        assert out == ["move_unit: Error: NO_MOVES|x", "move_unit: MOVING_TO|8,5"]


class TestScripts:
    def test_scripts_are_complete(self):
        start = build_command_start(lq.build_move_unit(7, 1, 2))
        for lua in (start, build_command_report(3)):
            left = lua.replace("__MCP_command", "")
            assert "__" not in left
            assert lua.rstrip().endswith('print("---END---")')

    def test_the_command_does_not_print(self):
        """report() runs from a later script, where its prints are dropped."""
        assert "print(" not in lq.build_move_unit(7, 1, 2)

    def test_install_needs_both_listeners(self):
        class Conn:
            def __init__(self, marker):
                self.marker = marker

            async def execute_write(self, lua, perspective=True):
                assert "LuaEvents.MCP_CommandEcho.Add" in lua and not perspective
                return ["CMDECHO|installed"]

            async def execute_read(self, lua, perspective=True):
                assert "GameEvents.MCP_CommandMarker.Add" in lua and not perspective
                return self.marker

        def install(marker):
            return asyncio.run(handoff.install_command_sync(Conn(marker)))

        assert install(["CMDMARKER|installed"]) == "installed"
        assert install([]) == "unknown"
