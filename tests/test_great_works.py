"""Great Works section, move_great_work and choose_artifact. What the engine
allows and does is only checkable live."""

from __future__ import annotations

import asyncio
import json
import logging

import pytest

from civ_mcp import game_state
from civ_mcp import lua as lq
from civ_mcp.command_executor import ParamError, _bind_to_signature
from test_assign_governor import _Conn
from test_diplo_mailbox import _assert_lua_balanced

ART = "BUILDING_MUSEUM_ART"
MOVE_STATUS = lq.build_great_work_move_status(
    (65536, "BUILDING_PALACE", 0), (131073, ART, 2)
)


@pytest.fixture
def run(monkeypatch):
    async def _no_sleep(_seconds):
        return None

    monkeypatch.setattr(asyncio, "sleep", _no_sleep)

    def call(conn, method, *args):
        return asyncio.run(getattr(game_state.GameState(conn), method)(*args))

    return call


@pytest.mark.parametrize(
    "lua",
    [
        lq.build_great_works_query(),
        lq.build_move_great_work(12, 131073, ART, 2),
        MOVE_STATUS,
        lq.build_choose_artifact(1),
        lq.build_artifact_status(),
    ],
)
def test_templates_are_filled_and_balanced(lua):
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
    assert 'print("pwned")' not in lua


def test_section_text_drops_and_logs_trace_lines(caplog):
    with caplog.at_level(logging.WARNING):
        text = lq.great_works_text(
            ["MCP_TRACE|great_works: slots failed", "0 great works in 1 slots."]
        )
    assert text == "0 great works in 1 slots."
    assert "slots failed" in caplog.text


def _move_reply(swapped_id="-1", swapped=""):
    return [
        "OK:MOVE_REQUESTED|Water Lilies|65536|BUILDING_PALACE|0|Rome BUILDING_PALACE slot 0"
        f"|Ostia {ART} slot 2|{swapped_id}|{swapped}"
    ]


def test_move_is_confirmed_on_a_later_read(run):
    conn = _Conn(
        _move_reply(),
        ["SLOTS|12|-1"],
        RuntimeError("tuner hiccup"),
        ["SLOTS|-1|12", f"THEME|Ostia {ART}: THEMED"],
    )
    result = run(conn, "move_great_work", 12, 131073, ART, 2)
    assert result == (
        f"MOVED|Water Lilies is now in Ostia {ART} slot 2.\nOstia {ART}: THEMED"
    )
    assert conn.calls[-1] == MOVE_STATUS


def test_swap_needs_both_works_in_place_and_names_the_other(run):
    conn = _Conn(_move_reply("7", "Haystacks"), ["SLOTS|-1|12"], ["SLOTS|7|12"])
    result = run(conn, "move_great_work", 12, 131073, ART, 2)
    assert "and Haystacks is in Rome BUILDING_PALACE slot 0." in result
    assert len(conn.calls) == 3


def test_refused_move_is_not_polled(run):
    conn = _Conn(["ERR:LOCKED|x"])
    assert run(conn, "move_great_work", 12, 1, ART, 0) == "Error: LOCKED|x"
    assert len(conn.calls) == 1


def test_move_that_never_lands_is_an_error(run, caplog):
    conn = _Conn(_move_reply(), *[["SLOTS|12|-1"]] * 8)
    result = run(conn, "move_great_work", 12, 131073, ART, 2)
    assert result.startswith("Error: MOVE_UNCONFIRMED|")
    assert "not confirmed" in caplog.text


CHOICE = ["OK:ARTIFACT_REQUESTED|99|4|Rome|5,6"]


def test_chosen_artifact_is_reported_with_its_slot(run):
    conn = _Conn(
        CHOICE,
        ["PENDING|99|4|0 (Rome), 3 (Brazil)", "ARTIFACT|5|old"],
        ["NONE", "ARTIFACT|5|old"],
        ["NONE", "ARTIFACT|5|old", "ARTIFACT|8|Coin [id:8] is in Ostia slot 1"],
    )
    result = run(conn, "choose_artifact", 0)
    assert result == "ARTIFACT_CHOSEN|Coin [id:8] is in Ostia slot 1."


def test_another_waiting_dig_is_named(run):
    conn = _Conn(CHOICE, ["PENDING|100|7|2 (Cree)", "ARTIFACT|8|Coin"])
    assert "civ_player_id one of: 2 (Cree)" in run(conn, "choose_artifact", 0)


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        ("PENDING|99|4|0 (Rome)", "Error: CHOICE_UNCONFIRMED|"),
        ("NONE", "ARTIFACT_CHOSEN|The game took the choice of Rome, but shows no new"),
        ("ERR:ARTIFACT_STATUS_FAILED|x", "Error: CHOICE_UNCONFIRMED|"),
    ],
)
def test_choice_without_a_new_artifact(run, status, expected):
    conn = _Conn(CHOICE, *[[status]] * 8)
    assert run(conn, "choose_artifact", 0).startswith(expected)


def test_params_are_typed_for_the_executor():
    state = game_state.GameState(_Conn())
    params = json.loads(
        '{"great_work_id": "12", "city_id": 1, "building_type": "BUILDING_PALACE", "slot": 0}'
    )
    assert _bind_to_signature(state.move_great_work, params)["great_work_id"] == 12
    with pytest.raises(ParamError):
        _bind_to_signature(state.choose_artifact, {"civ_player_id": "os_exit"})


def test_artifact_blocker_names_the_command():
    assert "choose_artifact" in lq.BLOCKING_TOOL_MAP["ENDTURN_BLOCKING_ARTIFACT"]
    assert (
        "choose_artifact" in lq.NOTIFICATION_TOOL_MAP["NOTIFICATION_CHOOSE_ARTIFACT_PLAYER"]
    )
