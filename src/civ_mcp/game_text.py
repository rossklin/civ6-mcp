"""Plain text from the game's marked-up text.

The game's localized text carries markup tokens for its UI: ``[ICON_x]``
icons, ``[COLOR_x]`` / ``[COLOR:x]`` ... ``[ENDCOLOR]`` colours and
``[NEWLINE]`` line breaks. This module is the one place that turns them into
plain text. :func:`strip_markup` runs on every tool result (``_logged`` in
server.py), so the Lua scripts leave the markup in and only keep their text
safe for line and ``|`` field parsing (``game_text.lua``).

Rules:

- A colour tag is dropped.
- ``[NEWLINE]`` becomes ``"; "``, or a space after a sentence or a colon, so
  a description stays on its line.
- An icon is dropped when one of the next three words already names it
  (``58 [ICON_Faith] Faith``, ``[ICON_Strength] Unit Combat Strength``,
  ``[ICON_GreatWork_Writing] Writing``);
  otherwise it becomes its word (``+58 [ICON_Faith]`` -> ``+58 Faith``).
  ``[ICON_GoingTo]`` is an arrow and ``[ICON_Bullet]`` is dropped.
- Tags match in any case: the game writes both ``[ICON_x]`` and ``[Icon_x]``.

Text outside these tags, our own brackets such as ``[id:5]`` and the line
structure and indentation of a result are left as they are.
"""

from __future__ import annotations

import re

# A run of [NEWLINE] tags with the spaces around them.
_NEWLINE_RUN_RE = re.compile(r"[ \t]*(?:\[NEWLINE\][ \t]*)+", re.IGNORECASE)
# An icon or colour tag, with the spaces after it.
_TAG_RE = re.compile(
    r"\[(?:ICON_(?P<icon>[A-Za-z0-9_]+)|/?COLOR[^\]\n]*|ENDCOLOR)\](?P<trail>[ \t]*)",
    re.IGNORECASE,
)
# The (up to three) words right after an icon. A number counts as a word
# ("[ICON_Envoy] 1 Envoy").
_NEXT_WORDS_RE = re.compile(r"(\w+)(?:[ \t]+(\w+))?(?:[ \t]+(\w+))?")
# How many leading letters of a word of an icon's name must match a
# following word for the word to count as naming the icon ("Citizen" ~
# "Citizens", "Amenities" ~ "Amenity", GreatWork_Writing ~ "Writing").
_ICON_PREFIX_LETTERS = 4
# Characters after which a converted icon word needs no space.
_NO_SPACE_BEFORE = " \t\n([/"
# Characters before which a converted icon word needs no space.
_NO_SPACE_AFTER = " \t\n.,;:!?)]/"


def _newline(match: re.Match[str]) -> str:
    text = match.string
    start, end = match.start(), match.end()
    # The run already took the spaces before it, so text[start - 1] is the
    # last character of the text before.
    if start == 0 or end == len(text) or text[start - 1] == "\n" or text[end] == "\n":
        return ""  # at the start or end of a line: nothing to join
    if text[start - 1] in ".:;!?":
        return " "
    return "; "


def _icon_name(name: str) -> str:
    """``TradeRoute`` -> ``Trade Route``, ``RESOURCE_IVORY`` -> ``Ivory``."""
    if name.upper().startswith("RESOURCE_"):
        name = name[len("RESOURCE_") :]
    words = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", name.replace("_", " ")).split()
    return " ".join(w if not w.isupper() else w.title() for w in words)


def _icon_is_named_after(name: str, text: str, pos: int) -> bool:
    """Whether one of the three words at ``pos`` starts like a word of the
    icon's name (``[ICON_Strength] Unit Combat Strength``,
    ``[ICON_GreatWork_Writing] Writing``)."""
    words = _NEXT_WORDS_RE.match(text, pos)
    if words is None:
        return False
    prefixes = [w.lower()[:_ICON_PREFIX_LETTERS] for w in _icon_name(name).split()]
    return any(
        w.lower().startswith(p) for w in words.groups() if w for p in prefixes
    )


def _icon_word(icon: str | None, text: str, end: int) -> str:
    """What an icon or colour tag ending at ``end`` becomes; "" to drop it."""
    if icon is None or icon.upper() == "BULLET":
        return ""
    if icon.upper() == "GOINGTO":
        return "->"
    if _icon_is_named_after(icon, text, end):
        return ""
    return _icon_name(icon)


def strip_markup(text: str) -> str:
    """The text with the game's markup tags turned into plain text.

    Works on a whole multi-line tool result: lines, indentation and other
    brackets are kept.
    """
    if "[" not in text:
        return text
    text = _NEWLINE_RUN_RE.sub(_newline, text)

    # Spacing is decided against the text already written, not the input,
    # so that tags next to each other ("+58[ENDCOLOR][ICON_Faith]") are
    # spaced as if the dropped ones had never been there.
    out: list[str] = []
    last = "\n"  # the last character written
    space_wanted = False  # an icon word wants a space before the next text

    def write(segment: str) -> None:
        nonlocal last, space_wanted
        if not segment:
            return
        if space_wanted and segment[0] not in _NO_SPACE_AFTER:
            out.append(" ")
        space_wanted = False
        out.append(segment)
        last = segment[-1]

    pos = 0
    for match in _TAG_RE.finditer(text):
        write(text[pos : match.start()])
        pos = match.end()
        trail = match.group("trail")
        word = _icon_word(match.group("icon"), text, pos)
        if not word:
            # Dropped: keep a single space between the words around it.
            if last not in _NO_SPACE_BEFORE:
                write(trail)
            continue
        write(("" if last in _NO_SPACE_BEFORE else " ") + word)
        if trail:
            write(trail)
        else:
            space_wanted = True
    write(text[pos:])
    return "".join(out)


def clean_game_text(text: str) -> str:
    """One piece of game text as a single plain line.

    :func:`strip_markup`, with real line breaks and runs of white space
    collapsed to single spaces.
    """
    return " ".join(strip_markup(text).split())
