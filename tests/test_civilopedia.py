"""Civilopedia Lua builders and output formatting (civ_mcp.lua.civilopedia).

These check the generated Lua text and the cleaning of the scripts' output.
The scripts themselves need a live game.
"""

from __future__ import annotations

import logging
import re

import pytest

from civ_mcp.lua._helpers import SENTINEL
from civ_mcp.lua.civilopedia import (
    CIVILOPEDIA_STATE,
    MAX_SEARCH_RESULTS,
    build_civilopedia_page,
    build_civilopedia_search,
    format_civilopedia_lines,
)

_TOKEN_RE = re.compile(r"__(?:MCP|LUA)_[A-Z_]+__")

_ALL_BUILT = [
    build_civilopedia_search(),
    build_civilopedia_search("zone of control"),
    build_civilopedia_search("campus", "DISTRICTS"),
    build_civilopedia_search(section="CONCEPTS"),
    build_civilopedia_page("UNIT_ARCHER"),
    build_civilopedia_page("INTRO", "UNITS"),
]


def _code_lines(lua: str) -> list[str]:
    return [line for line in lua.splitlines() if not line.lstrip().startswith("--")]


@pytest.mark.parametrize("lua", _ALL_BUILT)
def test_no_template_token_left(lua: str) -> None:
    assert _TOKEN_RE.findall(lua) == []


@pytest.mark.parametrize("lua", _ALL_BUILT)
def test_ends_with_sentinel_and_has_helpers(lua: str) -> None:
    assert lua.rstrip().endswith(f'print("{SENTINEL}")')
    assert "local function pediaText(" in lua


@pytest.mark.parametrize("lua", _ALL_BUILT)
def test_blocks_are_balanced(lua: str) -> None:
    # Count block openers against "end" outside strings and comments.
    opened = closed = 0
    for line in _code_lines(lua):
        line = re.sub(r'"(?:[^"\\]|\\.)*"', '""', line)
        line = line.split("--", 1)[0]
        opened += len(re.findall(r"\b(?:function|if|for|while|do)\b", line))
        # "for ... do" and "while ... do" open one block, not two.
        opened -= len(re.findall(r"\b(?:for|while)\b", line))
        closed += len(re.findall(r"\bend\b", line))
    assert opened == closed


def test_search_arguments_are_embedded() -> None:
    lua = build_civilopedia_search("  zone of control ", " concepts ")
    assert 'local query = "zone of control"' in lua
    assert 'local sectionArg = "concepts"' in lua
    assert f"local maxResults = {MAX_SEARCH_RESULTS}" in lua


def test_empty_search_arguments_are_empty_strings() -> None:
    lua = build_civilopedia_search()
    assert 'local query = ""' in lua
    assert 'local sectionArg = ""' in lua


def test_page_arguments_are_embedded() -> None:
    lua = build_civilopedia_page(" unit_archer ", "UNITS")
    assert 'local pageArg = "unit_archer"' in lua
    assert 'local sectionArg = "UNITS"' in lua


@pytest.mark.parametrize(
    "hostile",
    ['x" print("pwned") --', "a\\", 'a\nprint("pwned")', "]] os.exit() --[["],
)
def test_strings_are_quoted_not_spliced(hostile: str) -> None:
    for lua in (
        build_civilopedia_search(hostile, hostile),
        build_civilopedia_page(hostile, hostile),
    ):
        # No line of code starts with the injected call, and every quote of
        # the input is escaped inside the literal.
        assert not any(
            line.strip().startswith('print("pwned")') for line in _code_lines(lua)
        )
        if '"' in hostile:
            assert '\\"pwned\\"' in lua or '\\" print(' in lua


def test_request_text_never_reaches_loadstring() -> None:
    # Globals are swapped by name through loadstring; the names must come
    # from the fixed collectors table only.
    lua = build_civilopedia_page('X" .. evil', "Y")
    for line in _code_lines(lua):
        if "loadstring(" in line:
            assert "pageArg" not in line and "sectionArg" not in line


def test_page_restores_every_replaced_global() -> None:
    lua = build_civilopedia_page("UNIT_ARCHER")
    assert "for name in pairs(collectors) do setGlobal(name, originals[name]) end" in lua
    # The game's layout function runs protected, so the restore always runs.
    assert "pcall(layout, page)" in lua


def test_state_name() -> None:
    assert CIVILOPEDIA_STATE == "CivilopediaScreen"


def test_format_cleans_markup_and_keeps_indentation() -> None:
    text = format_civilopedia_lines(
        [
            "# Campus (DISTRICTS / DISTRICT_CAMPUS)",
            "[Traits]",
            "  Adjacency Bonus:",
            "    +1 [ICON_Science] Science from every 2 adjacent Rainforest tiles.",
            "  Replaced By:",
            "    Seowon {DISTRICT_SEOWON}",
            "    [ICON_Bullet] +2 [Icon_Science] Science",
            "## Description",
            "A [COLOR_FLOAT_SCIENCE]district[ENDCOLOR] for science.",
        ]
    )
    assert text.splitlines() == [
        "# Campus (DISTRICTS / DISTRICT_CAMPUS)",
        "[Traits]",
        "  Adjacency Bonus:",
        "    +1 Science from every 2 adjacent Rainforest tiles.",
        "  Replaced By:",
        "    Seowon {DISTRICT_SEOWON}",
        "    - +2 Science",
        "## Description",
        "A district for science.",
    ]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        # The icon's term follows it: the icon is dropped.
        (
            "+5 [ICON_Strength] Combat Strength when fighting.",
            "+5 Combat Strength when fighting.",
        ),
        ("Some [ICON_GreatPerson] Great People also.", "Some Great People also."),
        ("+1 [ICON_Amenities] Amenity for every", "+1 Amenity for every"),
        ("of [ICON_Science] Scientific endeavors", "of Scientific endeavors"),
        ("+2 [ICON_Favor] Diplomatic Favor per turn.", "+2 Diplomatic Favor per turn."),
        # Nothing after it names the icon: it becomes a word.
        ("Costs 1 [ICON_RESOURCE_IRON] per turn.", "Costs 1 Iron per turn."),
        ("+58 [ICON_Faith]", "+58 Faith"),
    ],
)
def test_format_icon_words(raw: str, expected: str) -> None:
    assert format_civilopedia_lines([raw]) == expected


def test_format_splits_newline_tags_into_lines() -> None:
    text = format_civilopedia_lines(
        ["  First part.[NEWLINE][NEWLINE]Second part.", "One\nTwo"]
    )
    assert text.splitlines() == ["  First part.", "  Second part.", "One", "Two"]


def test_format_error_line_becomes_the_answer(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger="civ_mcp.lua.civilopedia"):
        text = format_civilopedia_lines(
            ["ERR:PAGE_NOT_FOUND|There is no Civilopedia page with id \"X\"."]
        )
    assert text == 'Error: There is no Civilopedia page with id "X".'
    assert "PAGE_NOT_FOUND" in caplog.text


def test_format_logs_and_hides_warnings(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger="civ_mcp.lua.civilopedia"):
        text = format_civilopedia_lines(
            ["WARN:CIVILOPEDIA_TEXT|could not localize LOC_X", "# Title (A / B)"]
        )
    assert text == "# Title (A / B)"
    assert "could not localize LOC_X" in caplog.text


def test_format_no_output_is_an_error(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger="civ_mcp.lua.civilopedia"):
        text = format_civilopedia_lines([])
    assert text.startswith("Error: the Civilopedia gave no answer")
    assert "no output" in caplog.text
