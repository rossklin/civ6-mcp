"""Diary game id: a random id stored in the game, so it travels with saves.

See diary_key.lua (GameCore context) and civ_mcp/diary.py.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass

from civ_mcp.lua._helpers import SENTINEL, load_lua_template, lua_quote

_GAME_ID_RE = re.compile(r"^[0-9a-f]{32}$")


@dataclass(frozen=True)
class DiaryKey:
    game_id: str
    created: bool  # the id was stored in the game by this query
    turn: int  # the current game turn


def new_game_id() -> str:
    return uuid.uuid4().hex


def build_diary_key_query(new_id: str) -> str:
    """Read the game's diary id, storing ``new_id`` first if it has none."""
    return (
        load_lua_template("diary_key.lua")
        .replace("__MCP_NEW_GAME_ID__", lua_quote(new_id))
        .replace("__MCP_SENTINEL_TAG__", SENTINEL)
    )


def parse_diary_key(lines: list[str]) -> DiaryKey:
    """Parse the output of build_diary_key_query. Raises on an error."""
    for line in lines:
        if line.startswith("ERR:"):
            raise RuntimeError(f"diary key query failed: {line}")
        if line.startswith("DIARYKEY|"):
            parts = line.split("|")
            if len(parts) != 4:
                raise RuntimeError(f"diary key query: malformed line {line!r}")
            game_id = parts[1]
            # The id names a file, so only accept what this server writes.
            if not _GAME_ID_RE.match(game_id):
                raise RuntimeError(f"diary key query: unexpected game id {game_id!r}")
            return DiaryKey(game_id=game_id, created=parts[2] == "1", turn=int(parts[3]))
    raise RuntimeError(f"diary key query: no result in {lines!r}")
