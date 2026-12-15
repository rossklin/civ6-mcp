"""Diary: the agent's plans and notes, kept per game and filed by turn.

One JSON file per game and civ in ~/.civ6-mcp/, named
``diary_{civ}_{seed}_{game_id}.json``. The game id is a random id the server
stores in the game itself with ``Game:SetProperty`` (see lua/diary.py), so it
travels with the save files. The file holds one entry per turn::

    {"entries": {"41": {"next_turn_plan": "...", "long_term_plans": "...",
                        "notes": "...", "timestamp": "..."}}}

An entry is filed under the turn the agent played when it wrote it. Reading
at game turn T only uses entries from before T, so loading an earlier save
hides what was written later, and the next write drops those later entries.

- ``next_turn_plan``: the plan for the turn after the entry's turn.
- ``long_term_plans``: the full current version; an empty write keeps the
  previous one.
- ``notes``: only what was added in that turn. Reading joins the notes of
  all earlier turns.
"""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path

log = logging.getLogger(__name__)

DIARY_DIR = Path.home() / ".civ6-mcp"


def diary_path(civ: str, seed: int, game_id: str) -> Path:
    """The diary file of one civ in one game."""
    return DIARY_DIR / f"diary_{civ}_{seed}_{game_id}.json"


def load_entries(path: Path) -> dict[int, dict]:
    """Read the entries of a diary file, keyed by turn.

    A missing file is an empty diary. A file that cannot be read raises,
    so a write never replaces a diary it could not read.
    """
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    entries: dict[int, dict] = {}
    for key, entry in data.get("entries", {}).items():
        try:
            turn = int(key)
        except ValueError:
            log.warning("Diary %s: skipping entry with bad turn key %r", path, key)
            continue
        if not isinstance(entry, dict):
            log.warning("Diary %s: skipping entry for turn %s, not an object", path, key)
            continue
        entries[turn] = entry
    return entries


def _write_entries(path: Path, entries: dict[int, dict]) -> None:
    """Replace the diary file atomically."""
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {"entries": {str(t): entries[t] for t in sorted(entries)}}
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def record_entry(
    path: Path,
    turn: int,
    next_turn_plan: str,
    long_term_plans: str,
    notes: str,
    replace: bool = False,
) -> list[int]:
    """File a diary update under ``turn``. Returns the later turns dropped.

    A second update in the same turn replaces the next-turn plan, replaces
    the long-term plans when given, and appends to that turn's notes.
    With ``replace`` the existing entry for ``turn`` is discarded first: it
    was written in a game that was since reloaded to this turn.
    Entries after ``turn`` belong to a game that was reloaded from an
    earlier save, so they are removed.
    """
    entries = load_entries(path)
    dropped = sorted(t for t in entries if t > turn)
    for t in dropped:
        del entries[t]

    entry = {} if replace else dict(entries.get(turn, {}))
    entry["next_turn_plan"] = next_turn_plan
    if long_term_plans:
        entry["long_term_plans"] = long_term_plans
    if notes:
        prev = entry.get("notes", "")
        entry["notes"] = f"{prev}\n{notes}" if prev else notes
    entry["timestamp"] = datetime.now(timezone.utc).isoformat()
    entries[turn] = entry

    _write_entries(path, entries)
    return dropped


def plans_for_turn(entries: dict[int, dict], turn: int) -> dict[str, str]:
    """What the agent sees at game turn ``turn``, from entries before it.

    - ``next_turn_plan``: the plan written in the previous turn, if any.
    - ``long_term_plans``: the newest non-empty version.
    - ``notes``: every earlier turn's notes, oldest first, each marked
      with its turn.
    """
    earlier = sorted(t for t in entries if t < turn)
    prev = entries.get(turn - 1, {})
    ltp = ""
    note_lines: list[str] = []
    for t in earlier:
        e = entries[t]
        if e.get("long_term_plans", "").strip():
            ltp = e["long_term_plans"].strip()
        n = e.get("notes", "").strip()
        if n:
            note_lines.append(f"[T{t}] {n}")
    return {
        "next_turn_plan": prev.get("next_turn_plan", "").strip(),
        "long_term_plans": ltp,
        "notes": "\n".join(note_lines),
    }
