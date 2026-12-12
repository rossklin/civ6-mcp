"""What a command batch changed in the world: tiles revealed, foreign units
that came into view, civilizations and city-states met, units of ours that
appeared or are gone.

The game keeps a baseline of the seat's visibility and unit ids
(``lua/world_watch.lua``) and diffs against it on every read, so the report
does not depend on which command caused the change: a move that reveals
tiles, an envoy that makes us Suzerain, a tribal village that grants a unit,
a purchase, a levy, a lost fight. ``command_executor`` reads it before and
after each batch. The baseline lasts for the turn, so a change that lands
after a batch has returned is reported by the next one.

Reading it is never allowed to fail a command: every failure is logged.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from civ_mcp import lua as lq
from civ_mcp.narrate import city_state_lines, narrate_units

log = logging.getLogger(__name__)

# The unit details come from InGame, which can learn of a new unit a moment
# after GameCore: attempts, and the wait between them. Module-level so tests
# can zero the wait.
_DETAIL_ATTEMPTS = 2
_DETAIL_RETRY_SECONDS = 0.25


async def collect_world_changes(gs: Any) -> list[str] | None:
    """Text lines for what changed since this seat's previous read.

    Empty when nothing changed or when there was no baseline yet (the first
    read of a turn only records one). None when the watch could not be read,
    so a caller that reads repeatedly can stop asking.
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
    text += format_lost_units(changes.lost_units)
    return text.strip("\n").split("\n") if text else []


async def _describe_visibility(gs: Any, changes: lq.WorldChanges) -> str:
    """Revealed tiles and foreign units in view, as map-dump lines."""
    new_tiles, unit_tiles = changes.new_tiles, changes.unit_tiles
    if not new_tiles and not unit_tiles:
        return ""
    described: dict[tuple[int, int], str] = {}
    try:
        desc_lines = await gs.conn.execute_write(
            lq.build_describe_tiles_query(new_tiles + unit_tiles)
        )
        described = lq.parse_described_tiles(desc_lines)
    except Exception:
        log.warning("World watch: describing tiles failed", exc_info=True)
    # The diff runs in GameCore, which has no IsUnitVisible, so it also
    # reports tiles whose only foreign unit is one we cannot see (stealth).
    # The describing query does filter those; drop a tile it shows no
    # foreign unit on.
    unit_tiles = [
        xy for xy in unit_tiles if xy not in described or "**[" in described[xy]
    ]
    spatial = getattr(gs, "spatial", None)
    if new_tiles and spatial is not None:
        try:
            await spatial.record_discovery(
                "execute_commands", None, set(new_tiles), 0
            )
        except Exception:
            log.warning("World watch: recording the discovery failed", exc_info=True)
    return format_visibility(new_tiles, unit_tiles, described)


def format_visibility(
    new_tiles: list[tuple[int, int]],
    unit_tiles: list[tuple[int, int]],
    described: dict[tuple[int, int], str],
) -> str:
    """Text for what came into view.

    *new_tiles* were revealed for the first time; *unit_tiles* were already
    explored but just came into view with a foreign unit on them.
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

    return block(f"Revealed {len(new_tiles)} new tile(s):", new_tiles) + block(
        "Foreign units now in view:", unit_tiles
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


def format_lost_units(lost: dict[int, tuple[str, int, int]]) -> str:
    """Units of ours that left the map: killed, captured, disbanded or used
    up (a Settler founding a city, a Builder's last charge). The position is
    the last one the baseline recorded, not necessarily where it ended.
    """
    if not lost:
        return ""
    lines = ["Units no longer on the map:"]
    for uid, (utype, x, y) in sorted(lost.items()):
        lines.append(f"  {utype} [id:{uid}] (last recorded at ({x},{y}))")
    return "\n" + "\n".join(lines)
