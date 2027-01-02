"""Wait until the InGame Lua context has caught up with the game.

Whose turn it is comes from GameCore, but most of the game state is read in
InGame, which learns of changes through the engine's event queue. Some popups
(a finished wonder, for example) hold that queue until they are closed, and
until then InGame answers with the state from before the turn started. See
"InGame is behind while a popup holds the event queue" in
docs/engine-and-project-notes.md.

:func:`settle_ui` closes the popups and waits for the echo of a marker, which
comes through that queue behind every earlier change (command_runner.py).
``wait_for_turn`` runs it before it answers "Your turn", and
``get_full_game_state`` before it reads.
"""

from __future__ import annotations

import asyncio
import logging

from civ_mcp import lua as lq
from civ_mcp.command_runner import await_echo
from civ_mcp.connection import GameConnection
from civ_mcp.game_lifecycle import dismiss_popup

log = logging.getLogger(__name__)

# How long to wait for the echo. Module-level so tests can shorten it.
SETTLE_TIMEOUT_SECONDS = 5.0


def snapshot_differences(core: dict[str, str], ui: dict[str, str]) -> list[str]:
    """One text per value that differs, or that only one context has."""
    return [
        f"{name}: {ui.get(name, 'missing')} in the interface, "
        f"{core.get(name, 'missing')} in the game"
        for name in sorted(core.keys() | ui.keys())
        if core.get(name) != ui.get(name)
    ]


async def settle_ui(conn: GameConnection, player_id: int) -> bool:
    """Close popups and wait until InGame has caught up with GameCore.

    Returns whether InGame is up to date, as far as is known: False when the
    time is up, and when the check itself failed. Never raises, so it cannot
    keep an agent from its turn; the reason is logged.

    Does nothing when ``player_id`` is not on turn: an InGame query while
    other players move can stall them.
    """
    # The same lock as end_turn and the popup watcher, so that neither closes
    # popups or ends the turn in the middle of this.
    async with conn.end_turn_lock:
        try:
            return await _settle(conn, player_id)
        except Exception:
            log.warning("UI sync check for P%s failed", player_id, exc_info=True)
            return False


async def _settle(conn: GameConnection, player_id: int) -> bool:
    start = asyncio.get_running_loop().time()
    snapshot = lq.build_sync_snapshot(player_id)
    active, _ = lq.parse_sync_snapshot(
        await conn.execute_read(snapshot, perspective=False)
    )
    if not active:
        log.info("UI sync: P%s is not on turn, nothing to wait for", player_id)
        return True
    popups = await dismiss_popup(conn)
    problem = await await_echo(conn, SETTLE_TIMEOUT_SECONDS)
    elapsed = asyncio.get_running_loop().time() - start
    if problem:
        log.warning(
            "UI sync: InGame may be behind for P%s after %.1f s: %s (popups: %s)",
            player_id, elapsed, problem, popups,
        )
        return False
    log.info("UI sync for P%s took %.1f s (popups: %s)", player_id, elapsed, popups)
    await _check_echo(conn, player_id, snapshot)
    return True


async def _check_echo(conn: GameConnection, player_id: int, snapshot: str) -> None:
    """Log what still differs between the contexts once the echo is there.

    Temporary: the echo has not been tried at the start of a turn, where
    GameCore may still be changing things after it has reached the marker.
    If a few turn starts, one with a wonder popup among them, log nothing
    here, delete this together with snapshot_differences, sync_snapshot.py and
    sync_snapshot.lua (and take "is the seat on turn" from
    handoff.get_ownership).
    """
    try:
        _, core = lq.parse_sync_snapshot(
            await conn.execute_read(snapshot, perspective=False)
        )
        _, ui = lq.parse_sync_snapshot(
            await conn.execute_write(snapshot, perspective=False)
        )
    except Exception:
        log.warning("UI sync: comparing the contexts failed", exc_info=True)
        return
    differences = snapshot_differences(core, ui)
    if differences:
        log.warning(
            "UI sync: the echo arrived for P%s, but the contexts differ: %s",
            player_id, "; ".join(differences),
        )
    else:
        log.info("UI sync: the contexts agree for P%s", player_id)


STALE_STATE_WARNING = (
    "=== WARNING: THIS STATE MAY BE OUT OF DATE ===\n"
    "The game's interface may not have caught up with the game, so parts of the "
    "state below may be from before your turn started or from before your last "
    "command. Call get_full_game_state once more. If the warning is still there, "
    "carry on and trust the results of your commands over this state."
)
