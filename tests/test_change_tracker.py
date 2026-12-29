"""The change tracker: what changed since the seat's last read, reported the
same way before and after a command batch and at the top of the game state.

The Lua itself only runs in a live game; these tests cover the Python side:
that the world watch template is assembled completely, that its output is
parsed, the report text, and where the executor and the game state put it.
"""

import asyncio
import json

import pytest

from civ_mcp import change_tracker, command_executor, end_turn
from civ_mcp import lua as lq
from civ_mcp.change_tracker import (
    collect_changes,
    collect_world_changes,
    format_visibility,
)
from civ_mcp.command_executor import execute_commands
from civ_mcp.lua._helpers import SENTINEL

_NO_CHANGE = ["VIS_NEW|", "VIS_UNITS|", "VIS_NEUTRAL|"]
_NEW_BUILDER = "UNIT_NEW|131078|UNIT_BUILDER|12|7"
# id|name|type|x,y|moves/max|hp/max|cs|rs|charges|targets|promo|canUp|upName|upCost|imps|religion
_BUILDER_DETAILS = [
    "131078|Builder|UNIT_BUILDER|12,7|2/2|100/100|0|0|3||||0||IMPROVEMENT_FARM|",
    "UACTION|131078|UNITOPERATION_BUILD_IMPROVEMENT|BUILD|improvement|0|",
]
_LOST_WARRIOR = [
    "TXT|Units no longer on the map:",
    "TXT|  UNIT_WARRIOR [id:7] (last recorded at (10,20))",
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
        self._change_notes: list[str] = []
        self._congress_due_turn = None

    async def set_research(self, tech_name: str) -> str:
        return f"RESEARCHING|{tech_name}"


@pytest.fixture(autouse=True)
def _no_waits(monkeypatch):
    monkeypatch.setattr(change_tracker, "_DETAIL_RETRY_SECONDS", 0)
    monkeypatch.setattr(command_executor, "_FEEDBACK_SETTLE_SECONDS", 0)


def _collect(gs):
    return asyncio.run(collect_world_changes(gs))


# --- builder and parser ----------------------------------------------------


def test_query_is_complete_and_renews_the_baseline():
    q = lq.build_world_watch_query()
    assert "__MCP" not in q
    assert "__civmcp_changes[me] = {" in q
    assert "local baselineOnly = false" in q
    # one terminator per exit path: no player, baseline kept, no baseline, the
    # diff
    assert q.count(f'print("{SENTINEL}")') == 4
    for tag in (
        "WATCH_NONE",
        "VIS_NEW|",
        "VIS_UNITS|",
        "VIS_NEUTRAL|",
        "UNIT_NEW|",
        "MET_NEW|",
        "TXT|",
    ):
        assert tag in q


def test_baseline_is_kept_per_player_and_across_turns():
    """Several seats share the GameCore state, and the first read of a turn
    must report what happened since the seat's last read on its previous
    turn."""
    q = lq.build_world_watch_query()
    assert "local snap = __civmcp_changes[me]" in q


def test_only_neutral_units_depend_on_the_turn_of_the_baseline():
    """They are news during the seat's own turn, not across the rollover."""
    q = lq.build_world_watch_query()
    # A baseline recorded at install has no turn: it is from another player's.
    assert "turn = not baselineOnly and turn or nil, rev = rev" in q
    assert q.count("snap.turn") == 1
    assert "if snap.neutral and snap.turn == turn then" in q


def test_free_cities_are_hostile():
    assert "pid >= 62 or p:IsBarbarian()" in lq.build_world_watch_query()


def test_watch_query_tracks_hostiles_hp_cities_and_completions():
    q = lq.build_world_watch_query()
    for part in (
        "IsAtWarWith",
        "IsBarbarian",
        "GetMaxDamage() - u:GetDamage()",
        "GetPopulation()",
        "HasTech(",
        "HasCivic(",
        "met = met",
    ):
        assert part in q


def test_parse_all_kinds_of_change(caplog):
    changes = lq.parse_world_watch(
        [
            "VIS_NEW|10,22;11,23",
            "VIS_UNITS|24,20",
            "VIS_NEUTRAL|5,6;7,8",
            _NEW_BUILDER,
            "UNIT_NEW|bad",
            "TXT|Unit HP changes:",
            "TXT|  UNIT_WARRIOR [id:7] at (3,4): HP 100 -> 64/100",
            "MCP_TRACE|world_watch|city scan failed: boom",
            "noise",
        ]
    )
    assert changes.has_baseline
    assert changes.new_tiles == [(10, 22), (11, 23)]
    assert changes.hostile_tiles == [(24, 20)]
    assert changes.neutral_tiles == [(5, 6), (7, 8)]
    assert changes.new_units == {131078: ("UNIT_BUILDER", 12, 7)}
    assert changes.text == [
        "Unit HP changes:",
        "  UNIT_WARRIOR [id:7] at (3,4): HP 100 -> 64/100",
    ]
    assert "city scan failed: boom" in caplog.text


def test_parse_no_change_and_no_baseline():
    quiet = lq.parse_world_watch(_NO_CHANGE)
    assert quiet.has_baseline
    assert not (quiet.new_tiles or quiet.hostile_tiles or quiet.neutral_tiles)
    assert not (quiet.new_units or quiet.text)
    assert not lq.parse_world_watch(["WATCH_NONE"]).has_baseline
    assert not lq.parse_world_watch([]).has_baseline


# --- report text -----------------------------------------------------------


def test_format_lists_new_tiles_and_foreign_units_in_view():
    described = {
        (10, 22): "  (10,22): COAST, neighbours: E (11,22)",
        (24, 20): "  (24,20): PLAINS **[Rome SCOUT(76/100hp)]**, neighbours: E (25,20)",
        (5, 6): "  (5,6): GRASS **[Kabul WARRIOR(100/100hp)]**",
    }
    text = format_visibility([(10, 22)], [(24, 20)], [(5, 6)], described)
    assert text == (
        "\nRevealed 1 new tile(s):"
        "\n  (10,22): COAST, neighbours: E (11,22)"
        "\nHostile units now in view:"
        "\n  (24,20): PLAINS **[Rome SCOUT(76/100hp)]**, neighbours: E (25,20)"
        "\nNeutral units now in view (not at war with you):"
        "\n  (5,6): GRASS **[Kabul WARRIOR(100/100hp)]**"
    )


def test_format_keeps_count_truthful_when_a_description_is_missing():
    text = format_visibility([(1, 2), (3, 4)], [], [], {(1, 2): "  (1,2): GRASS"})
    assert "Revealed 2 new tile(s):" in text
    assert "  (3,4): (no detail)" in text
    assert "units now in view" not in text


def test_format_is_empty_when_nothing_changed():
    assert format_visibility([], [], [], {}) == ""


# --- collect_world_changes -------------------------------------------------


def test_first_read_reports_nothing():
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


def test_revealed_tiles_and_hostile_units_are_described():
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
        "Hostile units now in view:",
        "  (24,20): PLAINS **[Rome SCOUT(76/100hp)]**",
    ]
    assert gs.spatial.records == [("change_tracker", None, {(10, 22)})]


