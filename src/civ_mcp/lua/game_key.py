"""What locates a seat's entries in the game store (civ_mcp/game_store.py).

- The game id: a random id stored in the game, so it travels with saves. It
  names the game's store file. See game_key.lua.
- The seat's civ: the key of its diary in that file. See civ_name.lua.

Both are read in the GameCore context.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass

from civ_mcp.lua._helpers import SENTINEL, load_lua_template, lua_quote

_GAME_ID_RE = re.compile(r"^[0-9a-f]{32}$")


@dataclass(frozen=True)
class GameKey:
    game_id: str
    created: bool  # the id was stored in the game by this query
    turn: int  # the current game turn


def new_game_id() -> str:
    return uuid.uuid4().hex


def build_game_key_query(new_id: str) -> str:
    """Read the game's id, storing ``new_id`` first if it has none."""
    return (
        load_lua_template("game_key.lua")
        .replace("__MCP_NEW_GAME_ID__", lua_quote(new_id))
        .replace("__MCP_SENTINEL_TAG__", SENTINEL)
    )


def parse_game_key(lines: list[str]) -> GameKey:
    """Parse the output of build_game_key_query. Raises on an error."""
    for line in lines:
        if line.startswith("ERR:"):
            raise RuntimeError(f"game key query failed: {line}")
        if line.startswith("GAMEKEY|"):
            parts = line.split("|")
            if len(parts) != 4:
                raise RuntimeError(f"game key query: malformed line {line!r}")
            game_id = parts[1]
            # The id names a file, so only accept what this server writes.
            if not _GAME_ID_RE.match(game_id):
                raise RuntimeError(f"game key query: unexpected game id {game_id!r}")
            return GameKey(game_id=game_id, created=parts[2] == "1", turn=int(parts[3]))
    raise RuntimeError(f"game key query: no result in {lines!r}")


def build_civ_name_query() -> str:
    """Read the seat's civilization type."""
    return load_lua_template("civ_name.lua").replace("__MCP_SENTINEL_TAG__", SENTINEL)


def parse_civ_name(lines: list[str]) -> str:
    """The civ as the store's key, e.g. ``maya``. Raises if there is none."""
    for line in lines:
        if line.startswith("CIVTYPE|"):
            return line.split("|", 1)[1].strip().replace("CIVILIZATION_", "").lower()
    raise RuntimeError(f"civ name query: no result in {lines!r}")
