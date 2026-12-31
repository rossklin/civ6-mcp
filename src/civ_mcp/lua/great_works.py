"""Great works domain — Lua builders. All templates run InGame."""

from __future__ import annotations

from civ_mcp.lua._helpers import (
    SENTINEL,
    drop_trace_lines,
    load_lua_template,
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
    """Request a move, or a swap when the slot is taken. The effect is
    confirmed with :func:`build_great_work_move_status` on a later round-trip."""
    return (
        _template("move_great_work.lua")
        .replace("__MCP_WORK_ID__", str(int(great_work_id)))
        .replace("__MCP_CITY_ID__", str(int(city_id)))
        .replace("__MCP_SLOT__", str(int(slot)))
        .replace("__MCP_BUILDING__", lua_quote(building_type))
    )


def build_great_work_move_status(
    source: tuple[int, str, int], destination: tuple[int, str, int]
) -> str:
    """Read the two slots of a move, each given as (city id, building type,
    slot), and the theming of their buildings."""
    places = ", ".join(
        f"{{city = {int(city)}, building = {lua_quote(building)}, slot = {int(slot)}}}"
        for city, building, slot in (source, destination)
    )
    return _template("great_work_move_status.lua").replace(
        "__MCP_PLACES__", "{" + places + "}"
    )


def build_choose_artifact(civ_player_id: int) -> str:
    """Request the choice for a finished dig. The effect is confirmed with
    :func:`build_artifact_status` on a later round-trip."""
    return _template("choose_artifact.lua").replace(
        "__MCP_CIV_PLAYER_ID__", str(int(civ_player_id))
    )


def build_artifact_status() -> str:
    """The dig that waits for its choice, if any, and the artifacts we hold."""
    return _template("artifact_status.lua")
