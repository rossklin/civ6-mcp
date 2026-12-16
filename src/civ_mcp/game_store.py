"""Game store: data the server keeps per game, filed by turn.

One JSON file per game in ~/.civ6-mcp/, named ``game_{game_id}.json``. The
game id is a random id the server stores in the game itself with
``Game:SetProperty`` (see lua/game_key.py), so it travels with the save
files. Each part of the data is filed under the turn it belongs to::

    {"turns": {"41": {"diaries": {"maya": {...}, "cree": {...}},
                      "messages": [{...}, ...]}}}

Filing everything by turn keeps one rule for a reloaded game: what is filed
under a turn the loaded game has not reached yet, or under the loaded turn
itself, belongs to the abandoned game and is dropped (``drop_turns_from``).
At server start what is filed after the current game turn is dropped
(``drop_turns_after``), which covers a save loaded while the server was not
running. Both are done in server._attach_game_store only; code that reads or
writes the store does not prune.

How each part is read is up to that part: see diary.py and
message_mailbox.py.
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger(__name__)

STORE_DIR = Path.home() / ".civ6-mcp"


def store_path(game_id: str) -> Path:
    """The store file of one game."""
    return STORE_DIR / f"game_{game_id}.json"


@dataclass
class GameStore:
    """The data of one game: turn -> {part name: part data}."""

    turns: dict[int, dict] = field(default_factory=dict)

    def turn(self, turn: int) -> dict:
        """The data filed under ``turn``, created empty if there is none."""
        return self.turns.setdefault(turn, {})

    def sorted_turns(self) -> list[int]:
        return sorted(self.turns)

    def drop_after(self, turn: int) -> list[int]:
        """Remove the turns after ``turn``. Returns the turns removed."""
        dropped = sorted(t for t in self.turns if t > turn)
        for t in dropped:
            del self.turns[t]
        return dropped

    def drop_from(self, turn: int) -> list[int]:
        """Remove ``turn`` and the turns after it. Returns the turns removed."""
        return self.drop_after(turn - 1)


def load_store(path: Path) -> GameStore:
    """Read a store file.

    A missing file is an empty store. A file that cannot be read raises,
    so a write never replaces a store it could not read.
    """
    if not path.exists():
        return GameStore()
    data = json.loads(path.read_text(encoding="utf-8"))
    turns: dict[int, dict] = {}
    for key, turn_data in data.get("turns", {}).items():
        try:
            turn = int(key)
        except ValueError:
            log.warning("Game store %s: skipping bad turn key %r", path, key)
            continue
        if not isinstance(turn_data, dict):
            log.warning("Game store %s: skipping turn %s, not an object", path, key)
            continue
        turns[turn] = turn_data
    return GameStore(turns=turns)


def save_store(path: Path, store: GameStore) -> None:
    """Replace the store file atomically. Empty turns are not written."""
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {
        "turns": {
            str(t): store.turns[t] for t in store.sorted_turns() if store.turns[t]
        }
    }
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def drop_turns_from(path: Path, turn: int) -> list[int]:
    """Drop ``turn`` and later turns from the store file (a save of ``turn``
    was loaded). Returns the turns dropped; the file is only rewritten when
    there were any."""
    return drop_turns_after(path, turn - 1)


def drop_turns_after(path: Path, turn: int) -> list[int]:
    """Drop the turns after ``turn`` from the store file. Returns the turns
    dropped; the file is only rewritten when there were any."""
    store = load_store(path)
    dropped = store.drop_after(turn)
    if dropped:
        save_store(path, store)
    return dropped
