"""Great People domain — Lua builders."""

from __future__ import annotations

from civ_mcp.lua._helpers import (
    SENTINEL,
    drop_trace_lines,
    load_lua_template,
    lua_command_common,
    lua_game_text,
)


def build_great_people_query() -> str:
    """Great People timeline as ready-to-show text (InGame context).

    The template (great_people.lua) prints the final text directly: every
    person in the timeline with claimant, our points, the ability texts of
    the game's Great People screen (active effect, where it can be used,
    passive effect, earn conditions), patronize costs and individual_id.
    That is the Great People section of get_full_game_state. Its
    ``MCP_TRACE|`` lines are removed by :func:`great_people_text`.
    """
    return (
        load_lua_template("great_people.lua")
        .replace("__LUA_GAME_TEXT__", lua_game_text())
        .replace("__MCP_SENTINEL_TAG__", SENTINEL)
    )


def great_people_text(lines: list[str]) -> str:
    """Log the query's ``MCP_TRACE|`` lines and return the rest as text."""
    return "\n".join(drop_trace_lines(lines, "great people query"))


def _build_great_person(op: str, individual_id: int, yield_type: str) -> str:
    """One of the Great Person commands, for
    :func:`civ_mcp.command_runner.run_command` (``great_person.lua``)."""
    paid_with = yield_type.upper().removeprefix("YIELD_")
    if paid_with not in ("GOLD", "FAITH"):
        raise ValueError(f"yield_type must be YIELD_GOLD or YIELD_FAITH, got {yield_type!r}")
    return (
        load_lua_template("great_person.lua")
        .replace("__LUA_COMMAND_COMMON__", lua_command_common())
        .replace("__MCP_OP__", op)
        .replace("__MCP_INDIVIDUAL_ID__", str(int(individual_id)))
        .replace("__MCP_YIELD__", paid_with)
    )


def build_recruit_great_person(individual_id: int) -> str:
    """Recruit a Great Person with accumulated points."""
    return _build_great_person("RECRUIT", individual_id, "YIELD_GOLD")


def build_patronize_great_person(
    individual_id: int, yield_type: str = "YIELD_GOLD"
) -> str:
    """Buy a Great Person with gold or faith."""
    return _build_great_person("PATRONIZE", individual_id, yield_type)


def build_reject_great_person(individual_id: int) -> str:
    """Pass on a Great Person, which costs faith."""
    return _build_great_person("REJECT", individual_id, "YIELD_FAITH")
