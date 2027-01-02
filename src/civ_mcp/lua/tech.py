"""Tech domain — Lua builders."""

from __future__ import annotations

from civ_mcp.lua._helpers import SENTINEL, load_lua_template, lua_game_text, lua_quote


def build_tech_civics_query(locked_only: bool) -> str:
    """Techs and civics as ready-to-show text (InGame context).

    locked_only=False gives the current research and civic with the
    completed and available techs and civics: the Research & Civics section
    of get_full_game_state. locked_only=True gives only the locked ones
    (prerequisites missing), for get_locked_techs_civics.
    """
    return (
        load_lua_template("tech_civics.lua")
        .replace("__LUA_GAME_TEXT__", lua_game_text())
        .replace("__MCP_LOCKED_ONLY__", "true" if locked_only else "false")
        .replace("__MCP_SENTINEL_TAG__", SENTINEL)
    )


def _build_choose(kind: str, type_name: str) -> str:
    return (
        load_lua_template("set_research.lua")
        .replace("__MCP_KIND__", kind)
        .replace("__MCP_TYPE_NAME__", lua_quote(type_name.upper()))
    )


def build_set_research(tech_name: str) -> str:
    """The set_research command, for :func:`civ_mcp.command_runner.run_command`
    (``set_research.lua``)."""
    return _build_choose("TECH", tech_name)


def build_set_civic(civic_name: str) -> str:
    """The set_civic command, for :func:`civ_mcp.command_runner.run_command`
    (``set_research.lua``)."""
    return _build_choose("CIVIC", civic_name)
