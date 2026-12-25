"""Tests for set_city_focus: the request sent and the read-back."""

import asyncio
import json

import pytest

from civ_mcp import game_state
from civ_mcp import lua as lq
from civ_mcp.command_executor import _bind_to_signature, sanitize_params
from civ_mcp.game_state import GameState
from civ_mcp.lua._helpers import lua_city_citizens


class _StubConnection:
    def __init__(self, replies):
        self._replies = list(replies)
        self.writes = []

    async def execute_write(self, lua):
        self.writes.append(lua)
        return self._replies.pop(0)


def _set_focus(yields, replies):
    gs = GameState.__new__(GameState)
    gs.conn = _StubConnection(replies)
    return asyncio.run(gs.set_city_focus(65536, yields)), gs.conn


@pytest.fixture(autouse=True)
def _no_wait(monkeypatch):
    monkeypatch.setattr(game_state, "_FOCUS_READ_SECONDS", 0)


class TestBuilder:
    def test_request(self):
        lua = lq.build_city_yield_focus(
            65536, {"YIELD_FOOD": "focused", "YIELD_GOLD": "ignored"}
        )
        assert (
            'local WANTED = {["YIELD_FOOD"] = "focused", ["YIELD_GOLD"] = "ignored"}'
            in lua
        )
        assert "GetCity(Game.GetLocalPlayer(), 65536)" in lua
        assert "__" not in lua

    def test_clear_is_a_request(self):
        assert "local WANTED = {}" in lq.build_city_yield_focus(65536, {})

    def test_read_requests_nothing(self):
        assert "local WANTED = nil" in lq.build_city_yield_focus(65536)

    def test_same_parameters_as_the_city_panel(self):
        """CityPanel.lua: flags 0 = favored, 1 = ignored, DATA0 = on or off."""
        lua = lq.build_city_yield_focus(65536, {})
        assert "local FAVORED, IGNORED = 0, 1" in lua
        assert "p[CityCommandTypes.PARAM_FLAGS] = list" in lua
        assert "p[CityCommandTypes.PARAM_DATA0] = on and 1 or 0" in lua

    def test_city_list_shares_the_city_reads(self):
        shared = lua_city_citizens()
        focus = lq.build_city_yield_focus(65536)
        cities = lq.build_cities_query()
        assert shared in focus
        assert shared in cities
        for name in ("mcpCityFocus", "mcpCityYields", "mcpCityGrowth", "mcpWorkedTiles"):
            assert f"local function {name}(pCity)" in shared
            # Used by both, besides the definition
            assert focus.count(name) > 1
            assert cities.count(name) > 1
        assert "print(focusLine(c))" in cities
        assert "__LUA_" not in cities


