"""Execute a batch of game commands, one after the other.

A command is ``{"action": ..., "params": {...}}``: the name of a ``GameState``
method marked with ``@command`` and its arguments. commands.py says how the
params are checked. The whole batch is checked before anything runs, and one
bad command refuses all of it, so that a plan never runs half-way because of a
typo.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from civ_mcp.change_tracker import (
    cap_text,
    collect_changes,
    collect_feedback,
    collect_world_changes,
    feedback_lines,
)
from civ_mcp.command_runner import CommandSyncError, sync
from civ_mcp.commands import ParamError, bind_params
from civ_mcp.end_turn import clear_diplomacy

if TYPE_CHECKING:
    from civ_mcp.game_state import GameState

log = logging.getLogger(__name__)

# Longest result a single command may contribute to the batch output. Sized
# for legitimate multi-line results (a city's production list, a district
# placement error with its valid tiles) while still bounding a runaway one.
# What a command changed in the world, like revealed tiles, is reported
# separately and does not count.
_MAX_RESULT_CHARS = 12000

# How long to wait after the last command before the final read of the game
# feedback log. Module-level so tests can zero it.
_FEEDBACK_SETTLE_SECONDS = 0.3


@dataclass
class _Call:
    """A checked command."""

    action: str
    method: Callable[..., Awaitable[str]]
    args: dict[str, Any]


def _parse_batch(gs: GameState, commands_json: str) -> list[_Call]:
    """The commands of a batch; :class:`ParamError` with every problem found."""
    try:
        commands = json.loads(commands_json)
    except json.JSONDecodeError as e:
        raise ParamError(f"commands_json is not valid JSON: {e}") from None
    if not isinstance(commands, list):
        raise ParamError("commands_json must be a JSON array of command objects")
    calls: list[_Call] = []
    problems: list[str] = []
    for number, cmd in enumerate(commands, 1):
        try:
            calls.append(_parse_command(gs, cmd))
        except ParamError as e:
            problems.append(f"\n- command {number}: {e}")
    if problems:
        raise ParamError("".join(problems))
    return calls


def _parse_command(gs: GameState, cmd: Any) -> _Call:
    if not isinstance(cmd, dict):
        raise ParamError('must be an object like {"action": ..., "params": {...}}')
    action = cmd.get("action")
    method = getattr(gs, action, None) if isinstance(action, str) else None
    if not getattr(method, "is_command", False):
        raise ParamError(f"unknown action {action!r}")
    try:
        return _Call(action, method, bind_params(method, cmd.get("params", {})))
    except ParamError as e:
        raise ParamError(f"{action}: {e}") from None


async def execute_commands(gs: GameState, commands_json: str) -> list[str]:
    """Run a batch, given as a JSON array of commands, in order.

    Returns the lines of the report: each command's result, and what changed
    in the game.
    """
    try:
        calls = _parse_batch(gs, commands_json)
    except ParamError as e:
        log.warning("Command batch refused: %s", e)
        return [f"Error: nothing was executed, the batch is not valid: {e}"]
    if not calls:
        return ["No commands to execute."]

    results: list[str] = []

    # What changed since this seat's last read (change_tracker.py): the
    # game feedback (notifications, popups, floating text) and the world
    # watch (tiles, foreign units, our units, cities, techs). Both renew
    # their baseline on every read, so the read after the batch reports what
    # the batch changed, whichever command caused it. Some of it lands after
    # the batch that caused it has returned (a war declaration's
    # notification, a ranged attack's popup); this read lists that first. A
    # source that cannot be read is not asked again for this batch.
    earlier = await collect_changes(gs)
    feedback_on, world_on = earlier.feedback_ok, earlier.world_ok
    if earlier.lines:
        results.append("Since your last command:")
        results.extend(earlier.lines)

    for i, call in enumerate(calls):
        try:
            results.append(f"{call.action}: {await _run(call)}")
            if call.method.sync_after:
                await sync(gs)
        except CommandSyncError as e:
            # The interface may still show the state from before this command,
            # and the next one would act on it.
            log.warning("%s: %s; stopping the batch", call.action, e)
            results.append(
                f"{call.action}: Error: {e} Call get_full_game_state before you "
                "give more orders."
            )
            if skipped := [c.action for c in calls[i + 1 :]]:
                results.append(
                    "NOT RUN because of that error, send them again if you still"
                    f" want them: {', '.join(skipped)}"
                )
            break
        if feedback_on:
            results.extend(feedback_lines(await collect_feedback(gs) or []))

    # Feedback lands on later frames than the command that caused it, so
    # look once more after a short wait. What turns up then cannot be tied
    # to one command; floating text carries its tile.
    # The world changes are read after the same wait, for the same reason.
    if feedback_on or world_on:
        await asyncio.sleep(_FEEDBACK_SETTLE_SECONDS)
        if feedback_on:
            late = feedback_lines(await collect_feedback(gs) or [])
            if late:
                results.append("After the batch:")
                results.extend(late)
        # A command can leave a diplomacy session open (meeting a civ opens
        # one) that would swallow the next diplomatic action, so close what
        # is open, as end_turn does. Before the world read, so that what
        # closing a session reveals can still land in this batch's report.
        await clear_diplomacy(gs)
        if world_on:
            results.extend(await collect_world_changes(gs) or [])

    return results


async def _run(call: _Call) -> str:
    """The command's result text. Only a lost sync gets out as an exception."""
    try:
        return cap_text(await call.method(**call.args), _MAX_RESULT_CHARS)
    except CommandSyncError:
        raise
    except Exception as e:
        log.warning("%s failed", call.action, exc_info=True)
        return f"ERROR — {e}"
