"""Execute a batch of game commands sequentially.

Each command is a dict with ``action`` (matching a ``GameState`` method name)
and ``params`` (keyword arguments for that method).

Every unit-taking command uses ``unit_id``: the engine's per-player unit ID
(``u:GetID()``), the same value shown as ``[id:N]`` in the Units section of
get_full_game_state. There is no separate index format.


Security: command params come from the agent as untyped JSON, and most Lua
builders interpolate them straight into Lua source. Everything therefore
passes two checks before it reaches a builder:

1. :func:`sanitize_params` — every value must be a number, a boolean, null,
   or a string made only of ``[A-Za-z0-9_]`` (enough for every game
   identifier, and unable to break out of a Lua string or expression).
2. :func:`_bind_to_signature` — only parameters the target ``GameState``
   method declares are accepted, each with the declared type.

A new command that needs free text must be listed in ``FREE_TEXT_PARAMS``.
Its value is then handed on as a :class:`~civ_mcp.lua._helpers.FreeText`
rather than a ``str``: that class refuses to be interpolated into a string,
so a Lua builder has to call ``.quoted()`` to embed it.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import math
import re
from typing import TYPE_CHECKING, Any

from civ_mcp.effect_feed import collect_effects
from civ_mcp.end_turn import clear_diplomacy_after_batch
from civ_mcp.lua._helpers import FreeText
from civ_mcp.world_watch import collect_world_changes

if TYPE_CHECKING:
    from civ_mcp.game_state import GameState

log = logging.getLogger(__name__)

# Legacy param names from before the unit_id/unit_index unification, still
# accepted so diary plans written against older instructions execute. The
# values were always the same number — only the name changed.
_PARAM_ALIASES: dict[str, str] = {
    "unit_index": "unit_id",
    "target_unit_index": "target_unit_id",
}


# Longest result a single command may contribute to the batch output. Sized
# for legitimate multi-line results (a scout move listing a dozen revealed
# tiles, a city's production list, a district placement error with its valid
# tiles) while still bounding a runaway one.
_MAX_RESULT_CHARS = 4000

# How long to wait after the last command before the final read of the game
# feedback log. Module-level so tests can zero it.
_FEEDBACK_SETTLE_SECONDS = 0.3


# Longest world-change report (revealed tiles, new and lost units) a batch
# may carry. It covers the whole batch, so it is larger than one command's
# share: several scout moves can reveal fifty tiles at about 200 characters
# each.
_MAX_WORLD_CHARS = 12000


def _cap_result(result: str, limit: int = _MAX_RESULT_CHARS) -> str:
    """Bound a command result, cutting at a line break and saying so.

    A cut never lands mid-line, and the note tells the agent how many lines
    are missing so a shortened list is not mistaken for a complete one.
    """
    if len(result) <= limit:
        return result
    kept = result[:limit]
    cut = kept.rfind("\n")
    if cut > 0:
        kept = kept[:cut]
    dropped = result[len(kept) :].count("\n")
    return f"{kept}\n... ({dropped} more line(s) not shown)"


class ParamError(ValueError):
    """A command parameter was rejected before reaching any Lua builder."""


# The only characters a string parameter may contain. Game identifiers
# (UNIT_WARRIOR, TECH_IRON_WORKING, keep, MILITARY, ...) all fit; quotes,
# brackets, spaces and operators — everything needed to inject Lua — do not.
_IDENT_RE = re.compile(r"[A-Za-z0-9_]*")
# Comma-separated identifier lists (the flat trade params below).
_IDENT_LIST_RE = re.compile(r"[A-Za-z0-9_, ]*")
_INT_STR_RE = re.compile(r"-?\d+")

# (action, param) pairs that carry free text. The value skips the identifier
# check and is returned by sanitize_params wrapped in FreeText, which can only
# be embedded in Lua through its .quoted() method.
FREE_TEXT_PARAMS: frozenset[tuple[str, str]] = frozenset({("send_message", "text")})

# Flat params the server's own routing consumes before a GameState method
# signature is available to type them (mailbox routing, trade item parsing).
_INT_PARAMS: frozenset[str] = frozenset(
    {
        "other_player_id",
        "joint_war_target",
        "offer_gold",
        "offer_gold_per_turn",
        "offer_favor",
        "request_gold",
        "request_gold_per_turn",
        "request_favor",
    }
)
_IDENT_LIST_PARAMS: frozenset[str] = frozenset(
    {"offer_resources", "request_resources"}
)

# Nesting allowed in a structured param (set_policies assignments): a
# container of containers of leaves.
_MAX_PARAM_DEPTH = 3


def _as_int(value: Any, where: str) -> int:
    """Return ``value`` as an int, accepting ``3``, ``3.0`` and ``"3"``."""
    if isinstance(value, bool):
        raise ParamError(f"{where} must be an integer, got {value!r}")
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str) and _INT_STR_RE.fullmatch(value.strip()):
        return int(value)
    raise ParamError(f"{where} must be an integer, got {value!r}")


def _check_value(value: Any, where: str, depth: int = 0) -> None:
    """Reject any value that could change the meaning of generated Lua."""
    if value is None or isinstance(value, (bool, int)):
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ParamError(f"{where} must be a finite number")
        return
    if isinstance(value, str):
        if not _IDENT_RE.fullmatch(value):
            raise ParamError(
                f"{where} may only contain letters, digits and underscores, "
                f"got {value!r}"
            )
        return
    if depth >= _MAX_PARAM_DEPTH:
        raise ParamError(f"{where} is nested too deeply")
    if isinstance(value, list):
        for i, item in enumerate(value):
            _check_value(item, f"{where}[{i}]", depth + 1)
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str) or not _IDENT_RE.fullmatch(key):
                raise ParamError(f"{where} has an invalid key {key!r}")
            _check_value(item, f"{where}.{key}", depth + 1)
        return
    raise ParamError(f"{where} has unsupported type {type(value).__name__}")


def sanitize_params(action: str, params: dict[str, Any]) -> dict[str, Any]:
    """Validate a command's params; return them with known ints coerced and
    free-text values wrapped in :class:`FreeText`.

    Raises :class:`ParamError` for anything that is not plain data. Called by
    the server for every command before any routing, and again here before
    dispatch, so no agent-supplied value reaches a Lua builder unchecked.
    """
    if not isinstance(params, dict):
        raise ParamError(f"{action}: params must be an object")
    clean: dict[str, Any] = {}
    for key, value in params.items():
        if not isinstance(key, str) or not key or not _IDENT_RE.fullmatch(key):
            raise ParamError(f"{action}: invalid parameter name {key!r}")
        where = f"{action}.{key}"
        if (action, key) in FREE_TEXT_PARAMS:
            # Already wrapped when the server sanitized the batch first.
            if isinstance(value, FreeText):
                clean[key] = value
            elif isinstance(value, str):
                clean[key] = FreeText(value)
            else:
                raise ParamError(f"{where} must be a string")
        elif key in _INT_PARAMS:
            clean[key] = _as_int(value, where)
        elif key in _IDENT_LIST_PARAMS:
            if not isinstance(value, str) or not _IDENT_LIST_RE.fullmatch(value):
                raise ParamError(
                    f"{where} must be a comma-separated list of type names, "
                    f"got {value!r}"
                )
            clean[key] = value
        else:
            _check_value(value, where)
            clean[key] = value
    return clean


def _bind_to_signature(method: Any, params: dict[str, Any]) -> dict[str, Any]:
    """Check ``params`` against the method's declared parameters and types.

    Unknown names are rejected (no reaching for internal keyword arguments),
    ints are coerced, and each value must have the declared kind. A parameter
    without a recognised annotation is refused rather than passed through.
    """
    sig = inspect.signature(method)
    bound: dict[str, Any] = {}
    for key, value in params.items():
        p = sig.parameters.get(key)
        if p is None or p.kind in (
            inspect.Parameter.VAR_POSITIONAL,
            inspect.Parameter.VAR_KEYWORD,
        ):
            raise ParamError(f"unknown parameter {key!r}")
        ann = p.annotation
        if ann is inspect.Parameter.empty:
            raise ParamError(f"parameter {key!r} has no declared type")
        text = ann if isinstance(ann, str) else getattr(ann, "__name__", str(ann))
        kinds = [part.strip() for part in text.split("|")]
        optional = "None" in kinds
        kinds = [k for k in kinds if k != "None"]
        if value is None:
            if not optional:
                raise ParamError(f"{key} must not be null")
            bound[key] = None
            continue
        if len(kinds) != 1:
            raise ParamError(f"parameter {key!r} has unsupported type {text!r}")
        kind = kinds[0]
        if kind == "int":
            bound[key] = _as_int(value, key)
        elif kind == "str":
            if not isinstance(value, str):
                raise ParamError(f"{key} must be a string, got {value!r}")
            bound[key] = value
        elif kind == "bool":
            if not isinstance(value, bool):
                raise ParamError(f"{key} must be true or false, got {value!r}")
            bound[key] = value
        elif kind.startswith("list"):
            if not isinstance(value, list):
                raise ParamError(f"{key} must be a list")
            bound[key] = value
        elif kind.startswith("dict"):
            if not isinstance(value, dict):
                raise ParamError(f"{key} must be an object")
            bound[key] = value
        else:
            raise ParamError(f"parameter {key!r} has unsupported type {text!r}")
    return bound


def _convert_params(params: dict[str, Any]) -> dict[str, Any]:
    """Rename legacy param names and handle other transforms."""
    converted: dict[str, Any] = {}
    for key, value in params.items():
        key = _PARAM_ALIASES.get(key, key)
        if key == "accept" and isinstance(value, str):
            converted[key] = value.lower() in ("true", "yes", "1", "accept")
        else:
            converted[key] = value
    return converted


async def execute_commands(gs: GameState, commands_json: str, already_counted: int) -> str:
    """Parse and execute a JSON array of commands.

    Args:
        gs: The GameState instance for this seat.
        commands_json: JSON string like
            ``[{"action": "move_unit", "params": {...}}, ...]``.

    Returns:
        A multi-line string with one line per command result.
    """
    try:
        commands: list[dict[str, Any]] = json.loads(commands_json)
    except json.JSONDecodeError as e:
        return f"Invalid JSON: {e}"

    if not isinstance(commands, list):
        return "Error: commands_json must be a JSON array of command objects."

    if not commands:
        return "No commands to execute."

    results: list[str] = []
    total = len(commands) + already_counted

    # Game feedback (notifications, popups, floating text): report what each
    # command adds to the log. Some of it lands seconds late (a war
    # declaration's notification, a ranged attack's popup), after the batch
    # that caused it has returned, so what arrived since this seat's last
    # read is listed first. If the log cannot be reached the batch runs
    # without it.
    earlier = await collect_effects(gs)
    feedback_on = earlier is not None
    # World changes (tiles revealed, foreign units in view, units of ours
    # gained or lost) are diffed in the game against a baseline that this
    # read renews, so the read after the batch reports what the batch
    # changed, whichever command caused it. Like the feedback, a change can
    # land after its batch has returned; this read reports those.
    earlier_world = await collect_world_changes(gs)
    world_on = earlier_world is not None
    if earlier or earlier_world:
        results.append("Since your last command:")
        results.extend(_feedback_block(earlier or []))
        results.extend(_world_block(earlier_world or []))
    ran_any = False

    for i, cmd in enumerate(commands):
        if not isinstance(cmd, dict):
            results.append(f"[{i + 1}/{total}] SKIPPED: not a dict")
            continue

        action = cmd.get("action", "")
        params = cmd.get("params", {})

        if not action:
            results.append(f"[{i + 1}/{total}] SKIPPED: no action specified")
            continue

        if not isinstance(params, dict):
            results.append(f"[{i + 1}/{total}] {action}: SKIPPED: params must be a dict")
            continue

        # Convert params (legacy names → unit_id, etc.), then validate them.
        try:
            converted = sanitize_params(str(action), _convert_params(params))
        except ParamError as e:
            log.warning("Rejected params for %s: %s", action, e)
            results.append(f"[{i + 1}/{total}] {action}: BAD PARAMS — {e}")
            continue
        except Exception:
            log.warning("Param conversion failed for %s", action, exc_info=True)
            results.append(
                f"[{i + 1}/{total}] {action}: ERROR converting params"
            )
            continue

        # Look up method on GameState. Only public coroutine methods are
        # commands; private helpers and plain attributes are not reachable.
        method = (
            getattr(gs, action, None)
            if isinstance(action, str) and not action.startswith("_")
            else None
        )
        if method is None or not inspect.iscoroutinefunction(method):
            results.append(
                f"[{i + 1}/{total}] {action}: UNKNOWN — no such command"
            )
            continue

        try:
            converted = _bind_to_signature(method, converted)
        except ParamError as e:
            log.warning("Rejected params for %s: %s", action, e)
            results.append(f"[{i + 1}/{total}] {action}: BAD PARAMS — {e}")
            continue

        # Execute
        ran_any = True
        try:
            result = await method(**converted)
            if isinstance(result, str):
                result = _cap_result(result)
            results.append(f"[{i + 1}/{total}] {action}: {result}")
        except TypeError as e:
            results.append(
                f"[{i + 1}/{total}] {action}: BAD PARAMS — {e}"
            )
        except Exception as e:
            results.append(
                f"[{i + 1}/{total}] {action}: ERROR — {e}"
            )
        if feedback_on:
            results.extend(_feedback_block(await collect_effects(gs) or []))

    # Feedback lands on later frames than the command that caused it, so
    # look once more after a short wait. What turns up then cannot be tied
    # to one command; floating text carries its tile.
    # The world changes are read after the same wait, for the same reason.
    if ran_any and (feedback_on or world_on):
        await asyncio.sleep(_FEEDBACK_SETTLE_SECONDS)
        if feedback_on:
            late = _feedback_block(await collect_effects(gs) or [])
            if late:
                results.append("After the batch:")
                results.extend(late)
        # A command can leave a diplomacy session open (meeting a civ opens
        # one) that would swallow the next diplomatic action, so close what
        # is open, as end_turn does. Before the world read, so that what
        # closing a session reveals can still land in this batch's report.
        for note in await clear_diplomacy_after_batch(gs):
            results.append(f"Diplomacy: {note}")
        if world_on:
            results.extend(_world_block(await collect_world_changes(gs) or []))

    return "\n".join(results)


def _feedback_block(lines: list[str]) -> list[str]:
    """Indented result lines for a command's game feedback."""
    return [f"    game: {line}" for line in lines]


def _world_block(lines: list[str]) -> list[str]:
    """Result lines for a world-change report, bounded as a whole."""
    if not lines:
        return []
    return _cap_result("\n".join(lines), _MAX_WORLD_CHARS).split("\n")
