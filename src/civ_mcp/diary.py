"""Diary: the agent's plans and notes, kept in the game store by turn.

Each civ's entry for a turn is filed in the game store (game_store.py) under
``turns[turn]["diaries"][civ]``::

    {"next_turn_plan": "...", "long_term_plans": "...", "notes": "...",
     "timestamp": "..."}

An entry is filed under the turn the agent played when it wrote it. Reading
at game turn T only uses entries from before T. Entries from a game that was
reloaded to an earlier save are dropped by the game store.

- ``next_turn_plan``: the plan for the turn after the entry's turn.
- ``long_term_plans``: the full current version; an empty write keeps the
  previous one.
- ``notes``: only what was added in that turn. Reading joins the notes of
  all earlier turns.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from civ_mcp.game_store import GameStore

log = logging.getLogger(__name__)

PART = "diaries"


def get_entry(store: GameStore, civ: str, turn: int) -> dict:
    """The civ's entry for ``turn``, or an empty dict."""
    entry = store.turns.get(turn, {}).get(PART, {}).get(civ, {})
    if not isinstance(entry, dict):
        log.warning("Diary of %s: entry for turn %s is not an object", civ, turn)
        return {}
    return entry


def record_entry(
    store: GameStore,
    civ: str,
    turn: int,
    next_turn_plan: str,
    long_term_plans: str,
    notes: str,
) -> None:
    """File a diary update for ``civ`` under ``turn``.

    A second update in the same turn replaces the next-turn plan, replaces
    the long-term plans when given, and appends to that turn's notes.
    """
    entry = dict(get_entry(store, civ, turn))
    entry["next_turn_plan"] = next_turn_plan
    if long_term_plans:
        entry["long_term_plans"] = long_term_plans
    if notes:
        prev = entry.get("notes", "")
        entry["notes"] = f"{prev}\n{notes}" if prev else notes
    entry["timestamp"] = datetime.now(timezone.utc).isoformat()
    store.turn(turn).setdefault(PART, {})[civ] = entry


def plans_for_turn(store: GameStore, civ: str, turn: int) -> dict[str, str]:
    """What the agent of ``civ`` sees at game turn ``turn``, from entries
    before it.

    - ``next_turn_plan``: the plan written in the previous turn, if any.
    - ``long_term_plans``: the newest non-empty version.
    - ``notes``: every earlier turn's notes, oldest first, each marked
      with its turn.
    """
    ltp = ""
    note_lines: list[str] = []
    for t in store.sorted_turns():
        if t >= turn:
            break
        e = get_entry(store, civ, t)
        if e.get("long_term_plans", "").strip():
            ltp = e["long_term_plans"].strip()
        n = e.get("notes", "").strip()
        if n:
            note_lines.append(f"[T{t}] {n}")
    prev = get_entry(store, civ, turn - 1)
    return {
        "next_turn_plan": prev.get("next_turn_plan", "").strip(),
        "long_term_plans": ltp,
        "notes": "\n".join(note_lines),
    }
