"""assign_governor: own cities, city-states and foreign capitals. What the
engine allows and does is only checkable live."""

from __future__ import annotations

import json

import pytest

from civ_mcp.commands import ParamError, bind_params
from civ_mcp.lua.command_sync import build_command_start
from civ_mcp.lua.governance import build_assign_governor, build_governors_query
from helpers import make_game
from test_commands import Conn, run
from test_diplo_mailbox import _assert_lua_balanced

AMANI = "GOVERNOR_THE_AMBASSADOR"
IBRAHIM = "GOVERNOR_IBRAHIM"


@pytest.mark.parametrize("kind", ["OWN_CITY", "CITY_STATE", "MAJOR_CIV"])
def test_templates_are_filled_and_balanced(kind):
    for lua in (build_assign_governor(AMANI, kind, 5), build_governors_query(True)):
        assert "__MCP_" not in lua and "__LUA_" not in lua
        _assert_lua_balanced(lua)


def test_unknown_target_kind_is_refused():
    with pytest.raises(ValueError):
        build_assign_governor(AMANI, "MOON", 5)


def test_request_names_the_owner_of_the_city():
    lua = build_assign_governor(AMANI, "CITY_STATE", 5)
    assert "params[PlayerOperations.PARAM_PLAYER_ONE] = city:GetOwner()" in lua


@pytest.mark.parametrize(
    ("args", "kind", "target_id"),
    [
        ((65536,), "OWN_CITY", 65536),
        ((None, 5), "CITY_STATE", 5),
        # Player 0 is a real target, not "no target".
        ((None, None, 0), "MAJOR_CIV", 0),
    ],
)
def test_each_param_selects_its_target(args, kind, target_id):
    result, conn = run("assign_governor", (IBRAHIM, *args), ["ERR|NOT_MET|x"])
    assert result == "Error: NOT_MET|x"
    assert conn.sent == [
        build_command_start(build_assign_governor(IBRAHIM, kind, target_id))
    ]


@pytest.mark.parametrize("args", [(), (1, 5)])
def test_exactly_one_target_is_needed(args):
    result, conn = run("assign_governor", (AMANI, *args))
    assert result.startswith("Error: BAD_TARGET|")
    assert conn.sent == []


def test_params_are_typed_for_the_executor():
    method = make_game(Conn()).assign_governor
    params = json.loads('{"governor_type": "GOVERNOR_IBRAHIM", "other_player_id": "1"}')
    assert bind_params(method, params)["other_player_id"] == 1
    with pytest.raises(ParamError, match="city_state_player_id"):
        bind_params(method, {"city_state_player_id": "os_exit"})
