"""Wait until the InGame Lua context has caught up with the game.

Whose turn it is comes from GameCore, but most of the game state is read in
InGame, which learns of changes through the engine's event queue. Some popups
(a finished wonder, for example) hold that queue until they are closed, and
until then InGame answers with the state from before the turn started. See
"InGame is behind while a popup holds the event queue" in
docs/engine-and-project-notes.md.

:func:`settle_ui` closes the popups and compares a few values between the two
contexts until they agree. ``wait_for_turn`` runs it before it answers "Your
turn", and ``get_full_game_state`` before it reads.
"""

from __future__ import annotations

import asyncio
import logging

from civ_mcp import lua as lq
from civ_mcp.connection import GameConnection
from civ_mcp.game_lifecycle import dismiss_popup

log = logging.getLogger(__name__)

# How long to wait for the contexts to agree, and the pause between two
# comparisons. Module-level so tests can shorten them.
SETTLE_TIMEOUT_SECONDS = 5.0
SETTLE_POLL_SECONDS = 0.25


def snapshot_differences(core: dict[str, str], ui: dict[str, str]) -> list[str]:
    """One text per value that differs, or that only one context has."""
    return [
        f"{name}: {ui.get(name, 'missing')} in the interface, "
        f"{core.get(name, 'missing')} in the game"
        for name in sorted(core.keys() | ui.keys())
        if core.get(name) != ui.get(name)
    ]


async def settle_ui(conn: GameConnection, player_id: int) -> list[str]:
    """Close popups and wait until InGame agrees with GameCore.

    Returns what still differs when the time is up, and an empty list when
    the contexts agree. Never raises: a check that fails is logged and
    reported as no differences, so it cannot keep an agent from its turn.

    Does nothing when ``player_id`` is not on turn. Every round asks GameCore
    first, because an InGame query while other players move can stall them.
    """
    # The same lock as end_turn and the popup watcher, so that neither closes
    # popups or ends the turn in the middle of this.
    async with conn.end_turn_lock:
        try:
            return await _settle(conn, player_id)
        except Exception:
            log.warning("UI sync check for P%s failed", player_id, exc_info=True)
            return []


async def _settle(conn: GameConnection, player_id: int) -> list[str]:
    loop = asyncio.get_running_loop()
    start = loop.time()
    snapshot = lq.build_sync_snapshot(player_id)
    closed: list[str] = []
    while True:
        active, core = lq.parse_sync_snapshot(
            await conn.execute_read(snapshot, perspective=False)
        )
        if not active:
            log.info("UI sync: P%s is not on turn, nothing to wait for", player_id)
            return []
        popups = await dismiss_popup(conn)
        closed_now = popups.startswith("Dismissed")
        if closed_now:
            closed.append(popups)
        _, ui = lq.parse_sync_snapshot(
            await conn.execute_write(snapshot, perspective=False)
        )
        differences = snapshot_differences(core, ui)
        # A popup that was just closed may have held events that none of the
        # compared values show, and they arrive on later frames: look again.
        if not differences and not closed_now:
            if closed:
                log.info(
                    "UI sync for P%s took %.1f s: %s",
                    player_id,
                    loop.time() - start,
                    "; ".join(closed),
                )
            return []
        if loop.time() - start >= SETTLE_TIMEOUT_SECONDS:
            if differences:
                log.warning(
                    "UI sync: InGame is still behind for P%s after %.1f s "
                    "(popups: %s): %s",
                    player_id,
                    loop.time() - start,
                    "; ".join([*closed, popups]),
                    "; ".join(differences),
                )
            return differences
        await asyncio.sleep(SETTLE_POLL_SECONDS)


def stale_state_warning(differences: list[str]) -> str:
    """The note put on top of a game state read while InGame was behind."""
    shown = differences[:5]
    more = len(differences) - len(shown)
    text = "; ".join(shown) + (f"; and {more} more" if more else "")
    return (
        "=== WARNING: THIS STATE MAY BE OUT OF DATE ===\n"
        "The game's interface has not caught up with the game, so parts of the "
        f"state below may be from before your turn started ({text}). Call "
        "get_full_game_state once more. If the warning is still there, carry on "
        "and trust the results of your commands over this state."
    )
