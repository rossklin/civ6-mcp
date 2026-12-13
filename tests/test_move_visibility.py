"""What a move reports about itself: where the unit ended up.

What the move revealed is reported for the whole batch by the world watch
(test_world_watch.py), not by the move.
"""

import asyncio

import pytest

from civ_mcp import game_state as gs_mod
from civ_mcp import lua as lq
from civ_mcp.game_state import GameState


def test_map_and_describe_queries_share_the_tile_describer():
    map_q = lq.build_map_query()
    desc_q = lq.build_describe_tiles_query([(10, 22), (24, 20)])
    for q in (map_q, desc_q):
        # injected exactly once: a token left in a comment would inject it again
        assert q.count("local function describeTile(plot)") == 1
        assert "__LUA_TILE_DESCRIBE__" not in q and "__MCP" not in q
    assert "{10, 22}, {24, 20}" in desc_q


def test_parse_described_tiles_keeps_pipes_inside_the_line():
    out = lq.parse_described_tiles(["TILE|10,22|  (10,22): COAST {F:1 P:0 G:1}, a|b"])
    assert out == {(10, 22): "  (10,22): COAST {F:1 P:0 G:1}, a|b"}


def test_tile_describer_reads_the_settler_lens_loyalty_warnings():
    for q in (lq.build_map_query(), lq.build_describe_tiles_query([(1, 2)])):
        assert "Map.GetContinentPlotsLoyalty()" in q
        assert '"[loyalty:"' in q


def test_tile_describer_trace_lines_are_logged_and_dropped(caplog):
    lines = [
        "MCP_TRACE|tile_describe|Map.GetContinentPlotsLoyalty failed: boom",
        "TILE|1,2|  (1,2): GRASS [VSL][loyalty:-6]",
    ]
    with caplog.at_level("WARNING"):
        assert lq.drop_tile_trace_lines(lines) == lines[1:]
        assert lq.parse_described_tiles(lines) == {
            (1, 2): "  (1,2): GRASS [VSL][loyalty:-6]"
        }
    assert "GetContinentPlotsLoyalty failed: boom" in caplog.text


# ── GameState: the position report of move_unit and a moving unit_action ──


class _StubConnection:
    """Queued replies; records the Lua sent to each context."""

    def __init__(self, write_lines, read_lines):
        self._write = list(write_lines)
        self._read = list(read_lines)
        self.writes: list[str] = []
        self.reads: list[str] = []

    async def execute_write(self, lua):
        self.writes.append(lua)
        reply = self._write.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    async def execute_read(self, lua):
        self.reads.append(lua)
        reply = self._read.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


def _gs(write_lines, read_lines) -> GameState:
    gs = GameState.__new__(GameState)
    gs.conn = _StubConnection(write_lines, read_lines)
    gs.spatial = None
    return gs


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    async def _instant(_seconds):
        return None

    monkeypatch.setattr(gs_mod.asyncio, "sleep", _instant)


_EXPLORE = "UNITOPERATION_AUTOMATE_EXPLORE"
_EXPLORE_OK = [f"OK:ACTION|{_EXPLORE} done"]


