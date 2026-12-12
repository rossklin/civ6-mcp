"""Batch-wide world watch: tiles revealed, foreign units in view, and units
of ours gained or lost, whichever command caused it.

The Lua itself only runs in a live game; these tests cover the Python side:
that the template is assembled completely, that its output is parsed, the
report text, and where the executor puts it.
"""

import asyncio
import json

import pytest

from civ_mcp import command_executor
from civ_mcp import lua as lq
from civ_mcp import world_watch
from civ_mcp.command_executor import execute_commands
from civ_mcp.lua._helpers import SENTINEL
from civ_mcp.world_watch import (
    collect_world_changes,
    format_lost_units,
    format_visibility,
)

_NO_CHANGE = ["VIS_NEW|", "VIS_UNITS|"]
_NEW_BUILDER = "UNIT_NEW|131078|UNIT_BUILDER|12|7"
# id|name|type|x,y|moves/max|hp/max|cs|rs|charges|targets|promo|canUp|upName|upCost|imps|religion
_BUILDER_DETAILS = [
    "131078|Builder|UNIT_BUILDER|12,7|2/2|100/100|0|0|3||||0||IMPROVEMENT_FARM|",
    "UACTION|131078|UNITOPERATION_BUILD_IMPROVEMENT|BUILD|improvement|0|",
]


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


class _Spatial:
    def __init__(self):
        self.records: list[tuple] = []

    async def record_discovery(self, tool, unit_pos, tiles, ms):
        self.records.append((tool, unit_pos, tiles))


class _Game:
    def __init__(self, write_lines=(), read_lines=()):
        self.conn = _StubConnection(write_lines, read_lines)
        self.spatial = None

    async def set_research(self, tech_name: str) -> str:
        return f"RESEARCHING|{tech_name}"


@pytest.fixture(autouse=True)
def _no_waits(monkeypatch):
    monkeypatch.setattr(world_watch, "_DETAIL_RETRY_SECONDS", 0)
    monkeypatch.setattr(command_executor, "_FEEDBACK_SETTLE_SECONDS", 0)


def _collect(gs):
    return asyncio.run(collect_world_changes(gs))


# --- builder and parser ----------------------------------------------------


def test_query_is_complete_and_renews_the_baseline():
    q = lq.build_world_watch_query()
    assert "__MCP" not in q
    assert "__civmcp_watch = {" in q
    # one terminator per exit path: no player, no baseline, the diff
    assert q.count(f'print("{SENTINEL}")') == 3
    for tag in ("WATCH_NONE", "VIS_NEW|", "VIS_UNITS|", "UNIT_NEW|", "UNIT_LOST|"):
        assert tag in q


def test_parse_all_kinds_of_change():
    changes = lq.parse_world_watch(
        [
            "VIS_NEW|10,22;11,23",
            "VIS_UNITS|24,20",
            _NEW_BUILDER,
            "UNIT_LOST|7|UNIT_WARRIOR|10|20",
            "UNIT_NEW|bad",
            "noise",
        ]
    )
    assert changes.has_baseline
    assert changes.new_tiles == [(10, 22), (11, 23)]
    assert changes.unit_tiles == [(24, 20)]
    assert changes.new_units == {131078: ("UNIT_BUILDER", 12, 7)}
    assert changes.lost_units == {7: ("UNIT_WARRIOR", 10, 20)}


def test_parse_no_change_and_no_baseline():
    quiet = lq.parse_world_watch(_NO_CHANGE)
    assert quiet.has_baseline
    assert not (quiet.new_tiles or quiet.unit_tiles or quiet.new_units)
    assert not lq.parse_world_watch(["WATCH_NONE"]).has_baseline
    assert not lq.parse_world_watch([]).has_baseline


# --- report text -----------------------------------------------------------


def test_format_lists_new_tiles_and_units_in_view():
    described = {
        (10, 22): "  (10,22): COAST, neighbours: E (11,22)",
        (24, 20): "  (24,20): PLAINS **[Rome SCOUT(76/100hp)]**, neighbours: E (25,20)",
    }
    text = format_visibility([(10, 22)], [(24, 20)], described)
    assert text == (
        "\nRevealed 1 new tile(s):"
        "\n  (10,22): COAST, neighbours: E (11,22)"
        "\nForeign units now in view:"
        "\n  (24,20): PLAINS **[Rome SCOUT(76/100hp)]**, neighbours: E (25,20)"
    )


