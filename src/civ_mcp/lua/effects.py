"""Game feedback domain — the notifications, popups and floating text the
game shows after an action.

``effect_log.lua`` installs listeners for the three engine events, and for
completed city production, and keeps what they report in a log inside the
game. ``effect_log_read.lua`` lists what is new to a seat and remembers, also
inside the game, how far the seat has read. This module builds both scripts,
parses the reader's answer and turns an entry into a line of text.
"""

from __future__ import annotations

import logging
import re

from civ_mcp.game_text import clean_game_text
from civ_mcp.lua._helpers import SENTINEL, _int, load_lua_template
from civ_mcp.lua.models import GameEffect
from civ_mcp.lua.notifications import BLOCKING_TOOL_MAP, NOTIFICATION_TOOL_MAP

log = logging.getLogger(__name__)

# Notifications that carry no news for an agent.
_NOISE_NOTIFICATIONS: frozenset[str] = frozenset({"NOTIFICATION_QUICK_DEAL"})

# Says that some unit still needs orders. The engine raises it anew after
# almost every command, so it is only worth showing while it blocks the turn.
_COMMAND_UNITS = "NOTIFICATION_COMMAND_UNITS"


def build_effect_log_install() -> str:
    """InGame: install the feedback listeners unless they are there.

    Run by ``handoff.install_all``. Prints ``FXLOG|installed`` or
    ``FXLOG|present``.
    """
    return load_lua_template("effect_log.lua").replace(
        "__MCP_SENTINEL_TAG__", SENTINEL
    )


def build_effect_log_query() -> str:
    """InGame: list what was logged since the calling seat's last read.

    The seat's place in the log is kept in the game and moves to its end, so
    each entry is listed once. Must run with the seat perspective
    (``execute_write``'s default): the reader goes by the seat's player.
    """
    return load_lua_template("effect_log_read.lua").replace(
        "__MCP_SENTINEL_TAG__", SENTINEL
    )


def parse_effect_log(lines: list[str]) -> tuple[int | None, list[GameEffect]]:
    """Parse the reader's output into (current sequence, entries).

    The sequence is None when the ``FX_SEQ|`` line is missing, which means
    the script did not run to its end or the listeners are not installed.
    """
    seq: int | None = None
    effects: list[GameEffect] = []
    for line in lines:
        if line.startswith("FX_SEQ|"):
            try:
                seq = _int(line.split("|", 1)[1])
            except ValueError:
                log.warning("Unreadable effect log sequence line: %r", line)
            continue
        if not line.startswith("FX|"):
            continue
        # FX|seq|turn|kind|x|y|text|a|b, and |blocking for a notification.
        # The Lua side replaces "|" in text.
        parts = line.split("|")
        if len(parts) < 9:
            log.warning("Short effect log line: %r", line)
            continue
        blocking = parts[9] if len(parts) > 9 else ""
        if blocking == "ERR" or blocking.startswith("UNKNOWN_"):
            log.warning("Unexpected end-turn blocking type %s: %r", blocking, line)
        try:
            effects.append(
                GameEffect(
                    seq=_int(parts[1]),
                    turn=_int(parts[2]),
                    kind=parts[3],
                    x=_int(parts[4]),
                    y=_int(parts[5]),
                    text=clean_game_text(parts[6]),
                    detail=parts[7],
                    summary=clean_game_text(parts[8]),
                    blocking=blocking,
                )
            )
        except ValueError:
            log.warning("Unreadable effect log line: %r", line)
    return seq, effects


def _format_notification(effect: GameEffect) -> str | None:
    """The line for a notification, or None when it is not worth showing.

    One that is still open and has an end-turn blocking type needs action.
    That is the rule of the native UI, which puts those on the main action
    button and the others in the list on the right.
    """
    action_required = effect.blocking.startswith(("ENDTURN_BLOCKING_", "UNKNOWN_"))
    if effect.detail in _NOISE_NOTIFICATIONS:
        return None
    if effect.detail == _COMMAND_UNITS and not action_required:
        return None
    hint = None
    if action_required or effect.blocking == "NONE":
        hint = NOTIFICATION_TOOL_MAP.get(effect.detail) or BLOCKING_TOOL_MAP.get(
            effect.blocking
        )
    line = "Action required: " if action_required else "Notification: "
    line += effect.text
    if effect.x >= 0:
        line += f" at ({effect.x},{effect.y})"
    # The title alone often says too little ("Wonder Completed"). With a hint
    # it is a to-do item, whose summary only repeats the title.
    if effect.summary and effect.summary != effect.text and not hint:
        line += f" - {effect.summary}"
    if hint:
        line += f" -> {hint}"
    return line


def format_effect(effect: GameEffect) -> str | None:
    """One line of text for an entry, or None when it is not worth showing."""
    if effect.kind == "N":
        return _format_notification(effect)
    if effect.kind in ("S", "P"):
        return effect.text or None
    if effect.kind == "F":
        if not effect.text:
            return None
        where = f" at ({effect.x},{effect.y})"
        on_tile = f" [{effect.detail}]" if effect.detail else ""
        return f"{effect.text}{where}{on_tile}"
    log.warning("Unknown effect kind %r", effect.kind)
    return None


_PLAIN_NUMBER_RE = re.compile(r"[+-]\d+")


def _own_unit_hp_floater(effect: GameEffect) -> bool:
    """True for damage or healing of the seat's own units: a bare ``-36`` or
    ``+15`` on a tile with one of its units.

    The world watch reports these from the units' real HP. The floating text
    is not a complete record, because the game's UI only raises it when the
    unit is in view of whoever is the local player at that moment.

    A district's damage is worded "-36 Health" or "-79 Defenses" and so is
    never dropped here.
    """
    return (
        effect.kind == "F"
        and _PLAIN_NUMBER_RE.fullmatch(effect.text) is not None
        and "your " in effect.detail
    )


def format_effects(effects: list[GameEffect]) -> list[str]:
    """Text lines for a batch of entries, without repeats or hidden ones."""
    out: list[str] = []
    for effect in effects:
        if _own_unit_hp_floater(effect):
            continue
        text = format_effect(effect)
        if text and text not in out:
            out.append(text)
    return out
