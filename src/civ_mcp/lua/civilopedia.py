"""Civilopedia — search the game's built-in encyclopedia and read its pages.

The Civilopedia is a UI screen with its own Lua state, ``CivilopediaScreen``,
where the game keeps the page index, a search index and one layout function
per kind of page. The two templates here run in that state (see
:data:`CIVILOPEDIA_STATE`) and never open or change the screen. See
docs/engine-and-project-notes.md for how a page is turned into text.

The scripts print finished text lines with the game's markup still in them;
:func:`format_civilopedia_lines` cleans them for the agent.
"""

from __future__ import annotations

import logging
import re

from civ_mcp.lua._helpers import SENTINEL, load_lua_template, lua_quote
from civ_mcp.lua.effects import clean_game_text

log = logging.getLogger(__name__)

# Name of the Lua state the templates must run in
# (``GameConnection.execute_in_named_state``).
CIVILOPEDIA_STATE = "CivilopediaScreen"

# Most pages a search lists before it says how many more there are.
MAX_SEARCH_RESULTS = 40

_NEWLINE_TAG_RE = re.compile(r"\[NEWLINE\]", re.IGNORECASE)
_BULLET_TAG_RE = re.compile(r"\[ICON_BULLET\]\s*", re.IGNORECASE)
# An icon tag with the one or two words that follow it.
_ICON_BEFORE_WORDS_RE = re.compile(
    r"\[ICON_([A-Za-z0-9_]+)\]\s*(?=([A-Za-z]+)(?:\s+([A-Za-z]+))?)", re.IGNORECASE
)
# How many leading letters of an icon's name must match a following word.
_ICON_PREFIX_LETTERS = 4


def _drop_named_icon(match: re.Match[str]) -> str:
    """Remove an icon that the text right after it already names.

    Civilopedia text puts an icon before the term it illustrates:
    ``[ICON_Strength] Combat Strength``, ``[ICON_GreatPerson] Great People``,
    ``[ICON_Amenities] Amenity``. Turning the icon into a word as well would
    give "Strength Combat Strength". The icon is dropped when one of the next
    two words starts like the icon's name; otherwise it is kept for
    :func:`clean_game_text` to turn into a word.
    """
    name = match.group(1).lower()
    if name.startswith("resource_"):
        name = name[len("resource_") :]
    prefix = name.replace("_", "")[:_ICON_PREFIX_LETTERS]
    for word in (match.group(2), match.group(3)):
        if word and word.lower().startswith(prefix):
            return ""
    return match.group(0)


def _template(filename: str) -> str:
    """Load a Civilopedia template with the shared helpers and sentinel filled in."""
    return (
        load_lua_template(filename)
        .replace(
            "__LUA_CIVILOPEDIA_COMMON__", load_lua_template("civilopedia_common.lua")
        )
        .replace("__MCP_SENTINEL_TAG__", SENTINEL)
    )


def build_civilopedia_search(query: str = "", section: str = "") -> str:
    """Search pages by title, or list sections or one section's pages.

    With a ``query``: the pages matching it, limited to ``section`` if given.
    With only a ``section``: every page of that section. With neither: the
    sections. Both strings are untrusted and embedded as Lua string literals.
    """
    return (
        _template("civilopedia_search.lua")
        .replace("__MCP_QUERY__", lua_quote(query.strip()))
        .replace("__MCP_SECTION__", lua_quote(section.strip()))
        .replace("__MCP_MAX_RESULTS__", str(MAX_SEARCH_RESULTS))
    )


def build_civilopedia_page(page_id: str, section: str = "") -> str:
    """Render the page with this id as text.

    ``section`` picks between pages that share an id; without it the first
    one is shown. Both strings are untrusted and embedded as Lua string
    literals.
    """
    return (
        _template("civilopedia_page.lua")
        .replace("__MCP_PAGE_ID__", lua_quote(page_id.strip()))
        .replace("__MCP_SECTION__", lua_quote(section.strip()))
    )


def _clean_line(line: str) -> list[str]:
    """One printed line as plain text lines, keeping its indentation.

    A ``[NEWLINE]`` tag or a real line break starts a new line with the same
    indentation, and a bullet icon becomes a dash.
    """
    body = line.lstrip(" ")
    indent = line[: len(line) - len(body)]
    cleaned: list[str] = []
    for part in _NEWLINE_TAG_RE.sub("\n", body).splitlines():
        part = _BULLET_TAG_RE.sub("- ", part)
        part = _ICON_BEFORE_WORDS_RE.sub(_drop_named_icon, part)
        text = clean_game_text(part)
        if text:
            cleaned.append(indent + text)
    return cleaned


def format_civilopedia_lines(lines: list[str]) -> str:
    """Turn a Civilopedia script's output into the text shown to the agent.

    ``WARN:`` lines are logged and left out. An ``ERR:CODE|message`` line
    makes the message the whole answer. No output at all means the script
    did not run, which is reported as such.
    """
    for line in lines:
        if line.startswith("WARN:"):
            log.warning("civilopedia script: %s", line)
    for line in lines:
        if line.startswith("ERR:"):
            code, _, message = line[4:].partition("|")
            log.warning("civilopedia script failed: %s", line)
            return f"Error: {message or code}"
    text: list[str] = []
    for line in lines:
        if not line.startswith("WARN:"):
            text.extend(_clean_line(line))
    if not text:
        log.warning("civilopedia script gave no output: %r", lines)
        return (
            "Error: the Civilopedia gave no answer. Its Lua state "
            f"({CIVILOPEDIA_STATE}) may not be loaded in this game."
        )
    return "\n".join(text)