def test_format_keeps_count_truthful_when_a_description_is_missing():
    text = format_visibility([(1, 2), (3, 4)], [], {(1, 2): "  (1,2): GRASS"})
    assert "Revealed 2 new tile(s):" in text
    assert "  (3,4): (no detail)" in text
    assert "Foreign units" not in text


def test_format_is_empty_when_nothing_changed():
    assert format_visibility([], [], {}) == ""
    assert format_lost_units({}) == ""


# --- collect_world_changes -------------------------------------------------


def test_first_read_of_a_turn_reports_nothing():
    gs = _Game(read_lines=[["WATCH_NONE"]])
    assert _collect(gs) == []
    assert gs.conn.writes == []


def test_no_change_costs_one_query():
    gs = _Game(read_lines=[_NO_CHANGE])
    assert _collect(gs) == []
    assert gs.conn.writes == []


def test_unreadable_watch_returns_none():
    gs = _Game(read_lines=[RuntimeError("tuner down")])
    assert _collect(gs) is None


def test_revealed_tiles_and_units_in_view_are_described():
    gs = _Game(
        write_lines=[
            [
                "TILE|10,22|  (10,22): COAST",
                "TILE|24,20|  (24,20): PLAINS **[Rome SCOUT(76/100hp)]**",
            ]
        ],
        read_lines=[["VIS_NEW|10,22", "VIS_UNITS|24,20"]],
    )
    gs.spatial = _Spatial()
    assert _collect(gs) == [
        "Revealed 1 new tile(s):",
        "  (10,22): COAST",
        "Foreign units now in view:",
        "  (24,20): PLAINS **[Rome SCOUT(76/100hp)]**",
    ]
    assert gs.spatial.records == [("execute_commands", None, {(10, 22)})]


def test_stealth_unit_tile_is_dropped():
    gs = _Game(
        write_lines=[["TILE|24,20|  (24,20): PLAINS"]],
        read_lines=[["VIS_NEW|", "VIS_UNITS|24,20"]],
    )
    assert _collect(gs) == []


def test_tiles_are_still_listed_when_describing_fails():
    gs = _Game(
        write_lines=[RuntimeError("boom")],
        read_lines=[["VIS_NEW|10,22", "VIS_UNITS|"]],
    )
    assert _collect(gs) == ["Revealed 1 new tile(s):", "  (10,22): (no detail)"]


def test_new_unit_is_described_in_full():
    gs = _Game(
        write_lines=[_BUILDER_DETAILS],
        read_lines=[_NO_CHANGE + [_NEW_BUILDER]],
    )
    lines = _collect(gs)
    assert lines[0] == "New unit:"
    assert "Builder (UNIT_BUILDER) at (12,7)" in lines[1]
    assert "charges:3" in lines[1]
    assert "[id:131078]" in lines[1]
    text = "\n".join(lines)
    assert "Can build: IMPROVEMENT_FARM" in text
    assert "unit_action: UNITOPERATION_BUILD_IMPROVEMENT(improvement)" in text
    # The details query asked for the new unit only.
    assert "local ONLY_IDS = {[131078]=true}" in gs.conn.writes[0]


def test_unit_details_are_retried_when_ingame_lags():
    gs = _Game(
        write_lines=[[], _BUILDER_DETAILS],
        read_lines=[_NO_CHANGE + [_NEW_BUILDER]],
    )
    text = "\n".join(_collect(gs))
    assert "Builder (UNIT_BUILDER) at (12,7)" in text
    assert "details could not be read" not in text


def test_unit_details_failure_falls_back_to_the_short_line():
    gs = _Game(
        write_lines=[RuntimeError("boom"), RuntimeError("boom")],
        read_lines=[_NO_CHANGE + [_NEW_BUILDER]],
    )
    assert _collect(gs) == [
        "New unit: UNIT_BUILDER [id:131078] at (12,7) (details could not be read)"
    ]


def test_lost_units_are_listed():
    gs = _Game(
        read_lines=[
            _NO_CHANGE
            + ["UNIT_LOST|9|UNIT_SETTLER|3|4", "UNIT_LOST|7|UNIT_WARRIOR|10|20"]
        ]
    )
    assert _collect(gs) == [
        "Units no longer on the map:",
        "  UNIT_WARRIOR [id:7] (last recorded at (10,20))",
        "  UNIT_SETTLER [id:9] (last recorded at (3,4))",
    ]


