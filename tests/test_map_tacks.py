"""Map tack Lua builders (civ_mcp.lua.map_tacks).

These only check the generated Lua text: that every template token is
filled in, that the tile and type land where expected, and that a tack type
cannot break out of its Lua string. The scripts themselves need a live game
with the Detailed Map Tacks mod.
"""

from __future__ import annotations

import re

import pytest

from civ_mcp.commands import ParamError, bind_params
from civ_mcp.game_state import GameState
from civ_mcp.lua._helpers import SENTINEL
from civ_mcp.lua.map_tacks import (
    build_map_tack_create,
    build_map_tack_remove,
    build_map_tack_set,
    build_map_tacks_query,
    normalize_tack_type,
)

_TOKEN_RE = re.compile(r"__(?:MCP|LUA)_[A-Z_]+__")

_ALL_BUILT = [
    build_map_tacks_query(),
    build_map_tacks_query(focus=(18, 21)),
    build_map_tack_create(18, 21, "DISTRICT_CAMPUS"),
    build_map_tack_set(18, 21, "DISTRICT_CAMPUS"),
    build_map_tack_remove(18, 21),
]


@pytest.mark.parametrize("lua", _ALL_BUILT)
def test_no_template_token_left(lua: str) -> None:
    assert _TOKEN_RE.findall(lua) == []


@pytest.mark.parametrize("lua", _ALL_BUILT)
def test_ends_with_sentinel_and_has_helpers(lua: str) -> None:
    assert lua.rstrip().endswith(f'print("{SENTINEL}")')
    # The shared helpers were injected.
    assert "local function describeTack(" in lua
    # Reads the local player, which the connection rewrites to the seat.
    assert "local me = Game.GetLocalPlayer()" in lua


def test_normalize_tack_type() -> None:
    assert normalize_tack_type("district_campus") == "DISTRICT_CAMPUS"
    assert normalize_tack_type("ICON_DISTRICT_CAMPUS") == "DISTRICT_CAMPUS"
    assert normalize_tack_type(" BUILDING_PYRAMIDS ") == "BUILDING_PYRAMIDS"


def test_tile_and_type_are_embedded() -> None:
    lua = build_map_tack_set(18, 21, "district_observatory")
    assert "local x, y = 18, 21" in lua
    assert 'local tackType = "DISTRICT_OBSERVATORY"' in lua


def test_focus_is_nil_or_a_pair() -> None:
    assert "local focus = nil" in build_map_tacks_query()
    assert "local focus = {18, 21}" in build_map_tacks_query(focus=(18, 21))


def test_tack_type_is_quoted_not_spliced() -> None:
    lua = build_map_tack_create(1, 2, 'X" print("pwned") --')
    assert 'local tackType = "X\\" PRINT(\\"PWNED\\") --"' in lua


def test_executor_rejects_non_identifier_tack_type() -> None:
    method = GameState.__new__(GameState).place_map_tack
    with pytest.raises(ParamError, match="tack_type"):
        bind_params(method, {"x": 1, "y": 2, "tack_type": 'X" print(1) --'})


def test_only_create_step_creates_a_pin() -> None:
    # GetMapPin(x, y) creates a pin when the tile has none, so it may only
    # appear as a call in the create step.
    call = "tackCfg:GetMapPin(x, y)"
    assert call in build_map_tack_create(1, 2, "DISTRICT_CAMPUS")
    for lua in (
        build_map_tacks_query(),
        build_map_tack_set(1, 2, "DISTRICT_CAMPUS"),
        build_map_tack_remove(1, 2),
    ):
        code = "\n".join(
            line for line in lua.splitlines() if not line.lstrip().startswith("--")
        )
        assert call not in code
