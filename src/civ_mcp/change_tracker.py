"""What changed in the game since this seat last looked.

One tracker reports changes the same way wherever it is read: before and
after a command batch (``command_executor``) and at the top of the full game
state (``server.get_full_game_state``). The first read of a turn therefore
reports what happened since the seat's last read on its previous turn: the
other players' turns and the turn rollover. There is no separate turn
report.

It has three sources:

- **The world watch** (``lua/world_watch.lua``): a baseline of the seat's
  view of the world kept inside the game, per player, across turns. Each
  read reports the differences and renews it: tiles revealed, hostile units
  that came into or went out of view, neutral units that came into view,
  civilizations and city-states met, our units gained, lost, damaged or
  healed, our cities founded, lost, grown or shrunk, techs and civics
  completed. Neutral units are only reported against a baseline from the
  same turn: across the rollover there are too many of them on the move. A
  save load wipes the baseline, so the first read after one only records a
  new one.
- **The game feedback log** (``lua/effect_log.lua``): the notifications,
  popups and floating text the game showed. ``GameState._effect_seq`` is the
  last entry reported to this seat, so a line is shown once.
- **Notes** that only server code can produce, kept on
  ``GameState._change_notes`` until the next read: the default World
  Congress votes cast for the seat, and the outcome of a session held after
  the seat ended its turn (``end_turn.congress_outcome_notes``).

Reading is never allowed to fail a command or the game state: every failure
is logged.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from typing import Any

from civ_mcp import lua as lq
from civ_mcp.narrate import city_state_lines, narrate_units

log = logging.getLogger(__name__)

# The unit details come from InGame, which can learn of a new unit a moment
# after GameCore: attempts, and the wait between them. Module-level so tests
# can zero the wait.
_DETAIL_ATTEMPTS = 2
_DETAIL_RETRY_SECONDS = 0.25

# Longest world-change report one read may carry. A batch of several scout
# moves can reveal fifty tiles at about 200 characters each, and the first
# read of a turn covers a whole round. Module-level so tests can lower it.
MAX_WORLD_CHARS = 12000


def cap_text(text: str, limit: int) -> str:
    """Bound a text, cutting at a line break and saying so.

    A cut never lands mid-line, and the note tells the agent how many lines
    are missing so a shortened list is not mistaken for a complete one.
    """
    if len(text) <= limit:
        return text
    kept = text[:limit]
    cut = kept.rfind("\n")
    if cut > 0:
        kept = kept[:cut]
    dropped = text[len(kept) :].count("\n")
    return f"{kept}\n... ({dropped} more line(s) not shown)"


@dataclass
class Changes:
    """The result of :func:`collect_changes`.

    ``lines`` is the report, empty when nothing changed. ``feedback_ok`` and
    ``world_ok`` are False when that source could not be read, so a caller
    that reads repeatedly can stop asking.
    """

    lines: list[str] = field(default_factory=list)
    feedback_ok: bool = True
    world_ok: bool = True


async def collect_changes(gs: Any, with_state: bool = False) -> Changes:
    """Everything that changed since this seat's previous read.

    ``with_state`` is for a report shown with the full game state, which
    lists the open notifications itself: they are left out here.
    """
    from civ_mcp.end_turn import congress_outcome_notes

    gs._change_notes.extend(await congress_outcome_notes(gs))
    notes, gs._change_notes = gs._change_notes, []
    feedback = await collect_feedback(gs, with_state=with_state)
    world = await collect_world_changes(gs)
    return Changes(
        lines=notes + feedback_lines(feedback or []) + (world or []),
        feedback_ok=feedback is not None,
        world_ok=world is not None,
    )


def feedback_lines(lines: list[str]) -> list[str]:
    """Indented report lines for game feedback."""
    return [f"    game: {line}" for line in lines]


# --- game feedback log ------------------------------------------------------


async def mark_effects(gs: Any) -> bool:
    """Install the listeners and skip everything logged so far.

    Returns False when the log cannot be reached.
    """
    try:
        lines = await gs.conn.execute_write(
            lq.build_effect_log_query(lq.EFFECT_MARK_ONLY)
        )
        seq, _ = lq.parse_effect_log(lines)
    except Exception:
        log.warning("Could not mark the game feedback log", exc_info=True)
        return False
    if seq is None:
        log.warning("Game feedback log returned no sequence: %r", lines)
        return False
    gs._effect_seq = seq
    return True


async def collect_feedback(gs: Any, with_state: bool = False) -> list[str] | None:
    """Text lines for what the feedback log holds since this seat last asked.

    A seat that has never asked only marks its place: what is in the log
    from before it started watching is not its news. See
    ``effects.format_effects`` for ``with_state``.

    Returns None when the log cannot be reached.
    """
    since = gs._effect_seq
    if since is None:
        return [] if await mark_effects(gs) else None
    try:
        lines = await gs.conn.execute_write(lq.build_effect_log_query(since))
        seq, effects = lq.parse_effect_log(lines)
    except Exception:
        log.warning("Could not read the game feedback log", exc_info=True)
        return None
    if seq is None:
        log.warning("Game feedback log returned no sequence: %r", lines)
        return None
    gs._effect_seq = seq
    return lq.format_effects(effects, with_state=with_state)


# --- world watch ------------------------------------------------------------


async def collect_world_changes(gs: Any) -> list[str] | None:
    """Text lines for what the world watch found changed since its last read.

    Empty when nothing changed or when there was no baseline yet. None when
    the watch could not be read. Bounded by :data:`MAX_WORLD_CHARS`.
    """
    try:
        changes = lq.parse_world_watch(
            await gs.conn.execute_read(lq.build_world_watch_query())
        )
    except Exception:
        log.warning("Could not read the world watch", exc_info=True)
        return None
    if not changes.has_baseline:
        return []

    text = await _describe_visibility(gs, changes)
    text += await _describe_met_civs(gs, changes.met_civs)
    text += await _describe_met_city_states(gs, changes.met_city_states)
    text += await _describe_new_units(gs, changes.new_units)
    lines = (text.strip("\n").split("\n") if text else []) + changes.text
    if not lines:
        return []
    return cap_text("\n".join(lines), MAX_WORLD_CHARS).split("\n")


async def _describe_visibility(gs: Any, changes: lq.WorldChanges) -> str:
    """Revealed tiles and foreign units that came into view, as map-dump lines."""
    new_tiles = changes.new_tiles
    tiles = new_tiles + changes.hostile_tiles + changes.neutral_tiles
    if not tiles:
        return ""
    described: dict[tuple[int, int], str] = {}
    try:
        desc_lines = await gs.conn.execute_write(lq.build_describe_tiles_query(tiles))
        described = lq.parse_described_tiles(desc_lines)
    except Exception:
        log.warning("World watch: describing tiles failed", exc_info=True)
    # The diff runs in GameCore, which has no IsUnitVisible, so it also
    # reports tiles whose only foreign unit is one we cannot see (stealth).
    # The describing query does filter those; drop a tile it shows no
    # foreign unit on.
    hostile_tiles, neutral_tiles = (
        [xy for xy in unit_tiles if xy not in described or "**[" in described[xy]]
        for unit_tiles in (changes.hostile_tiles, changes.neutral_tiles)
    )
    spatial = getattr(gs, "spatial", None)
    if new_tiles and spatial is not None:
        try:
            await spatial.record_discovery(
                "change_tracker", None, set(new_tiles), 0
            )
        except Exception:
            log.warning("World watch: recording the discovery failed", exc_info=True)
    return format_visibility(new_tiles, hostile_tiles, neutral_tiles, described)


def format_visibility(
    new_tiles: list[tuple[int, int]],
    hostile_tiles: list[tuple[int, int]],
    neutral_tiles: list[tuple[int, int]],
    described: dict[tuple[int, int], str],
) -> str:
    """Text for what came into view.

    *new_tiles* were revealed for the first time; *hostile_tiles* and
    *neutral_tiles* hold a foreign unit that just came into view.
    *described* maps a tile to its map-dump line (already indented). A tile
    with no description (the describing query ran a frame early, or failed)
    is still listed by coordinate so the count stays truthful.
    """

    def block(header: str, tiles: list[tuple[int, int]]) -> str:
        if not tiles:
            return ""
        lines = [header]
        for xy in tiles:
            lines.append(described.get(xy, f"  ({xy[0]},{xy[1]}): (no detail)"))
        return "\n" + "\n".join(lines)

    return (
        block(f"Revealed {len(new_tiles)} new tile(s):", new_tiles)
        + block("Hostile units now in view:", hostile_tiles)
        + block("Neutral units now in view (not at war with you):", neutral_tiles)
    )


async def _describe_met_civs(gs: Any, met: list[int]) -> str:
    """The civilizations just met, each with the block the Known
    Civilizations section of the full game state has for it, so the agent
    has the player id and the possible diplomatic actions at once.
    """
    if not met:
        return ""
    lines: list[str] = []
    missing = list(met)
    for attempt in range(_DETAIL_ATTEMPTS):
        if attempt:
            await asyncio.sleep(_DETAIL_RETRY_SECONDS)
        try:
            lines = await gs.conn.execute_write(
                lq.build_diplomacy_overview_query(
                    getattr(gs, "managed_ids", ()), only_player_ids=met
                )
            )
        except Exception:
            log.warning("World watch: met civ details query failed", exc_info=True)
            continue
        body = "\n".join(lines)
        # InGame can learn of the meeting a moment after GameCore; a civ it
        # does not know as met yet has no block.
        missing = [pid for pid in met if f"[player {pid}]" not in body]
        if not missing:
            break

    text = ""
    if len(missing) < len(met):
        heading = (
            "New civilization met:" if len(met) == 1 else "New civilizations met:"
        )
        text += "\n" + heading + "\n" + "\n".join(lines)
    for pid in missing:
        log.warning("World watch: no details for newly met civ, player %s", pid)
        text += (
            f"\nNew civilization met: [player {pid}] (details could not be read)"
        )
    return text


async def _describe_met_city_states(gs: Any, met: list[int]) -> str:
    """The city-states just met, as the City-States section lists them."""
    if not met:
        return ""
    status = None
    found: dict[int, lq.CityStateInfo] = {}
    for attempt in range(_DETAIL_ATTEMPTS):
        if attempt:
            await asyncio.sleep(_DETAIL_RETRY_SECONDS)
        try:
            status = lq.parse_city_states_response(
                await gs.conn.execute_write(
                    lq.build_city_states_query(only_player_ids=met)
                )
            )
        except Exception:
            log.warning(
                "World watch: met city-state details query failed", exc_info=True
            )
            continue
        found = {cs.player_id: cs for cs in status.city_states}
        if all(pid in found for pid in met):
            break

    lines: list[str] = []
    if found and status is not None:
        lines.append(
            "New city-state met:" if len(met) == 1 else "New city-states met:"
        )
        for pid in met:
            if pid in found:
                lines.extend(city_state_lines(found[pid], status.tokens_available))
        lines.append(
            f"  Envoy tokens available: {status.tokens_available}"
            " (send_envoy sends one)"
        )
    for pid in met:
        if pid not in found:
            log.warning(
                "World watch: no details for newly met city-state, player %s", pid
            )
            lines.append(
                f"New city-state met: [player {pid}] (details could not be read)"
            )
    return "\n" + "\n".join(lines)


async def _describe_new_units(gs: Any, new: dict[int, tuple[str, int, int]]) -> str:
    """The new units with the same detail as the Units section of the full
    game state, so the agent does not have to fetch the state to use them.
    """
    if not new:
        return ""
    units: list[lq.UnitInfo] = []
    for attempt in range(_DETAIL_ATTEMPTS):
        if attempt:
            await asyncio.sleep(_DETAIL_RETRY_SECONDS)
        try:
            unit_lines = await gs.conn.execute_write(
                lq.build_units_query(only_unit_ids=sorted(new))
            )
            units = [u for u in lq.parse_units_response(unit_lines) if u.unit_id in new]
        except Exception:
            log.warning("World watch: new unit details query failed", exc_info=True)
            continue
        if len(units) == len(new):
            break

    text = ""
    if units:
        heading = "New unit:" if len(new) == 1 else "New units:"
        text += "\n" + narrate_units(units, heading=heading)
    described = {u.unit_id for u in units}
    for uid, (utype, x, y) in sorted(new.items()):
        if uid not in described:
            log.warning("World watch: no details for new unit %s (%s)", uid, utype)
            text += (
                f"\nNew unit: {utype} [id:{uid}] at ({x},{y})"
                " (details could not be read)"
            )
    return text
