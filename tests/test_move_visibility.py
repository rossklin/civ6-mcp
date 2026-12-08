"""Post-move visibility report: builders, parsers and the appended text.

The Lua itself only runs in a live game; these tests cover the Python side:
that the templates are assembled completely, that the diff/describe output
is parsed, and that the text appended to a move result is right.
"""

import asyncio

import pytest

from civ_mcp import game_state as gs_mod
from civ_mcp import lua as lq
from civ_mcp.game_state import GameState, _format_move_visibility
from civ_mcp.lua._helpers import SENTINEL


def test_pre_move_snapshot_is_a_complete_query():
    q = lq.build_pre_move_snapshot_query()
    assert "__civmcp_vis = {" in q
    assert q.count(f'print("{SENTINEL}")') == 1  # a single terminator
    assert "__MCP" not in q


def test_visibility_diff_query_has_no_placeholders():
    q = lq.build_visibility_diff_query()
    assert "__MCP" not in q
    assert "VIS_NEW|" in q and "VIS_UNITS|" in q


def test_map_and_describe_queries_share_the_tile_describer():
    map_q = lq.build_map_query()
    desc_q = lq.build_describe_tiles_query([(10, 22), (24, 20)])
    for q in (map_q, desc_q):
        # injected exactly once: a token left in a comment would inject it again
        assert q.count("local function describeTile(plot)") == 1
        assert "__LUA_TILE_DESCRIBE__" not in q and "__MCP" not in q
    assert "{10, 22}, {24, 20}" in desc_q


def test_parse_visibility_diff():
    new, units = lq.parse_visibility_diff(["VIS_NEW|10,22;11,23", "VIS_UNITS|24,20"])
    assert new == [(10, 22), (11, 23)]
    assert units == [(24, 20)]


def test_parse_visibility_diff_empty_and_missing_snapshot():
    assert lq.parse_visibility_diff(["VIS_NEW|", "VIS_UNITS|"]) == ([], [])
    assert lq.parse_visibility_diff(["VIS_NONE"]) == ([], [])


def test_parse_described_tiles_keeps_pipes_inside_the_line():
    out = lq.parse_described_tiles(["TILE|10,22|  (10,22): COAST {F:1 P:0 G:1}, a|b"])
    assert out == {(10, 22): "  (10,22): COAST {F:1 P:0 G:1}, a|b"}


def test_format_lists_new_tiles_and_units_in_view():
    described = {
        (10, 22): "  (10,22): COAST, neighbours: E (11,22)",
        (24, 20): "  (24,20): PLAINS **[Rome SCOUT(76/100hp)]**, neighbours: E (25,20)",
    }
    text = _format_move_visibility([(10, 22)], [(24, 20)], described)
    assert text == (
        "\nRevealed 1 new tile(s):"
        "\n  (10,22): COAST, neighbours: E (11,22)"
        "\nForeign units now in view:"
        "\n  (24,20): PLAINS **[Rome SCOUT(76/100hp)]**, neighbours: E (25,20)"
    )


def test_format_keeps_count_truthful_when_a_description_is_missing():
    text = _format_move_visibility([(1, 2), (3, 4)], [], {(1, 2): "  (1,2): GRASS"})
    assert "Revealed 2 new tile(s):" in text
    assert "  (3,4): (no detail)" in text
    assert "Foreign units" not in text


def test_format_is_empty_when_nothing_changed():
    assert _format_move_visibility([], [], {}) == ""


# ── GameState: the report around move_unit and a moving unit_action ──────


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
_SNAP = ["SNAP_OK"]
_DIFF = ["VIS_NEW|10,22", "VIS_UNITS|24,20"]
_DESCRIBED = [
    "TILE|10,22|  (10,22): COAST",
    "TILE|24,20|  (24,20): PLAINS **[Rome SCOUT(76/100hp)]**",
]
_VIS_TEXT = (
    "\nRevealed 1 new tile(s):"
    "\n  (10,22): COAST"
    "\nForeign units now in view:"
    "\n  (24,20): PLAINS **[Rome SCOUT(76/100hp)]**"
)


