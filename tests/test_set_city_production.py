"""Tests for the set_city_production script. What the engine does with it is only
checkable live."""

import pytest

from civ_mcp import lua as lq
from civ_mcp.lua._helpers import lua_production_check


def test_template_is_filled():
    lua = lq.build_produce_item(65536, "district", "DISTRICT_CAMPUS", 3, 4)
    assert 'local ITEM_NAME = "DISTRICT_CAMPUS"' in lua
    assert 'local KIND = "DISTRICT"' in lua
    assert "local TX, TY = 3, 4" in lua
    assert "GameInfo.Districts[ITEM_NAME]" in lua
    assert "CityOperationTypes.PARAM_DISTRICT_TYPE] = item.Hash" in lua


def test_shares_the_start_check_with_the_production_tables():
    check = lua_production_check()
    assert "local function mcpProductionStartCheck" in check
    assert check in lq.build_produce_item(65536, "UNIT", "UNIT_WARRIOR")
    assert check in lq.build_cities_query()


def test_missing_coordinates_are_judged_in_the_game():
    """Only the game knows whether a district is already placed, so a call
    without a tile must reach the Lua instead of being refused."""
    lua = lq.build_produce_item(65536, "DISTRICT", "DISTRICT_CAMPUS")
    assert "local TX, TY = nil, nil" in lua
    assert "MISSING_COORDS|" in lua


def test_placed_item_is_requested_without_its_tile():
    """The engine drops a request that names the tile of an item that is
    already placed (Petra at T88)."""
    lua = lq.build_produce_item(65536, "BUILDING", "BUILDING_PETRA", 18, 25)
    assert "HasBeenPlaced(row.Hash)" in lua
    assert "if not placed and TX ~= nil and TY ~= nil then" in lua


def test_an_item_the_engine_refuses_is_not_requested():
    """The request clears the city's queue even when the item is dropped."""
    lua = lq.build_produce_item(65536, "DISTRICT", "DISTRICT_CAMPUS", 3, 4)
    refused = lua.index("    if not canStart then\n        local reasons = mcpFailureReasons(opResults)")
    assert refused < lua.index("CityManager.RequestOperation(pCity")


@pytest.mark.parametrize(
    "args",
    [
        ("DISTRICT", "DISTRICT_CAMPUS", 3),  # half a tile
        ("IMPROVEMENT", "IMPROVEMENT_FARM"),
    ],
)
def test_bad_arguments_are_refused(args):
    with pytest.raises(ValueError):
        lq.build_produce_item(65536, *args)