class TestMoveUnit:
    def test_move_reports_position(self):
        gs = _gs(
            write_lines=[["OK:MOVING_TO|6,5|from:5,5"]],
            read_lines=[["POS|6|5"]],
        )
        result = asyncio.run(gs.move_unit(7, 6, 5))
        assert result == "MOVING_TO|6,5|from:5,5|now_at:6,5|(moved dx:+1 dy:+0)"
        assert len(gs.conn.reads) == 1  # the position only

    def test_move_reports_moves_left(self):
        gs = _gs(
            write_lines=[["OK:MOVING_TO|7,5|from:5,5"]],
            read_lines=[["POS|6|5|0.5"]],
        )
        result = asyncio.run(gs.move_unit(7, 7, 5))
        assert result == (
            "MOVING_TO|7,5|from:5,5|now_at:6,5|(moved dx:+1 dy:+0)"
            "|STOPPED_MID_PATH (moves exhausted)|moves_left:0.5"
        )

    def test_unreadable_moves_left_is_left_out(self):
        gs = _gs(
            write_lines=[["OK:MOVING_TO|6,5|from:5,5"]],
            read_lines=[["POS|6|5|?|attempt to call a nil value"]],
        )
        result = asyncio.run(gs.move_unit(7, 6, 5))
        assert result == "MOVING_TO|6,5|from:5,5|now_at:6,5|(moved dx:+1 dy:+0)"

    def test_blocked_move_is_reported(self):
        gs = _gs(
            write_lines=[["OK:MOVING_TO|6,5|from:5,5"]],
            read_lines=[["POS|5|5|2", "DIAG|MOUNTAIN|impassable mountain"]],
        )
        result = asyncio.run(gs.move_unit(7, 6, 5))
        assert "|now_at:5,5|BLOCKED" in result
        assert result.endswith("|moves_left:2")


class TestMovingUnitAction:
    def test_explore_reports_position(self):
        gs = _gs(
            write_lines=[_EXPLORE_OK],
            # start position, two agreeing reads
            read_lines=[["POS|5|5"], ["POS|8|6"], ["POS|8|6"]],
        )
        result = asyncio.run(gs.unit_action(7, _EXPLORE))
        assert result == f"ACTION|{_EXPLORE} done|from:5,5|now_at:8,6"

    def test_waits_for_a_move_that_starts_late_and_takes_several_steps(self):
        gs = _gs(
            write_lines=[_EXPLORE_OK],
            read_lines=[
                ["POS|5|5"],
                ["POS|5|5"],  # not started yet
                ["POS|5|5"],
                ["POS|6|5"],  # under way
                ["POS|7|5"],
                ["POS|7|5"],  # settled
            ],
        )
        result = asyncio.run(gs.unit_action(7, _EXPLORE))
        assert result == f"ACTION|{_EXPLORE} done|from:5,5|now_at:7,5"

    def test_unit_that_stays_put_is_reported(self):
        polls = gs_mod._MOVE_START_POLLS
        gs = _gs(
            write_lines=[_EXPLORE_OK],
            read_lines=[["POS|5|5"]] * (1 + polls),
        )
        result = asyncio.run(gs.unit_action(7, _EXPLORE))
        assert result == f"ACTION|{_EXPLORE} done|at:5,5|has not moved yet"
        assert len(gs.conn.reads) == 1 + polls

    def test_failed_action_is_not_polled(self):
        gs = _gs(
            write_lines=[[f"ERR:CANNOT_START|{_EXPLORE} cannot be started now"]],
            read_lines=[["POS|5|5"]],
        )
        result = asyncio.run(gs.unit_action(7, _EXPLORE))
        assert result == f"Error: CANNOT_START|{_EXPLORE} cannot be started now"
        assert len(gs.conn.reads) == 1

    def test_unreadable_start_position_still_reports_where_the_unit_is(self):
        gs = _gs(
            write_lines=[_EXPLORE_OK],
            read_lines=[RuntimeError("tuner down"), ["POS|8|6"], ["POS|8|6"]],
        )
        result = asyncio.run(gs.unit_action(7, _EXPLORE))
        assert result == f"ACTION|{_EXPLORE} done|now_at:8,6"

    def test_unit_gone_after_the_action_is_reported(self):
        gs = _gs(
            write_lines=[_EXPLORE_OK],
            read_lines=[["POS|5|5"], ["POS|GONE"]],
        )
        result = asyncio.run(gs.unit_action(7, _EXPLORE))
        assert result.endswith("|position unknown (could not be read)")

    def test_other_actions_read_nothing(self):
        gs = _gs(write_lines=[["OK:ACTION|UNITOPERATION_FORTIFY done"]], read_lines=[])
        result = asyncio.run(gs.unit_action(7, "UNITOPERATION_FORTIFY"))
        assert result == "ACTION|UNITOPERATION_FORTIFY done"
        assert gs.conn.reads == []
