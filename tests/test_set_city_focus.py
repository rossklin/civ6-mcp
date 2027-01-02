"""Tests for set_city_focus: what is checked before the script, and the script."""

import json

import pytest

from civ_mcp import lua as lq
from civ_mcp.commands import ParamError, bind_params
from civ_mcp.game_state import GameState
from civ_mcp.lua._helpers import lua_city_citizens
from test_commands import run


class TestBuilder:
    def test_request(self):
        lua = lq.build_city_focus(
            65536, {"YIELD_FOOD": "focused", "YIELD_GOLD": "ignored"}
        )
        assert (
            'local WANTED = {["YIELD_FOOD"] = "focused", ["YIELD_GOLD"] = "ignored"}'
            in lua
        )
        assert "mcpOwnCity(65536)" in lua

    def test_same_parameters_as_the_city_panel(self):
        """CityPanel.lua: flags 0 = favored, 1 = ignored, DATA0 = on or off."""
        lua = lq.build_city_focus(65536, {})
        assert "local WANTED = {}" in lua
        assert "local FAVORED, IGNORED = 0, 1" in lua
        assert "p[CityCommandTypes.PARAM_FLAGS] = list" in lua
        assert "p[CityCommandTypes.PARAM_DATA0] = on and 1 or 0" in lua

    def test_city_list_shares_the_city_reads(self):
        shared = lua_city_citizens()
        focus = lq.build_city_focus(65536, {})
        cities = lq.build_cities_query()
        assert shared in focus
        assert shared in cities
        for name in ("mcpCityYields", "mcpCityGrowth", "mcpWorkedTiles"):
            assert f"local function {name}(pCity)" in shared
            # Used by both, besides the definition
            assert focus.count(name) > 1
            assert cities.count(name) > 1
        assert "print(focusLine(c))" in cities
        assert "__LUA_" not in cities


class TestSetCityFocus:
    def test_names_and_states_ignore_case_and_prefix(self):
        _, conn = run("set_city_focus", (3, {"yield_gold": "Focused"}), ["ERR|X|x"])
        assert 'local WANTED = {["YIELD_GOLD"] = "focused"}' in conn.sent[0]

    def test_normal_yields_are_sent_so_that_a_misspelled_one_is_refused(self):
        _, conn = run("set_city_focus", (3, {"LUCK": "normal"}), ["ERR|X|x"])
        assert '["YIELD_LUCK"] = "normal"' in conn.sent[0]

    @pytest.mark.parametrize("state", ["favored", ""])
    def test_invalid_state_sends_nothing(self, state):
        result, conn = run("set_city_focus", (3, {"FOOD": state}))
        assert result.startswith("Error: INVALID_STATE|FOOD")
        assert conn.sent == []

    def test_yield_listed_twice_sends_nothing(self):
        result, conn = run(
            "set_city_focus", (3, {"FOOD": "focused", "YIELD_FOOD": "ignored"})
        )
        assert result.startswith("Error: DUPLICATE_YIELD|YIELD_FOOD")
        assert conn.sent == []

    def test_params_pass_the_command_validation(self):
        params = json.loads('{"city_id": 3, "yields": {"FOOD": "focused"}}')
        method = GameState.__new__(GameState).set_city_focus
        assert bind_params(method, params) == params
        for state in (None, 1, ["focused"]):
            with pytest.raises(ParamError, match="yields.FOOD must be a string"):
                bind_params(method, {"city_id": 3, "yields": {"FOOD": state}})