def test_neutral_units_are_described():
    gs = _Game(
        write_lines=[["TILE|5,6|  (5,6): GRASS **[Kabul WARRIOR(100/100hp)]**"]],
        read_lines=[["VIS_NEW|", "VIS_UNITS|", "VIS_NEUTRAL|5,6"]],
    )
    assert _collect(gs) == [
        "Neutral units now in view (not at war with you):",
        "  (5,6): GRASS **[Kabul WARRIOR(100/100hp)]**",
    ]


def test_stealth_unit_tiles_are_dropped():
    gs = _Game(
        write_lines=[["TILE|24,20|  (24,20): PLAINS", "TILE|5,6|  (5,6): GRASS"]],
        read_lines=[["VIS_NEW|", "VIS_UNITS|24,20", "VIS_NEUTRAL|5,6"]],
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


def test_finished_lines_follow_the_described_ones():
    gs = _Game(
        write_lines=[_BUILDER_DETAILS],
        read_lines=[_NO_CHANGE + [_NEW_BUILDER] + _LOST_WARRIOR + ["TXT|Research complete: Mining"]],
    )
    lines = _collect(gs)
    assert lines[0] == "New unit:"
    assert lines[-3:] == [
        "Units no longer on the map:",
        "  UNIT_WARRIOR [id:7] (last recorded at (10,20))",
        "Research complete: Mining",
    ]


def test_a_long_report_is_cut_on_a_line_break():
    n = 400
    tiles = ";".join(f"{i},22" for i in range(n))
    described = [f"TILE|{i},22|  ({i},22): " + "x" * 180 for i in range(n)]
    gs = _Game(write_lines=[described], read_lines=[[f"VIS_NEW|{tiles}", "VIS_UNITS|"]])
    lines = _collect(gs)
    assert lines[0] == f"Revealed {n} new tile(s):"
    assert lines[-1].endswith("more line(s) not shown)")
    assert len("\n".join(lines[:-1])) <= change_tracker.MAX_WORLD_CHARS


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


# --- collect_changes: notes, feedback and world in one report ---------------


def test_changes_put_notes_feedback_and_world_together():
    gs = _Game(
        write_lines=[["FX|5|9|S|-1|-1|Your Warrior attacked!||", "FX_SEQ|5"]],
        read_lines=[_NO_CHANGE + _LOST_WARRIOR],
    )
    gs._change_notes = ["World Congress: the session opened for your civ."]
    changes = asyncio.run(collect_changes(gs))
    assert changes.lines == [
        "World Congress: the session opened for your civ.",
        "    game: Your Warrior attacked!",
        "Units no longer on the map:",
        "  UNIT_WARRIOR [id:7] (last recorded at (10,20))",
    ]
    assert changes.feedback_ok and changes.world_ok
    assert gs._change_notes == []  # drained


def test_notifications_are_part_of_the_changes():
    gs = _Game(
        write_lines=[
            [
                "FX|5|9|N|-1|-1|Declaration of War|NOTIFICATION_DECLARE_WAR|War."
                "|CLOSED",
                "FX|6|9|P|-1|-1|Ur completed production of UNIT_SLINGER||",
                "FX_SEQ|6",
            ]
        ],
        read_lines=[_NO_CHANGE],
    )
    changes = asyncio.run(collect_changes(gs))
    assert changes.lines == [
        "    game: Notification: Declaration of War - War.",
        "    game: Ur completed production of UNIT_SLINGER",
    ]


def test_a_congress_held_since_the_last_read_is_reported(monkeypatch):
    async def outcome(gs):
        return ["World Congress: the session was held."]

    monkeypatch.setattr(end_turn, "congress_outcome_notes", outcome)
    gs = _Game(write_lines=[["FX_SEQ|4"]], read_lines=[_NO_CHANGE])
    changes = asyncio.run(collect_changes(gs))
    assert changes.lines == ["World Congress: the session was held."]


def test_unreadable_sources_are_flagged():
    gs = _Game(
        write_lines=[RuntimeError("no feedback log")],
        read_lines=[RuntimeError("tuner down")],
    )
    changes = asyncio.run(collect_changes(gs))
    assert changes.lines == []
    assert not changes.feedback_ok and not changes.world_ok


# --- execute_commands ------------------------------------------------------
# The stub's execute_write raises for the feedback log, so these batches run
# with the world watch alone.


def _run(gs, commands) -> str:
    lines = asyncio.run(execute_commands(gs, json.dumps(commands)))
    assert isinstance(lines, list) and all(isinstance(s, str) for s in lines)
    return "\n".join(lines)


_RESEARCH = {"action": "set_research", "params": {"tech_name": "TECH_MINING"}}


def test_changes_are_reported_after_the_batch():
    gs = _Game(
        write_lines=[RuntimeError("no feedback log")],
        read_lines=[_NO_CHANGE, _NO_CHANGE + _LOST_WARRIOR],
    )
    assert _run(gs, [_RESEARCH]).splitlines() == [
        "set_research: RESEARCHING|TECH_MINING",
        "Units no longer on the map:",
        "  UNIT_WARRIOR [id:7] (last recorded at (10,20))",
    ]
    assert len(gs.conn.reads) == 2  # one before, one after


def test_late_changes_and_notes_are_reported_before_the_next_batch():
    gs = _Game(
        write_lines=[RuntimeError("no feedback log")],
        read_lines=[_NO_CHANGE + _LOST_WARRIOR, _NO_CHANGE],
    )
    gs._change_notes = ["World Congress: a note."]
    assert _run(gs, [_RESEARCH]).splitlines() == [
        "Since your last command:",
        "World Congress: a note.",
        "Units no longer on the map:",
        "  UNIT_WARRIOR [id:7] (last recorded at (10,20))",
        "set_research: RESEARCHING|TECH_MINING",
    ]


def test_diplomacy_is_cleared_after_the_batch_before_the_world_read(monkeypatch):
    order: list[str] = []

    async def clear(gs):
        order.append(f"clear after {len(gs.conn.reads)} world read(s)")

    monkeypatch.setattr(command_executor, "clear_diplomacy", clear)
    gs = _Game(
        write_lines=[RuntimeError("no feedback log")],
        read_lines=[_NO_CHANGE, _NO_CHANGE],
    )
    _run(gs, [_RESEARCH])
    assert order == ["clear after 1 world read(s)"]


def test_diplomacy_is_not_cleared_when_no_command_ran(monkeypatch):
    calls: list[int] = []

    async def clear(gs):
        calls.append(1)

    monkeypatch.setattr(command_executor, "clear_diplomacy", clear)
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
    assert _run(gs, [_RESEARCH]) == "set_research: RESEARCHING|TECH_MINING"
    assert len(gs.conn.reads) == 1
