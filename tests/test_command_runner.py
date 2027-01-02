"""The command runner: start, wait for the echo, report; and what a batch does
when the echo does not come. The Lua itself is only testable live."""

import asyncio
import json

import pytest

from civ_mcp import command_executor, command_runner, handoff
from civ_mcp import lua as lq
from civ_mcp.change_tracker import Changes
from civ_mcp.command_runner import CommandSyncError, await_echo, run_command, sync
from civ_mcp.commands import command
from civ_mcp.game_state import GameState
from civ_mcp.lua.command_sync import (
    build_command_report,
    build_command_start,
    build_no_command,
)
from helpers import make_game

_COMMAND = "local function start() end local function report(before) end"


class _Conn:
    """Queued InGame replies; the last one repeats."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.sent: list[str] = []
        self.end_turn_lock = asyncio.Lock()

    async def execute_write(self, lua):
        self.sent.append(lua)
        reply = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        if isinstance(reply, Exception):
            raise reply
        return reply


def _gs(*replies) -> GameState:
    return make_game(_Conn(*replies))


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

    def test_a_follow_up_order_is_waited_for_too(self, cleared):
        gs = _gs(["SENT|4"], ["SENT|5"], ["ERR|ATTACK_NOT_MADE|Cancelled."])
        result = asyncio.run(run_command(gs, _COMMAND))
        assert result == "Error: ATTACK_NOT_MADE|Cancelled."
        assert gs.conn.sent[1:] == [build_command_report(4), build_command_report(5)]

    def test_endless_follow_up_orders_are_stopped(self, cleared):
        with pytest.raises(CommandSyncError, match="TOO_MANY_ROUNDS"):
            asyncio.run(run_command(_gs(["SENT|1"]), _COMMAND))

    def test_a_failed_report_query_is_asked_again(self, cleared, monkeypatch):
        """The order is out: a lost reply must not pass for a failed command."""
        monkeypatch.setattr(command_runner, "SYNC_TIMEOUT_SECONDS", 5)
        gs = _gs(["SENT|1"], ConnectionError("gone"), ["OK|done"])
        assert asyncio.run(run_command(gs, _COMMAND)) == "done"
        assert cleared == []

    def test_a_caller_that_holds_the_lock(self, cleared):
        gs = _gs(["SENT|1"], ["WAIT|true"], ["OK|done"])

        async def as_end_turn_does():
            async with gs.conn.end_turn_lock:
                return await asyncio.wait_for(
                    run_command(gs, _COMMAND, lock_held=True), 5
                )

        assert asyncio.run(as_end_turn_does()) == "done"
        assert cleared == ["popups", "diplomacy"]


class TestSync:
    def test_waits_for_the_echo(self, cleared):
        gs = _gs(["SENT|3"], ["OK|"])
        asyncio.run(sync(gs))
        assert gs.conn.sent == [
            build_command_start(build_no_command()),
            build_command_report(3),
        ]

    @pytest.mark.parametrize("replies", [(["SENT|1"], ["WAIT|true"]), (["FAIL|x"],)])
    def test_raises_without_an_echo(self, cleared, replies):
        with pytest.raises(CommandSyncError):
            asyncio.run(sync(_gs(*replies)))

    @pytest.mark.parametrize(
        ("replies", "why"),
        [
            ((["SENT|1"], ["OK|"]), ""),
            ((["SENT|1"], ["WAIT|true"]), "marker reached in GameCore: true"),
            ((["FAIL|boom"],), "FAIL boom"),
            (([],), "no usable reply"),
        ],
    )
    def test_await_echo_says_why_and_closes_nothing(self, cleared, replies, why):
        result = asyncio.run(await_echo(_Conn(*replies), 0))
        assert (why in result) if why else result == ""
        assert cleared == []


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

    _PEACE = {"action": "propose_peace", "params": {"other_player_id": 3}}

    def _peace_sent(self, monkeypatch):
        @command(sync_after=True)
        async def propose_peace(self, other_player_id: int) -> str:
            return "PROPOSED"

        monkeypatch.setattr(GameState, "propose_peace", propose_peace)

    def test_other_commands_are_synced_by_the_executor(self, cleared, monkeypatch):
        self._peace_sent(monkeypatch)
        gs, out = self._run(
            monkeypatch,
            [["SENT|1"], ["OK|"], ["SENT|2"], ["OK|MOVING_TO|6,5"]],
            [self._PEACE, self._MOVES[0]],
        )
        assert out == ["propose_peace: PROPOSED", "move_unit: MOVING_TO|6,5"]
        assert gs.conn.sent[0] == build_command_start(build_no_command())

    def test_a_lost_sync_after_another_command_stops_the_batch(
        self, cleared, monkeypatch
    ):
        self._peace_sent(monkeypatch)
        _, out = self._run(
            monkeypatch, [["SENT|1"], ["WAIT|true"]], [self._PEACE, *self._MOVES]
        )
        assert out[0] == "propose_peace: PROPOSED"
        assert out[1].startswith("propose_peace: Error: SYNC_TIMEOUT|")
        assert out[2].endswith("move_unit, move_unit")

    def test_a_stopped_batch_files_no_proposal(self, cleared, monkeypatch):
        """Mailbox commands keep their place in the batch."""
        trade = {"action": "propose_trade", "params": {"other_player_id": 0, "offer_gold": 5}}
        gs, out = self._run(
            monkeypatch, [["SENT|1"], ["WAIT|true"]], [self._MOVES[0], trade]
        )
        assert out[1].endswith(": propose_trade")
        assert gs.shared.deals.pending_count == 0


class TestScripts:
    def test_scripts_are_complete(self):
        start = build_command_start(lq.build_move_unit(7, 1, 2))
        for lua in (start, build_command_report(3)):
            left = lua.replace("__MCP_command", "")
            assert "__" not in left
            assert lua.rstrip().endswith('print("---END---")')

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
