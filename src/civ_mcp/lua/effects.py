"""Game feedback domain — the notifications, popups and floating text the
game shows after an action.

``effect_log.lua`` installs listeners for the three engine events, and for
completed city production, and keeps what they report in a log inside the
game. This module builds the query that
reads the log, parses the answer and turns an entry into a line of text.
:mod:`civ_mcp.effect_feed` tracks, per seat, what has already been reported.
"""

from __future__ import annotations

import logging
import re

from civ_mcp.lua._helpers import SENTINEL, _int, load_lua_template
from civ_mcp.lua.models import GameEffect

log = logging.getLogger(__name__)

# Ask the log for its current sequence number without listing anything.
MARK_ONLY = -1

# Notifications that say nothing about what an action did: the engine raises
# them again after almost every command.
_NOISE_NOTIFICATIONS: frozenset[str] = frozenset(
    {
        "NOTIFICATION_COMMAND_UNITS",
        "NOTIFICATION_QUICK_DEAL",
    }
)

_COLOR_TAG_RE = re.compile(r"\[(?:COLOR[_:][^\]]*|ENDCOLOR)\]", re.IGNORECASE)
_NEWLINE_TAG_RE = re.compile(r"\[NEWLINE\]", re.IGNORECASE)
_ICON_TAG_RE = re.compile(r"\[ICON_([A-Za-z0-9_]+)\]", re.IGNORECASE)
# An icon's word followed by the same word, possibly in the plural
# ("Citizen Citizens"): the second one is the game's own wording and is kept.
_REPEATED_WORD_RE = re.compile(r"\b(\w+)\s+(\1(?:s|es)?)\b", re.IGNORECASE)


def _icon_word(match: re.Match[str]) -> str:
    name = match.group(1)
    if name.upper() == "GOINGTO":  # the arrow in "You [ICON_GoingTo] Trajan"
        return " -> "
    if name.upper().startswith("RESOURCE_"):
        name = name[len("RESOURCE_") :]
    return " " + name.replace("_", " ").title() + " "


def clean_game_text(text: str) -> str:
    """Turn the game's marked-up text into plain text.

    Colour tags are dropped and an icon tag becomes the word it stands for,
    so ``+58 [ICON_Faith]`` reads ``+58 Faith``. The game often writes the
    word after its icon (``58 [ICON_Faith] Faith``); the doubled word that
    would give is collapsed. Tags are matched in any case: the game spells
    them both ``[ICON_Science]`` and ``[Icon_Science]``.
    """
    text = _COLOR_TAG_RE.sub("", text)
    text = _NEWLINE_TAG_RE.sub("; ", text)
    text = _ICON_TAG_RE.sub(_icon_word, text)
    text = _REPEATED_WORD_RE.sub(r"\2", text)
    return " ".join(text.split())


def build_effect_log_query(since_seq: int) -> str:
    """InGame: install the feedback listeners if needed, then read the log.

    Lists the entries newer than ``since_seq`` that the calling seat may see,
    or nothing when ``since_seq`` is :data:`MARK_ONLY`. Always ends with the
    log's current sequence number. Must run with the seat perspective
    (``execute_write``'s default): the reader filters by the seat's player.
    """
    return (
        load_lua_template("effect_log.lua")
        .replace("__SINCE_SEQ__", str(int(since_seq)))
        .replace("__MCP_SENTINEL_TAG__", SENTINEL)
    )


def parse_effect_log(lines: list[str]) -> tuple[int | None, list[GameEffect]]:
    """Parse the reader's output into (current sequence, entries).

    The sequence is None when the ``FX_SEQ|`` line is missing, which means
    the script did not run to its end.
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
        # FX|seq|turn|kind|x|y|text|a|b — the Lua side replaces "|" in text.
        parts = line.split("|")
        if len(parts) < 9:
            log.warning("Short effect log line: %r", line)
            continue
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
                )
            )
        except ValueError:
            log.warning("Unreadable effect log line: %r", line)
    return seq, effects


def format_effect(effect: GameEffect) -> str | None:
    """One line of text for an entry, or None when it is not worth showing."""
    if effect.kind == "N":
        if effect.detail in _NOISE_NOTIFICATIONS:
            return None
        if effect.summary and effect.summary != effect.text:
            return f"Notification: {effect.text} - {effect.summary}"
        return f"Notification: {effect.text}"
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


def _covered_by_rollover_report(effect: GameEffect) -> bool:
    """True for entries the turn rollover report already has a better
    source for.

    Notifications: the Notifications section of the game state lists the
    open ones with their text.

    Damage and healing of the seat's own units (a bare ``-36`` or ``+15`` on
    a tile with one of its units): the snapshot diff reports these from the
    units' real HP. The floating text is not a complete record, because the
    game's UI only raises it when the unit is in view of whoever is the
    local player at that moment.
    """
    if effect.kind == "N":
        return True
    return (
        effect.kind == "F"
        and _PLAIN_NUMBER_RE.fullmatch(effect.text) is not None
        and "your " in effect.detail
    )


def format_effects(effects: list[GameEffect], rollover: bool = False) -> list[str]:
    """Text lines for a batch of entries, without repeats or hidden ones.

    ``rollover`` leaves out what the turn rollover report covers elsewhere.
    """
    out: list[str] = []
    for effect in effects:
        if rollover and _covered_by_rollover_report(effect):
            continue
        text = format_effect(effect)
        if text and text not in out:
            out.append(text)
    return out