class TestSetCityFocus:
    def test_several_yields_applied_after_a_few_reads(self):
        # The game lists the yields in its own order
        applied = ["FOCUS|YIELD_FOOD,YIELD_PRODUCTION|YIELD_GOLD"]
        result, conn = _set_focus(
            {"PRODUCTION": "focused", "FOOD": "focused", "GOLD": "ignored"},
            [["FOCUS||"], ["FOCUS|YIELD_FOOD|"], applied, applied],
        )
        assert result == "FOCUS_SET|PRODUCTION focused, FOOD focused, GOLD ignored"
        assert '["YIELD_GOLD"] = "ignored"' in conn.writes[0]
        assert all("local WANTED = nil" in lua for lua in conn.writes[1:])

    def test_names_and_states_ignore_case_and_prefix(self):
        result, _ = _set_focus(
            {"yield_gold": "Focused"},
            [["FOCUS||"], ["FOCUS|YIELD_GOLD|"], ["FOCUS|YIELD_GOLD|"]],
        )
        assert result == "FOCUS_SET|GOLD focused"

    def test_empty_clears(self):
        result, conn = _set_focus({}, [["FOCUS|YIELD_FOOD|"], ["FOCUS||"], ["FOCUS||"]])
        assert result == "FOCUS_SET|all yields normal"
        assert "local WANTED = {}" in conn.writes[0]

    def test_normal_is_the_same_as_left_out(self):
        result, _ = _set_focus({"FOOD": "normal"}, [["FOCUS||"]] * 3)
        assert result == "FOCUS_SET|all yields normal"

    def test_reports_yields_growth_and_tiles_once_they_settle(self):
        before = [
            "FOCUS||",
            "YIELDS|Food 20.0|Prod 20.8|Cul 11.9",
            "TXT|Growth: +6.0 food/t",
            "TXT|Tiles worked by citizens: 27,25",
        ]
        after = [
            "FOCUS|YIELD_GOLD|",
            "YIELDS|Food 16.0|Prod 9.1|Cul 11.9",
            "TXT|Growth: +2.0 food/t",
            "TXT|Tiles worked by citizens: 28,24",
        ]
        # The focus is there one read before the citizens have moved
        late = ["FOCUS|YIELD_GOLD|", *before[1:]]
        result, conn = _set_focus({"GOLD": "focused"}, [before, late, after, after])
        assert result.split("\n") == [
            "FOCUS_SET|GOLD focused",
            "Yields: Food 20.0 -> 16.0, Prod 20.8 -> 9.1, Cul 11.9",
            "Growth: +2.0 food/t",
            "Tiles worked by citizens: 28,24",
        ]
        assert len(conn.writes) == 4

    def test_city_that_keeps_changing_is_marked(self, caplog):
        reads = [["FOCUS|YIELD_GOLD|", f"YIELDS|Gold {i}.0"] for i in range(20)]
        result, _ = _set_focus({"GOLD": "focused"}, reads)
        assert result.startswith("FOCUS_SET|GOLD focused\nYields: Gold 0.0 -> ")
        assert result.split("\n")[-1].startswith("WARNING: the city was still changing")
        assert "still changing" in caplog.text

    def test_unreadable_city_is_still_a_set_focus(self, caplog):
        read = ["FOCUS|YIELD_GOLD|", "TXT|WARNING: could not be read: boom"]
        result, _ = _set_focus({"GOLD": "focused"}, [["FOCUS||"], read, read])
        assert result == (
            "FOCUS_SET|GOLD focused\nWARNING: could not be read: boom"
        )
        assert "boom" in caplog.text

    def test_another_yield_still_focused_is_not_applied(self):
        result, _ = _set_focus(
            {"FOOD": "focused"}, [["FOCUS|YIELD_FOOD,YIELD_GOLD|"]] * 20
        )
        assert result.startswith("Error: FOCUS_NOT_APPLIED|requested FOOD focused")

    def test_no_reply_is_not_a_cleared_focus(self):
        result, _ = _set_focus({}, [[]] * 20)
        assert result.startswith("Error: FOCUS_NOT_APPLIED|")

    def test_unknown_yield_is_returned_without_a_read(self):
        result, conn = _set_focus(
            {"LUCK": "focused"}, [["ERR:YIELD_NOT_FOUND|YIELD_LUCK"]]
        )
        assert result == "Error: YIELD_NOT_FOUND|YIELD_LUCK"
        assert len(conn.writes) == 1

    @pytest.mark.parametrize("state", ["favored", "", None, 1, ["focused"]])
    def test_invalid_state_sends_nothing(self, state):
        result, conn = _set_focus({"FOOD": state}, [])
        assert result.startswith("Error: INVALID_STATE|FOOD")
        assert conn.writes == []

    def test_yield_listed_twice_sends_nothing(self):
        result, conn = _set_focus({"FOOD": "focused", "YIELD_FOOD": "ignored"}, [])
        assert result.startswith("Error: DUPLICATE_YIELD|YIELD_FOOD")
        assert conn.writes == []

    def test_params_pass_the_command_validation(self):
        params = json.loads('{"city_id": 3, "yields": {"FOOD": "focused"}}')
        gs = GameState.__new__(GameState)
        clean = sanitize_params("set_city_focus", params)
        assert _bind_to_signature(gs.set_city_focus, clean) == params
