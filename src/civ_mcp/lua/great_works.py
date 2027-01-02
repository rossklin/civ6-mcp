"""Great works domain — Lua builders. All templates run InGame."""

from __future__ import annotations

from civ_mcp.lua._helpers import (
    SENTINEL,
    drop_trace_lines,
    load_lua_template,
    lua_command_common,
    lua_game_text,
    lua_quote,
)


def _template(filename: str) -> str:
    """A template with the text helpers, the shared great work rules
    (``great_works_common.lua``) and the sentinel filled in."""
    return (
        load_lua_template(filename)
        .replace("__LUA_GAME_TEXT__", lua_game_text())
        .replace("__LUA_GREAT_WORKS__", load_lua_template("great_works_common.lua"))
        .replace("__MCP_SENTINEL_TAG__", SENTINEL)
    )


def build_great_works_query() -> str:
    """The Great Works section of get_full_game_state as finished text.

    Its ``MCP_TRACE|`` lines are removed by :func:`great_works_text`.
    """
    return _template("great_works.lua")


def great_works_text(lines: list[str]) -> str:
    """Log the query's ``MCP_TRACE|`` lines and return the rest as text."""
    return "\n".join(drop_trace_lines(lines, "great works query"))


def build_move_great_work(
    great_work_id: int, city_id: int, building_type: str, slot: int
) -> str:
    """The move_great_work command, for
    :func:`civ_mcp.command_runner.run_command`: a move, or a swap when the
    slot is taken."""
    return (
        _template("move_great_work.lua")
        .replace("__LUA_COMMAND_COMMON__", lua_command_common())
        .replace("__MCP_WORK_ID__", str(int(great_work_id)))
        .replace("__MCP_CITY_ID__", str(int(city_id)))
        .replace("__MCP_SLOT__", str(int(slot)))
        .replace("__MCP_BUILDING__", lua_quote(building_type.upper()))
    )


def build_choose_artifact(civ_player_id: int) -> str:
    """The choose_artifact command, for
    :func:`civ_mcp.command_runner.run_command`: the choice for a finished dig."""
    return _template("choose_artifact.lua").replace(
        "__MCP_CIV_PLAYER_ID__", str(int(civ_player_id))
    )
