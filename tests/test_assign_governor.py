"""assign_governor: own cities, city-states and foreign capitals. What the
engine allows and does is only checkable live."""

from __future__ import annotations

import asyncio
import json

import pytest

from civ_mcp import game_state
from civ_mcp.command_executor import ParamError, _bind_to_signature
from civ_mcp.lua.governance import (
    build_assign_governor,
    build_governor_assignment_status,
    build_governors_query,
)
from test_diplo_mailbox import _assert_lua_balanced

AMANI = "GOVERNOR_THE_AMBASSADOR"
IBRAHIM = "GOVERNOR_IBRAHIM"


class _Conn:
    """Answers execute_write from a queue; an exception in it is raised."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls: list[str] = []

    async def execute_write(self, lua, *args, **kwargs):
        self.calls.append(lua)
        reply = self.replies.pop(0) if self.replies else []
        if isinstance(reply, Exception):
            raise reply
        return reply


@pytest.fixture
def assign(monkeypatch):
    async def _no_sleep(_seconds):
        return None

    monkeypatch.setattr(asyncio, "sleep", _no_sleep)

    def run(conn, *args, **kwargs):
        return asyncio.run(game_state.GameState(conn).assign_governor(*args, **kwargs))

    return run


@pytest.mark.parametrize("kind", ["OWN_CITY", "CITY_STATE", "MAJOR_CIV"])
def test_templates_are_filled_and_balanced(kind):
    for lua in (
        build_assign_governor(AMANI, kind, 5),
        build_governor_assignment_status(AMANI, 5, 65536),
        build_governors_query(True),
    ):
        assert "__MCP_" not in lua and "__LUA_" not in lua
        assert lua.rstrip().endswith('print("---END---")')
        _assert_lua_balanced(lua)


def test_unknown_target_kind_is_refused():
    with pytest.raises(ValueError):
        build_assign_governor(AMANI, "MOON", 5)


def test_request_names_the_owner_of_the_city():
    lua = build_assign_governor(AMANI, "CITY_STATE", 5)
    assert "params[PlayerOperations.PARAM_PLAYER_ONE] = city:GetOwner()" in lua


@pytest.mark.parametrize(
    ("params", "kind", "target_id"),
    [
        ({"city_id": 65536}, "OWN_CITY", 65536),
        ({"city_state_player_id": 5}, "CITY_STATE", 5),
        # Player 0 is a real target, not "no target".
        ({"other_player_id": 0}, "MAJOR_CIV", 0),
    ],
)
def test_each_param_selects_its_target(assign, params, kind, target_id):
    conn = _Conn(["ERR:NOT_MET|x"])
    assert assign(conn, IBRAHIM, **params) == "Error: NOT_MET|x"
    assert conn.calls == [build_assign_governor(IBRAHIM, kind, target_id)]


@pytest.mark.parametrize("params", [{}, {"city_id": 1, "city_state_player_id": 5}])
def test_exactly_one_target_is_needed(assign, params):
    conn = _Conn()
    assert assign(conn, AMANI, **params).startswith("Error: BAD_TARGET|")
    assert conn.calls == []


def test_assignment_is_confirmed_on_a_later_read(assign):
    conn = _Conn(
        ["OK:ASSIGN_REQUESTED|5|65536|Amani|Cardiff (city-state)|"],
        ["GOV_ELSEWHERE|no city"],
        RuntimeError("tuner hiccup"),
        ["GOV_THERE|5"],
    )
    result = assign(conn, AMANI, city_state_player_id=5)
    assert result == "ASSIGNED|Amani to Cardiff (city-state), 5 turn(s) to establish."
    assert conn.calls[-1] == build_governor_assignment_status(AMANI, 5, 65536)


def test_replaced_governor_is_named(assign):
    conn = _Conn(["OK:ASSIGN_REQUESTED|1|65536|Victor|Coba|Pingala"], ["GOV_THERE|3"])
    result = assign(conn, "GOVERNOR_THE_DEFENDER", 65536)
    assert "Pingala was governor there and has been replaced." in result


def test_assignment_that_never_lands_is_an_error(assign, caplog):
    conn = _Conn(
        ["OK:ASSIGN_REQUESTED|0|65536|Ibrahim|Moscow (capital of Russia)|"],
        *[["GOV_ELSEWHERE|Istanbul"]] * 8,
    )
    result = assign(conn, IBRAHIM, other_player_id=0)
    assert result.startswith("Error: ASSIGN_UNCONFIRMED|")
    assert "still shows the governor in Istanbul" in result
    assert "not confirmed" in caplog.text


def test_params_are_typed_for_the_executor():
    method = game_state.GameState(_Conn()).assign_governor
    params = json.loads('{"governor_type": "GOVERNOR_IBRAHIM", "other_player_id": "1"}')
    assert _bind_to_signature(method, params)["other_player_id"] == 1
    with pytest.raises(ParamError):
        _bind_to_signature(method, {"city_state_player_id": "os_exit"})
