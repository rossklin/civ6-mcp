"""Map tacks — plan district placement with the Detailed Map Tacks mod.

A map tack is one of the game's map pins. The Detailed Map Tacks mod
(workshop id 2428969051) calculates, for every tack, the adjacency bonus it
would give and whether it could legally be placed, taking the player's other
tacks into account. These builders place and remove tacks for the seat's own
player and read the mod's results back. See docs/engine-and-project-notes.md
for the engine behavior they rely on.

All templates run in the InGame context.
"""

from __future__ import annotations

from civ_mcp.lua._helpers import SENTINEL, load_lua_template, lua_game_text, lua_quote


def _template(filename: str) -> str:
    """Load a map tack template with the shared helpers and sentinel filled in."""
    common = lua_game_text() + "\n" + load_lua_template("map_tack_common.lua")
    return (
        load_lua_template(filename)
        .replace("__LUA_MAP_TACK_COMMON__", common)
        .replace("__MCP_SENTINEL_TAG__", SENTINEL)
    )


def normalize_tack_type(tack_type: str) -> str:
    """Upper-case a tack type and drop an ``ICON_`` prefix if one was given."""
    name = tack_type.strip().upper()
    if name.startswith("ICON_"):
        name = name[len("ICON_") :]
    return name


def build_map_tacks_query(focus: tuple[int, int] | None = None) -> str:
    """List the seat's own tacks, one text line each.

    With ``focus`` only the tack on that tile and the tacks adjacent to it
    are listed (the ones a placement or removal there can have changed).
    """
    focus_lua = "nil" if focus is None else f"{{{int(focus[0])}, {int(focus[1])}}}"
    return _template("map_tacks.lua").replace("__MCP_TACK_FOCUS__", focus_lua)


def build_map_tack_create(x: int, y: int, tack_type: str) -> str:
    """Step 1 of placing a tack: validate and create the bare pin."""
    return (
        _template("map_tack_create.lua")
        .replace("__MCP_X__", str(int(x)))
        .replace("__MCP_Y__", str(int(y)))
        .replace("__MCP_TACK_TYPE__", lua_quote(normalize_tack_type(tack_type)))
    )


def build_map_tack_set(x: int, y: int, tack_type: str) -> str:
    """Step 2 of placing a tack: set its type and trigger the mod."""
    return (
        _template("map_tack_set.lua")
        .replace("__MCP_X__", str(int(x)))
        .replace("__MCP_Y__", str(int(y)))
        .replace("__MCP_TACK_TYPE__", lua_quote(normalize_tack_type(tack_type)))
    )


def build_map_tack_remove(x: int, y: int) -> str:
    """Remove the seat's tack on a tile."""
    return (
        _template("map_tack_remove.lua")
        .replace("__MCP_X__", str(int(x)))
        .replace("__MCP_Y__", str(int(y)))
    )
