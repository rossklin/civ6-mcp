"""Run one game command: send the order, wait for its effect, report it.

A command is a piece of Lua with a ``start()`` and a ``report(before)``
function (see ``lua/command_start.lua``). Everything around them is the same
for every command and lives here:

1. Run ``start()``. It checks the command and sends the order, or refuses it.
2. Wait until the order is done in GameCore and InGame shows the result. A
   marker sent after the order tells when (``lua/command_marker.lua``).
3. Run ``report()``, which describes what happened.

So the next command of a batch never sees the state from before this one.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from civ_mcp.end_turn import clear_diplomacy
from civ_mcp.game_lifecycle import dismiss_popup
from civ_mcp.lua.command_sync import build_command_report, build_command_start

if TYPE_CHECKING:
    from civ_mcp.game_state import GameState

log = logging.getLogger(__name__)

# The pause between two looks for the echo. Module-level, like the timeouts,
# so tests can shorten them.
POLL_SECONDS = 0.05
# How long InGame may take to catch up. A melee attack, whose animation it
# waits for, took 1.3 s. After this, popups and diplomacy sessions are closed
# once: a popup holds InGame's event queue.
SYNC_TIMEOUT_SECONDS = 4.0
# How long to wait after that. clear_diplomacy closes the leader screen about
# 2 s after its session.
CLEARED_TIMEOUT_SECONDS = 6.0


class CommandSyncError(Exception):
    """The effect of an order could not be confirmed in time.

    InGame may still show the state from before the order, so a batch must not
    go on after this. The message is worded for the agent.
    """


async def run_command(gs: GameState, command_lua: str) -> str:
    """Run a command and return its result text (``Error: ...`` if it failed).

    Raises :class:`CommandSyncError` when the order was sent but the game did
    not catch up, also after closing popups once.
    """
    loop = asyncio.get_running_loop()
    status, text = _reply(await gs.conn.execute_write(build_command_start(command_lua)))
    if status in ("ERR", "FAIL"):
        return _failure(status, text)
    if status != "SENT":
        raise CommandSyncError(
            "NO_REPLY|The game did not answer, so it is not known whether the "
            "order was sent."
        )
    seq, sent_at = int(text), loop.time()

    status, text = await _await_report(gs, seq, SYNC_TIMEOUT_SECONDS)
    if status == "WAIT":
        log.info(
            "Command %d: no echo after %.1f s (done in GameCore: %s), closing popups",
            seq, loop.time() - sent_at, text,
        )
        await _clear_screens(gs)
        status, text = await _await_report(gs, seq, CLEARED_TIMEOUT_SECONDS)
    if status == "WAIT":
        done = (
            "The game has carried the order out, but its interface"
            if text == "true"
            else "The order was sent, but the game"
        )
        raise CommandSyncError(
            f"SYNC_TIMEOUT|{done} did not catch up within "
            f"{loop.time() - sent_at:.0f} seconds, also after closing popups."
        )
    if status == "LOST":
        raise CommandSyncError(
            "COMMAND_LOST|The order was sent, but the game no longer knows it "
            "(a save may have been loaded)."
        )
    log.info("Command %d reported after %.2f s", seq, loop.time() - sent_at)
    return text if status == "OK" else _failure(status, text)


async def _await_report(gs: GameState, seq: int, timeout: float) -> tuple[str, str]:
    """Poll for the report of command *seq*; the last ``WAIT`` on timeout."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    lua = build_command_report(seq)
    while True:
        status, text = _reply(await gs.conn.execute_write(lua))
        if status == "":
            # A report runs once, so its lost reply cannot be asked for again:
            # the next poll then answers LOST.
            log.warning("Command %d: no usable reply to the report query", seq)
            status, text = "WAIT", "false"
        if status != "WAIT" or loop.time() >= deadline:
            return status, text
        await asyncio.sleep(POLL_SECONDS)


async def _clear_screens(gs: GameState) -> None:
    """Close what can hold InGame's event queue.

    That is popups. The leader screen asks for the same hold in its code, but
    an open one did not delay the echo when tried; it is closed in case
    another kind of session does.
    """
    # The same lock as settle_ui, end_turn and the popup watcher.
    async with gs.conn.end_turn_lock:
        try:
            log.info("Popups: %s", await dismiss_popup(gs.conn))
        except Exception:
            log.warning("Closing popups failed", exc_info=True)
        await clear_diplomacy(gs)


def _reply(lines: list[str]) -> tuple[str, str]:
    """The status and text of a reply, ``("", "")`` when it has none."""
    for line in lines:
        status, _, text = line.partition("|")
        if status in ("SENT", "WAIT", "OK", "ERR", "FAIL", "LOST"):
            return status, text
        log.warning("Command reply: ignoring unexpected line %r", line)
    return "", ""


def _failure(status: str, text: str) -> str:
    if status == "FAIL":
        log.warning("Command script failed: %s", text)
        return (
            "Error: SCRIPT_FAILED|The command's script failed, so its result is "
            f"not known. Check the game state. ({text})"
        )
    return f"Error: {text}"
