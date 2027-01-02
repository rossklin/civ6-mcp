"""Great Works section, move_great_work and choose_artifact. What the engine
allows and does is only checkable live."""

from __future__ import annotations

import json
import logging

import pytest

from civ_mcp import lua as lq
from civ_mcp.commands import ParamError, bind_params
from helpers import make_game
from test_commands import Conn
from test_diplo_mailbox import _assert_lua_balanced

ART = "BUILDING_MUSEUM_ART"


def test_section_template_is_filled_and_balanced():
    lua = lq.build_great_works_query()
    assert "__MCP_" not in lua and "__LUA_" not in lua
    assert lua.rstrip().endswith('print("---END---")')
    _assert_lua_balanced(lua)


def test_move_sends_the_request_of_the_native_screen():
    lua = lq.build_move_great_work(12, 131073, ART, 2)
    assert "PlayerOperations.MOVE_GREAT_WORK, params)" in lua
    for param in (
        "PLAYER_ONE", "CITY_SRC", "CITY_DEST", "BUILDING_SRC", "BUILDING_DEST",
        "GREAT_WORK_INDEX", "SLOT",
    ):
        assert f"params[PlayerOperations.PARAM_{param}]" in lua


def test_building_type_is_quoted():
    lua = lq.build_move_great_work(1, 2, 'X" print("pwned") --', 0)
    assert 'print("pwned")' not in lua.lower()


def test_section_text_drops_and_logs_trace_lines(caplog):
    with caplog.at_level(logging.WARNING):
        text = lq.great_works_text(
            ["MCP_TRACE|great_works: slots failed", "0 great works in 1 slots."]
        )
    assert text == "0 great works in 1 slots."
    assert "slots failed" in caplog.text


def test_params_are_typed_for_the_executor():
    state = make_game(Conn())
    params = json.loads(
        '{"great_work_id": "12", "city_id": 1, "building_type": "BUILDING_PALACE", "slot": 0}'
    )
    assert bind_params(state.move_great_work, params)["great_work_id"] == 12
    with pytest.raises(ParamError, match="civ_player_id"):
        bind_params(state.choose_artifact, {"civ_player_id": "os_exit"})


def test_artifact_blocker_names_the_command():
    assert "choose_artifact" in lq.BLOCKING_TOOL_MAP["ENDTURN_BLOCKING_ARTIFACT"]
    assert (
        "choose_artifact" in lq.NOTIFICATION_TOOL_MAP["NOTIFICATION_CHOOSE_ARTIFACT_PLAYER"]
    )
