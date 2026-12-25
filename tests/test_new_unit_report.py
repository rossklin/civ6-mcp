"""Commands that can create a unit, and the queries that describe one.

The unit itself (a purchase, a recruited Great Person, a harvest that
completes production, a city founding that grants one) is reported for the
whole batch by the world watch (test_world_watch.py). These tests cover the
commands' own results, which no longer look for the unit, and the id filters
of the Units and Cities queries.
"""

import asyncio
import logging

from civ_mcp import lua as lq
from civ_mcp.game_state import GameState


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


class TestCommandsLeaveTheUnitToTheWorldWatch:
    def test_unit_purchase(self):
        gs = _gs(
            write_lines=[["OK:PURCHASED|UNIT_BUILDER|cost=200g (had 500g)"]],
            read_lines=[],
        )
        result = asyncio.run(gs.purchase_item(65536, "UNIT", "UNIT_BUILDER"))
        assert result == "PURCHASED|UNIT_BUILDER|cost=200g (had 500g)"
        assert gs.conn.reads == []

    def test_failed_purchase(self):
        gs = _gs(
            write_lines=[["ERR:CANNOT_PURCHASE|costs 200g but you only have 50g"]],
            read_lines=[],
        )
        result = asyncio.run(gs.purchase_item(65536, "UNIT", "UNIT_BUILDER"))
        assert result == "Error: CANNOT_PURCHASE|costs 200g but you only have 50g"

    def test_harvest(self):
        gs = _gs(
            write_lines=[["OK:ACTION|UNITOPERATION_HARVEST_RESOURCE done"]],
            read_lines=[],
        )
        result = asyncio.run(gs.unit_action(7, "UNITOPERATION_HARVEST_RESOURCE"))
        assert result == "ACTION|UNITOPERATION_HARVEST_RESOURCE done"
        assert gs.conn.reads == []

    def test_recruited_great_person(self):
        gs = _gs(write_lines=[["OK:RECRUITED|Hypatia"]], read_lines=[])
        assert asyncio.run(gs.recruit_great_person(42)) == "RECRUITED|Hypatia"

    def test_patronized_great_person(self):
        gs = _gs(write_lines=[["OK:PATRONIZED|Hypatia"]], read_lines=[])
        assert asyncio.run(gs.patronize_great_person(42)) == "PATRONIZED|Hypatia"

    def test_pantheon(self):
        gs = _gs(write_lines=[["OK:PANTHEON|BELIEF_X"]], read_lines=[])
        assert asyncio.run(gs.choose_pantheon("BELIEF_X")) == "PANTHEON|BELIEF_X"


class TestCitiesQueryFilter:
    def test_no_filter_describes_every_city(self):
        lua = lq.build_cities_query()
        assert "local ONLY_IDS = nil" in lua
        assert "__ONLY_CITY_IDS__" not in lua
        assert "__MCP_" not in lua

    def test_filter_is_a_lua_set(self):
        lua = lq.build_cities_query(only_city_ids=[262147])
        assert "local ONLY_IDS = {[262147]=true}" in lua

    def test_purchasable_tiles_use_the_shared_lookup(self):
        lua = lq.build_cities_query()
        assert "print(purchasableTilesLine(c))" in lua
        assert "local function mcpBuyablePlots(" in lua
        # The engine lookup is made in the shared helper only
        assert lua.count("CityManager.GetCommandTargets(") == 1

    def test_worked_tiles_are_listed(self):
        lua = lq.build_cities_query()
        assert "print(workedTilesLine(c))" in lua
        assert "plot:GetWorkerCount()" in lua

    def test_option_tooltips_are_printed_once_before_the_cities(self):
        lua = lq.build_cities_query()
        # One call for the items of every production table, by type name
        assert lua.count("ToolTipHelper.GetToolTip(typeName, me)") == 1
        assert "proj.Description" not in lua
        assert lua.index("\nprintOptionTooltips()") < lua.index("do describeCity(")

    def test_trace_lines_are_logged_and_dropped(self, caplog):
        with caplog.at_level(logging.WARNING):
            text = lq.cities_text(
                ["BUILDING_GRANARY|-", "MCP_TRACE|1 tooltip(s) could not be read"]
            )
        assert text == "BUILDING_GRANARY|-"
        assert "cities query: 1 tooltip(s) could not be read" in caplog.text


class TestFoundCity:
    _CITY = [
        "",
        "Tikal (pop 1) at (24,20) - Food 2.0 Prod  1.0 | building: nothing (0 turns left)",
        "Production options for city Tikal (262147)",
        "UNITS:",
        "UNIT_WARRIOR|40|10|160|-",
        "Distance from Coba to Tikal is 7",
    ]

    def test_founded_city_is_described(self):
        gs = _gs(
            write_lines=[["OK:FOUNDED|24,20"], self._CITY],
            read_lines=[["OK:CITY_EXISTS|262147"]],
        )
        result = asyncio.run(gs.found_city(1310725))
        lines = result.split("\n")
        assert lines[0] == "FOUNDED|24,20|city_id:262147"
        assert lines[1] == "New city:"
        assert lines[2].startswith("Tikal (pop 1) at (24,20)")
        assert "UNIT_WARRIOR|40|10|160|-" in result
        assert result.endswith("Distance from Coba to Tikal is 7")
        assert "local ONLY_IDS = {[262147]=true}" in gs.conn.writes[1]

    def test_details_failure_keeps_the_city_id(self):
        gs = _gs(
            write_lines=[["OK:FOUNDED|24,20"], RuntimeError("boom")],
            read_lines=[["OK:CITY_EXISTS|262147"]],
        )
        result = asyncio.run(gs.found_city(1310725))
        assert result == (
            "FOUNDED|24,20|city_id:262147\nNew city: details could not be read"
        )
