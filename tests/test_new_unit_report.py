"""The id filters of the Units and Cities queries, and found_city, which
describes the new city through one of them. New units are reported for the
whole batch by the world watch (test_world_watch.py)."""

import asyncio
import logging

from civ_mcp import lua as lq
from civ_mcp.game_state import GameState


class _StubConnection:
    """Queued InGame replies; records the Lua sent."""

    def __init__(self, replies):
        self._replies = list(replies)
        self.writes: list[str] = []

    async def execute_write(self, lua):
        self.writes.append(lua)
        reply = self._replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


def _gs(*replies) -> GameState:
    gs = GameState.__new__(GameState)
    gs.conn = _StubConnection(replies)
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
        gs = _gs(["SENT|1"], ["OK|FOUNDED|24,20|city_id:262147"], self._CITY)
        result = asyncio.run(gs.found_city(1310725))
        lines = result.split("\n")
        assert lines[0] == "FOUNDED|24,20|city_id:262147"
        assert lines[1] == "New city:"
        assert lines[2].startswith("Tikal (pop 1) at (24,20)")
        assert "UNIT_WARRIOR|40|10|160|-" in result
        assert result.endswith("Distance from Coba to Tikal is 7")
        assert "local ONLY_IDS = {[262147]=true}" in gs.conn.writes[2]

    def test_details_failure_keeps_the_city_id(self):
        gs = _gs(
            ["SENT|1"], ["OK|FOUNDED|24,20|city_id:262147"], RuntimeError("boom")
        )
        result = asyncio.run(gs.found_city(1310725))
        assert result == (
            "FOUNDED|24,20|city_id:262147\nNew city: details could not be read"
        )