# --- civilizations and city-states met --------------------------------------

_BRAZIL_BLOCK = [
    "  Brazil (Pedro II)  — NEUTRAL (+2) [player 3]",
    "    Can: Diplomatic Delegation, Declare Friendship",
]
# CS|pid|name|type|envoys|suzId|suzName|canSend|atWar|canLevy|levyCost|levyLeft|bonus|others
_KABUL = "CS|7|Kabul|Militaristic|0|-1|None|1|0|0|-1|-1|Double XP.|Cree:2"


def test_parse_met_players():
    changes = lq.parse_world_watch(
        _NO_CHANGE
        + ["MET_NEW|7|MINOR", "MET_NEW|3|MAJOR", "MET_NEW|x|MAJOR", "MET_NEW|9|ODD"]
    )
    assert changes.met_civs == [3]
    assert changes.met_city_states == [7]


def test_watch_query_diffs_the_met_players():
    q = lq.build_world_watch_query()
    assert "MET_NEW|" in q
    assert "met = met" in q


def test_overview_query_can_be_limited_to_some_civs():
    whole = lq.build_diplomacy_overview_query((0, 2))
    assert "__MCP" not in whole
    assert "local managed = {[0]=true,[2]=true}" in whole
    assert "local onlyIds = nil" in whole
    some = lq.build_diplomacy_overview_query((), only_player_ids=[3])
    assert "local managed = {}" in some
    assert "local onlyIds = {[3]=true}" in some


def test_city_states_query_can_be_limited():
    whole = lq.build_city_states_query()
    assert "__MCP" not in whole
    assert "local ONLY_IDS = nil" in whole
    assert "local ONLY_IDS = {[7]=true}" in lq.build_city_states_query([7])


def test_met_civ_is_described_like_the_known_civilizations_section():
    gs = _Game(write_lines=[_BRAZIL_BLOCK], read_lines=[_NO_CHANGE + ["MET_NEW|3|MAJOR"]])
    gs.managed_ids = (0, 2)
    assert _collect(gs) == ["New civilization met:"] + _BRAZIL_BLOCK
    assert "local onlyIds = {[3]=true}" in gs.conn.writes[0]
    assert "local managed = {[0]=true,[2]=true}" in gs.conn.writes[0]


def test_met_civ_details_are_retried_when_ingame_lags():
    gs = _Game(
        write_lines=[[], _BRAZIL_BLOCK], read_lines=[_NO_CHANGE + ["MET_NEW|3|MAJOR"]]
    )
    assert _collect(gs) == ["New civilization met:"] + _BRAZIL_BLOCK


def test_met_civ_without_details_still_gives_the_player_id():
    gs = _Game(
        write_lines=[RuntimeError("boom"), []],
        read_lines=[_NO_CHANGE + ["MET_NEW|3|MAJOR"]],
    )
    assert _collect(gs) == [
        "New civilization met: [player 3] (details could not be read)"
    ]


def test_met_city_state_is_described_like_the_city_states_section():
    gs = _Game(
        write_lines=[["TOKENS|2", _KABUL]],
        read_lines=[_NO_CHANGE + ["MET_NEW|7|MINOR"]],
    )
    assert _collect(gs) == [
        "New city-state met:",
        "  Kabul (Militaristic) — 0 envoys [can send] [player 7]",
        "    Other civs' envoys: Cree 2",
        "    Suzerain bonus: Double XP.",
        "  Envoy tokens available: 2 (send_envoy sends one)",
    ]
    assert "local ONLY_IDS = {[7]=true}" in gs.conn.writes[0]


def test_met_city_state_without_details_still_gives_the_player_id():
    gs = _Game(
        write_lines=[["TOKENS|2"], ["TOKENS|2"]],
        read_lines=[_NO_CHANGE + ["MET_NEW|7|MINOR"]],
    )
    assert _collect(gs) == [
        "New city-state met: [player 7] (details could not be read)"
    ]


# --- execute_commands ------------------------------------------------------
# The stub's execute_write raises for the feedback log (no reply queued is an
# IndexError), so these batches run with the world watch alone.


def _run(gs, commands) -> str:
    return asyncio.run(execute_commands(gs, json.dumps(commands), 0))


