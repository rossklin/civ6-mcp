"""Victory domain — Lua builders."""

from __future__ import annotations

from civ_mcp.lua._helpers import (
    _LUA_MAX_RELIGIONS,
    SENTINEL,
    drop_trace_lines,
    load_lua_template,
    lua_production_check,
)


def build_victory_progress_query() -> str:
    """Victory progress of every major civ as ready-to-show text (InGame).

    The template (victory_progress.lua) prints the Victory Progress section
    of get_full_game_state directly, with the numbers of the game's World
    Rankings screen. Its ``MCP_TRACE|`` lines are removed by
    :func:`victory_progress_text`.
    """
    return (
        load_lua_template("victory_progress.lua")
        .replace("__LUA_PRODUCTION_CHECK__", lua_production_check())
        .replace("__LUA_MAX_RELIGIONS__", _LUA_MAX_RELIGIONS)
        .replace("__MCP_SENTINEL_TAG__", SENTINEL)
    )


def victory_progress_text(lines: list[str]) -> str:
    """Log the query's ``MCP_TRACE|`` lines and return the rest as text."""
    return "\n".join(drop_trace_lines(lines, "victory progress query")).rstrip()