class TestMoveUnit:
    def test_move_reports_position_and_what_came_into_view(self):
        gs = _gs(
            write_lines=[["OK:MOVING_TO|6,5|from:5,5"], _DESCRIBED],
            read_lines=[_SNAP, ["POS|6|5"], _DIFF],
        )
        result = asyncio.run(gs.move_unit(7, 6, 5))
        assert result == (
            "MOVING_TO|6,5|from:5,5|now_at:6,5|(moved dx:+1 dy:+0)" + _VIS_TEXT
        )

    def test_blocked_move_reports_no_visibility(self):
        gs = _gs(
            write_lines=[["OK:MOVING_TO|6,5|from:5,5"]],
            read_lines=[_SNAP, ["POS|5|5", "DIAG|MOUNTAIN|impassable mountain"]],
        )
        result = asyncio.run(gs.move_unit(7, 6, 5))
        assert "|now_at:5,5|BLOCKED" in result
        assert len(gs.conn.reads) == 2  # no diff query

    def test_stealth_unit_tile_is_dropped(self):
        gs = _gs(
            write_lines=[
                ["OK:MOVING_TO|6,5|from:5,5"],
                ["TILE|24,20|  (24,20): PLAINS"],
            ],
            read_lines=[_SNAP, ["POS|6|5"], ["VIS_NEW|", "VIS_UNITS|24,20"]],
        )
        result = asyncio.run(gs.move_unit(7, 6, 5))
        assert "Foreign units" not in result


class TestMovingUnitAction:
    def test_explore_reports_position_and_what_came_into_view(self):
        gs = _gs(
            write_lines=[_EXPLORE_OK, _DESCRIBED],
            # snapshot, start position, two agreeing reads, diff
            read_lines=[_SNAP, ["POS|5|5"], ["POS|8|6"], ["POS|8|6"], _DIFF],
        )
        result = asyncio.run(gs.unit_action(7, _EXPLORE))
        assert result == (
            f"ACTION|{_EXPLORE} done|from:5,5|now_at:8,6" + _VIS_TEXT
        )

    def test_waits_for_a_move_that_starts_late_and_takes_several_steps(self):
        gs = _gs(
            write_lines=[_EXPLORE_OK],
            read_lines=[
                _SNAP,
                ["POS|5|5"],
                ["POS|5|5"],  # not started yet
                ["POS|5|5"],
                ["POS|6|5"],  # under way
                ["POS|7|5"],
                ["POS|7|5"],  # settled
                ["VIS_NEW|", "VIS_UNITS|"],
            ],
        )
        result = asyncio.run(gs.unit_action(7, _EXPLORE))
        assert result == f"ACTION|{_EXPLORE} done|from:5,5|now_at:7,5"

    def test_unit_that_stays_put_is_reported_without_a_diff(self):
        polls = gs_mod._MOVE_START_POLLS
        gs = _gs(
            write_lines=[_EXPLORE_OK],
            read_lines=[_SNAP] + [["POS|5|5"]] * (1 + polls),
        )
        result = asyncio.run(gs.unit_action(7, _EXPLORE))
        assert result == f"ACTION|{_EXPLORE} done|at:5,5|has not moved yet"
        assert len(gs.conn.reads) == 2 + polls

    def test_failed_action_is_not_polled(self):
        gs = _gs(
            write_lines=[[f"ERR:CANNOT_START|{_EXPLORE} cannot be started now"]],
            read_lines=[_SNAP, ["POS|5|5"]],
        )
        result = asyncio.run(gs.unit_action(7, _EXPLORE))
        assert result == f"Error: CANNOT_START|{_EXPLORE} cannot be started now"
        assert len(gs.conn.reads) == 2

    def test_unreadable_start_position_still_reports_where_the_unit_is(self):
        gs = _gs(
            write_lines=[_EXPLORE_OK],
            read_lines=[
                _SNAP,
                RuntimeError("tuner down"),
                ["POS|8|6"],
                ["POS|8|6"],
                ["VIS_NEW|", "VIS_UNITS|"],
            ],
        )
        result = asyncio.run(gs.unit_action(7, _EXPLORE))
        assert result == f"ACTION|{_EXPLORE} done|now_at:8,6"

    def test_unit_gone_after_the_action_is_reported(self):
        gs = _gs(
            write_lines=[_EXPLORE_OK],
            read_lines=[_SNAP, ["POS|5|5"], ["POS|GONE"]],
        )
        result = asyncio.run(gs.unit_action(7, _EXPLORE))
        assert result.endswith("|position unknown (could not be read)")

    def test_other_actions_take_no_snapshot(self):
        gs = _gs(write_lines=[["OK:ACTION|UNITOPERATION_FORTIFY done"]], read_lines=[])
        result = asyncio.run(gs.unit_action(7, "UNITOPERATION_FORTIFY"))
        assert result == "ACTION|UNITOPERATION_FORTIFY done"
        assert gs.conn.reads == []