_RESEARCH = {"action": "set_research", "params": {"tech_name": "TECH_MINING"}}


def test_changes_are_reported_after_the_batch():
    gs = _Game(
        write_lines=[RuntimeError("no feedback log")],
        read_lines=[_NO_CHANGE, _NO_CHANGE + ["UNIT_LOST|7|UNIT_WARRIOR|10|20"]],
    )
    assert _run(gs, [_RESEARCH]).splitlines() == [
        "[1/1] set_research: RESEARCHING|TECH_MINING",
        "Units no longer on the map:",
        "  UNIT_WARRIOR [id:7] (last recorded at (10,20))",
    ]
    assert len(gs.conn.reads) == 2  # one before, one after


def test_late_changes_are_reported_before_the_next_batch():
    gs = _Game(
        write_lines=[RuntimeError("no feedback log")],
        read_lines=[_NO_CHANGE + ["UNIT_LOST|7|UNIT_WARRIOR|10|20"], _NO_CHANGE],
    )
    assert _run(gs, [_RESEARCH]).splitlines() == [
        "Since your last command:",
        "Units no longer on the map:",
        "  UNIT_WARRIOR [id:7] (last recorded at (10,20))",
        "[1/1] set_research: RESEARCHING|TECH_MINING",
    ]


def test_diplomacy_is_cleared_after_the_batch_and_its_notes_are_shown(monkeypatch):
    order: list[str] = []

    async def clear(gs):
        order.append(f"clear after {len(gs.conn.reads)} world read(s)")
        return ["WAR — Brazil (Pedro II) is now at war with us!"]

    monkeypatch.setattr(command_executor, "clear_diplomacy_after_batch", clear)
    gs = _Game(
        write_lines=[RuntimeError("no feedback log")],
        read_lines=[_NO_CHANGE, _NO_CHANGE + ["UNIT_LOST|7|UNIT_WARRIOR|10|20"]],
    )
    assert _run(gs, [_RESEARCH]).splitlines() == [
        "[1/1] set_research: RESEARCHING|TECH_MINING",
        "Diplomacy: WAR — Brazil (Pedro II) is now at war with us!",
        "Units no longer on the map:",
        "  UNIT_WARRIOR [id:7] (last recorded at (10,20))",
    ]
    # Sessions are closed before the world read that follows the batch.
    assert order == ["clear after 1 world read(s)"]


def test_diplomacy_is_not_cleared_when_no_command_ran(monkeypatch):
    calls: list[int] = []

    async def clear(gs):
        calls.append(1)
        return []

    monkeypatch.setattr(command_executor, "clear_diplomacy_after_batch", clear)
    gs = _Game(
        write_lines=[RuntimeError("no feedback log")], read_lines=[_NO_CHANGE]
    )
    _run(gs, [{"action": "no_such_command", "params": {}}])
    assert calls == []


def test_no_read_after_the_batch_when_no_command_ran():
    gs = _Game(
        write_lines=[RuntimeError("no feedback log")], read_lines=[_NO_CHANGE]
    )
    out = _run(gs, [{"action": "no_such_command", "params": {}}])
    assert "UNKNOWN" in out
    assert len(gs.conn.reads) == 1


def test_unreadable_watch_is_asked_once_and_the_batch_still_runs():
    gs = _Game(
        write_lines=[RuntimeError("no feedback log")],
        read_lines=[RuntimeError("tuner down")],
    )
    assert _run(gs, [_RESEARCH]) == "[1/1] set_research: RESEARCHING|TECH_MINING"
    assert len(gs.conn.reads) == 1


def test_a_long_report_is_cut_on_a_line_break():
    tiles = ";".join(f"{i},22" for i in range(100))
    described = [f"TILE|{i},22|  ({i},22): " + "x" * 180 for i in range(100)]
    gs = _Game(
        write_lines=[RuntimeError("no feedback log"), described],
        read_lines=[_NO_CHANGE, [f"VIS_NEW|{tiles}", "VIS_UNITS|"]],
    )
    lines = _run(gs, [_RESEARCH]).splitlines()
    assert lines[1] == "Revealed 100 new tile(s):"
    assert lines[-1].endswith("more line(s) not shown)")
    body = "\n".join(lines[1:-1])
    assert len(body) <= command_executor._MAX_WORLD_CHARS
