"""Tests for reporting the unit an action just created.

Recruiting or patronizing a Great Person, purchasing a unit, and a harvest
or feature removal that completes a city's production all create a unit.
GameState finds it by comparing our unit ids before and after the action,
and describes it with the Units query limited to the new ids.
"""

import asyncio

import pytest

from civ_mcp import game_state as gs_mod
from civ_mcp import lua as lq
from civ_mcp.game_state import GameState

_OLD = "UNITID|7|UNIT_WARRIOR|10|20"
_NEW = "UNITID|131078|UNIT_BUILDER|12|7"
# id|name|type|x,y|moves/max|hp/max|cs|rs|charges|targets|promo|canUp|upName|upCost|imps|religion
_NEW_DETAILS = [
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


def _gs(write_lines, read_lines) -> GameState:
    gs = GameState.__new__(GameState)
    gs.conn = _StubConnection(write_lines, read_lines)
    return gs


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    async def _instant(_seconds):
        return None

    monkeypatch.setattr(gs_mod.asyncio, "sleep", _instant)


class TestUnitsQueryFilter:
    def test_no_filter_lists_every_unit(self):
        lua = lq.build_units_query()
        assert "local ONLY_IDS = nil" in lua
        assert "__ONLY_UNIT_IDS__" not in lua

    def test_filter_is_a_lua_set_checked_in_both_unit_loops(self):
        lua = lq.build_units_query(only_unit_ids=[131078, 7])
        assert "local ONLY_IDS = {[131078]=true,[7]=true}" in lua
        assert "ONLY_IDS[u:GetID()]" in lua
        assert "ONLY_IDS[u2:GetID()]" in lua


class TestPurchase:
    def test_purchased_unit_is_described_in_full(self):
        gs = _gs(
            write_lines=[["OK:PURCHASED|UNIT_BUILDER|cost=200g (had 500g)"], _NEW_DETAILS],
            read_lines=[[_OLD], [_OLD, _NEW]],
        )
        result = asyncio.run(gs.purchase_item(65536, "UNIT", "UNIT_BUILDER"))
        lines = result.split("\n")
        assert lines[0] == "PURCHASED|UNIT_BUILDER|cost=200g (had 500g)"
        assert lines[1] == "New unit:"
        assert "Builder (UNIT_BUILDER) at (12,7)" in lines[2]
        assert "charges:3" in lines[2]
        assert "[id:131078]" in lines[2]
        assert "Can build: IMPROVEMENT_FARM" in result
        assert "unit_action: UNITOPERATION_BUILD_IMPROVEMENT(improvement)" in result
        # The details query asked for the new unit only.
        assert "local ONLY_IDS = {[131078]=true}" in gs.conn.writes[1]

    def test_unit_appearing_on_a_later_poll_is_found(self):
        gs = _gs(
            write_lines=[["OK:PURCHASED|UNIT_BUILDER|cost=200g"], _NEW_DETAILS],
            read_lines=[[_OLD], [_OLD], [_OLD], [_OLD, _NEW]],
        )
        result = asyncio.run(gs.purchase_item(65536, "UNIT", "UNIT_BUILDER"))
        assert "[id:131078]" in result

    def test_no_unit_appearing_is_reported(self):
        gs = _gs(
            write_lines=[["OK:PURCHASED|UNIT_BUILDER|cost=200g"]],
            read_lines=[[_OLD]] * 9,
        )
        result = asyncio.run(gs.purchase_item(65536, "UNIT", "UNIT_BUILDER"))
        assert "New unit: none appeared yet" in result

    def test_failed_purchase_is_not_polled(self):
        gs = _gs(
            write_lines=[["ERR:CANNOT_PURCHASE|costs 200g but you only have 50g"]],
            read_lines=[[_OLD]],
        )
        result = asyncio.run(gs.purchase_item(65536, "UNIT", "UNIT_BUILDER"))
        assert result == "Error: CANNOT_PURCHASE|costs 200g but you only have 50g"
        assert len(gs.conn.reads) == 1

    def test_building_purchase_does_not_look_for_a_unit(self):
        gs = _gs(write_lines=[["OK:PURCHASED|BUILDING_MONUMENT|cost=200g"]], read_lines=[])
        result = asyncio.run(gs.purchase_item(65536, "BUILDING", "BUILDING_MONUMENT"))
        assert result == "PURCHASED|BUILDING_MONUMENT|cost=200g"
        assert gs.conn.reads == []

    def test_snapshot_failure_is_reported(self):
        gs = _gs(
            write_lines=[["OK:PURCHASED|UNIT_BUILDER|cost=200g"]],
            read_lines=[RuntimeError("tuner down")],
        )
        result = asyncio.run(gs.purchase_item(65536, "UNIT", "UNIT_BUILDER"))
        assert "New unit: unknown (unit list could not be read)" in result

    def test_details_failure_falls_back_to_the_short_line(self):
        gs = _gs(
            write_lines=[
                ["OK:PURCHASED|UNIT_BUILDER|cost=200g"],
                RuntimeError("boom"),
                RuntimeError("boom"),
            ],
            read_lines=[[_OLD], [_OLD, _NEW]],
        )
        result = asyncio.run(gs.purchase_item(65536, "UNIT", "UNIT_BUILDER"))
        assert (
            "New unit: UNIT_BUILDER [id:131078] at (12,7) (details could not be read)"
            in result
        )

    def test_details_are_retried_when_ingame_lags(self):
        gs = _gs(
            write_lines=[["OK:PURCHASED|UNIT_BUILDER|cost=200g"], [], _NEW_DETAILS],
            read_lines=[[_OLD], [_OLD, _NEW]],
        )
        result = asyncio.run(gs.purchase_item(65536, "UNIT", "UNIT_BUILDER"))
        assert "Builder (UNIT_BUILDER) at (12,7)" in result
        assert "details could not be read" not in result


class TestUnitAction:
    def test_harvest_that_completes_a_unit_reports_it(self):
        gs = _gs(
            write_lines=[
                ["OK:ACTION|UNITOPERATION_HARVEST_RESOURCE done"],
                _NEW_DETAILS,
            ],
            read_lines=[[_OLD], [_OLD, _NEW]],
        )
        result = asyncio.run(gs.unit_action(7, "UNITOPERATION_HARVEST_RESOURCE"))
        assert result.startswith("ACTION|UNITOPERATION_HARVEST_RESOURCE done\nNew unit:")
        assert "[id:131078]" in result

    def test_harvest_without_a_new_unit_says_nothing(self):
        gs = _gs(
            write_lines=[["OK:ACTION|UNITOPERATION_REMOVE_FEATURE done"]],
            read_lines=[[_OLD]] * 4,
        )
        result = asyncio.run(gs.unit_action(7, "UNITOPERATION_REMOVE_FEATURE"))
        assert result == "ACTION|UNITOPERATION_REMOVE_FEATURE done"
        assert len(gs.conn.reads) == 4  # snapshot + 3 polls

    def test_other_actions_do_not_look_for_a_unit(self):
        gs = _gs(write_lines=[["OK:ACTION|UNITOPERATION_FORTIFY done"]], read_lines=[])
        result = asyncio.run(gs.unit_action(7, "UNITOPERATION_FORTIFY"))
        assert result == "ACTION|UNITOPERATION_FORTIFY done"
        assert gs.conn.reads == []


class TestCitiesQueryFilter:
    def test_no_filter_describes_every_city(self):
        lua = lq.build_cities_query()
        assert "local ONLY_IDS = nil" in lua
        assert "__ONLY_CITY_IDS__" not in lua
        assert "__MCP_" not in lua

    def test_filter_is_a_lua_set(self):
        lua = lq.build_cities_query(only_city_ids=[262147])
        assert "local ONLY_IDS = {[262147]=true}" in lua


class TestFoundCity:
    _CITY = [
        "",
        "Tikal (pop 1) at (24,20) - Food 2.0 Prod  1.0 | building: nothing (0 turns left)",
        "Production options for city Tikal (262147)",
        "UNITS:",
        "UNIT_WARRIOR|40|10|160|-",
        "Distance from Coba to Tikal is 7",
    ]

    def test_founded_city_and_granted_unit_are_described(self):
        gs = _gs(
            write_lines=[["OK:FOUNDED|24,20"], self._CITY, _NEW_DETAILS],
            read_lines=[[_OLD], ["OK:CITY_EXISTS|262147"], [_OLD, _NEW]],
        )
        result = asyncio.run(gs.found_city(1310725))
        lines = result.split("\n")
        assert lines[0] == "FOUNDED|24,20|city_id:262147"
        assert lines[1] == "New city:"
        assert lines[2].startswith("Tikal (pop 1) at (24,20)")
        assert "UNIT_WARRIOR|40|10|160|-" in result
        assert "Distance from Coba to Tikal is 7" in result
        assert "New unit:\n  Builder (UNIT_BUILDER) at (12,7)" in result
        assert "local ONLY_IDS = {[262147]=true}" in gs.conn.writes[1]

    def test_no_granted_unit_adds_nothing(self):
        gs = _gs(
            write_lines=[["OK:FOUNDED|24,20"], self._CITY],
            read_lines=[[_OLD], ["OK:CITY_EXISTS|262147"]] + [[_OLD]] * 3,
        )
        result = asyncio.run(gs.found_city(1310725))
        assert result.endswith("Distance from Coba to Tikal is 7")

    def test_details_failure_keeps_the_city_id(self):
        gs = _gs(
            write_lines=[["OK:FOUNDED|24,20"], RuntimeError("boom")],
            read_lines=[[_OLD], ["OK:CITY_EXISTS|262147"]] + [[_OLD]] * 3,
        )
        result = asyncio.run(gs.found_city(1310725))
        assert result == (
            "FOUNDED|24,20|city_id:262147\nNew city: details could not be read"
        )


class TestGreatPerson:
    def test_recruited_unit_is_described(self):
        details = [
            "131078|Hypatia|UNIT_GREAT_SCIENTIST|12,7|4/4|100/100|0|0|1||||0|||",
        ]
        gs = _gs(
            write_lines=[["OK:RECRUITED|Hypatia"], details],
            read_lines=[[_OLD], [_OLD, "UNITID|131078|UNIT_GREAT_SCIENTIST|12|7"]],
        )
        result = asyncio.run(gs.recruit_great_person(42))
        assert result.startswith("OK:RECRUITED|Hypatia\nNew unit:\n")
        assert "Hypatia (UNIT_GREAT_SCIENTIST) at (12,7)" in result

    def test_no_unit_keeps_the_instant_effect_note(self):
        gs = _gs(write_lines=[["OK:RECRUITED|X"]], read_lines=[[_OLD]] * 9)
        result = asyncio.run(gs.recruit_great_person(42))
        assert "some Great People take effect immediately without a unit" in result
