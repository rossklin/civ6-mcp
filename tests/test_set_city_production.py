"""Tests for set_city_production silent-failure detection.

The game's CityManager.RequestOperation is fire-and-forget; even when
CanStartOperation returned true, it can silently no-op if the queue is
in a degenerate state. The OK-path verification catches this.
"""

import asyncio
import types

from civ_mcp import lua as lq
from civ_mcp.game_state import GameState
from civ_mcp.lua._helpers import lua_production_check


class _StubConnection:
    """Stubs execute_write and execute_read with queued responses."""

    def __init__(self, write_lines, read_lines):
        self._write = list(write_lines)
        self._read = list(read_lines)

    async def execute_write(self, lua):
        return self._write.pop(0)

    async def execute_read(self, lua):
        return self._read.pop(0)


def _gs(write_lines, read_lines) -> GameState:
    gs = GameState.__new__(GameState)
    gs.conn = _StubConnection(write_lines, read_lines)
    return gs


class TestProduceItemBuilder:
    def test_template_is_fully_substituted(self):
        lua = lq.build_produce_item(65536, "district", "DISTRICT_CAMPUS", 3, 4)
        assert "__" not in lua.replace("__index", "")
        assert 'local ITEM_NAME = "DISTRICT_CAMPUS"' in lua
        assert 'local KIND = "DISTRICT"' in lua
        assert "local TX, TY = 3, 4" in lua
        assert "GameInfo.Districts[ITEM_NAME]" in lua
        assert "CityOperationTypes.PARAM_DISTRICT_TYPE] = item.Hash" in lua

    def test_shares_the_start_check_with_the_production_tables(self):
        check = lua_production_check()
        assert "local function mcpProductionStartCheck" in check
        assert check in lq.build_produce_item(65536, "UNIT", "UNIT_WARRIOR")
        assert check in lq.build_cities_query()

    def test_missing_coordinates_are_judged_in_the_game(self):
        """Only the game knows whether a district is already placed, so a
        call without a tile must reach the Lua instead of being refused."""
        lua = lq.build_produce_item(65536, "DISTRICT", "DISTRICT_CAMPUS")
        assert "local TX, TY = nil, nil" in lua
        assert "ERR:MISSING_COORDS" in lua
        assert "RequestOperation" in lua

    def test_one_coordinate_is_refused(self):
        lua = lq.build_produce_item(65536, "DISTRICT", "DISTRICT_CAMPUS", 3)
        assert "ERR:MISSING_COORDS" in lua
        assert "RequestOperation" not in lua

    def test_placed_item_is_requested_without_its_tile(self):
        """The engine drops a request that names the tile of an item that is
        already placed (Petra at T88)."""
        lua = lq.build_produce_item(65536, "BUILDING", "BUILDING_PETRA", 18, 25)
        assert "HasBeenPlaced(row.Hash)" in lua
        assert "if not placed and TX ~= nil and TY ~= nil then" in lua

    def test_unknown_item_type_is_refused(self):
        lua = lq.build_produce_item(65536, "IMPROVEMENT", "IMPROVEMENT_FARM")
        assert "ERR:INVALID_TYPE" in lua
        assert "RequestOperation" not in lua


class TestSetCityProductionVerification:
    def test_ok_path_verified(self):
        """CanStartOperation=true, verify confirms → return original OK."""
        gs = _gs(
            write_lines=[["OK:PRODUCING|BUILDING_MONUMENT|6 turns"]],
            read_lines=[["CONFIRMED"]],
        )
        result = asyncio.run(
            gs.set_city_production(65536, "BUILDING", "BUILDING_MONUMENT")
        )
        assert result == "PRODUCING|BUILDING_MONUMENT|6 turns"

    def test_ok_path_silent_failure(self):
        """Lua returns OK but verify reads NOT_SET → SILENT_FAILURE error."""
        gs = _gs(
            write_lines=[["OK:PRODUCING|UNIT_TRADER|1 turns"]],
            read_lines=[["NOT_SET|current=nil|expected=UNIT_TRADER"]],
        )
        result = asyncio.run(gs.set_city_production(262145, "UNIT", "UNIT_TRADER"))
        assert "SILENT_FAILURE" in result
        assert "UNIT_TRADER" in result
        assert "clears the city's previous production" in result
        assert "Retry" not in result

    def test_cannot_produce_bypasses_verify(self):
        """Hard error from CanProduce check never reaches the verify path."""
        gs = _gs(
            write_lines=[
                [
                    "ERR:CANNOT_PRODUCE|BUILDING_UNIVERSITY cannot be produced "
                    "(requires DISTRICT_CAMPUS district)"
                ]
            ],
            read_lines=[],  # never called
        )
        result = asyncio.run(
            gs.set_city_production(65536, "BUILDING", "BUILDING_UNIVERSITY")
        )
        assert "CANNOT_PRODUCE" in result

    def test_start_check_refusal_is_returned_with_reasons(self):
        """ERR:CANNOT_START from the shared start check is passed through."""
        gs = _gs(
            write_lines=[
                [
                    "ERR:CANNOT_START|DISTRICT_CAMPUS cannot start: "
                    "This city needs at least 4 Population."
                ]
            ],
            read_lines=[],  # never called
        )
        result = asyncio.run(
            gs.set_city_production(65536, "DISTRICT", "DISTRICT_CAMPUS", 3, 4)
        )
        assert result == (
            "Error: CANNOT_START|DISTRICT_CAMPUS cannot start: "
            "This city needs at least 4 Population."
        )

    def test_unconfirmed_request_reports_operation_reasons(self):
        """MAYBE with reasons, queue not changed → the reasons are reported."""
        gs = _gs(
            write_lines=[
                [
                    "MAYBE:PRODUCING|DISTRICT_CAMPUS|canStart=false"
                    "|REASONS:Too close to another city.|PILLAGED:DISTRICT_HARBOR"
                ]
            ],
            read_lines=[["NOT_SET|current=nil|expected=DISTRICT_CAMPUS"]],
        )
        result = asyncio.run(
            gs.set_city_production(65536, "DISTRICT", "DISTRICT_CAMPUS", 3, 4)
        )
        assert result.startswith(
            "Error: CANNOT_START|DISTRICT_CAMPUS cannot start: "
            "Too close to another city.."
        )
        assert "PILLAGED" not in result
        assert "Tried (3,4)" in result

    def test_unconfirmed_request_lists_the_valid_tiles(self):
        """MAYBE with TILES, queue not changed → the tiles are in the error."""
        gs = _gs(
            write_lines=[
                [
                    "MAYBE:PRODUCING|DISTRICT_CAMPUS|canStart=false"
                    "|TILES:20,15 (+4 science), 19,19 (+2 science, buy) +7 more"
                ]
            ],
            read_lines=[["NOT_SET|current=nil|expected=DISTRICT_CAMPUS"]],
        )
        result = asyncio.run(
            gs.set_city_production(65536, "DISTRICT", "DISTRICT_CAMPUS", 3, 4)
        )
        assert result == (
            "Error: CANNOT_START|DISTRICT_CAMPUS cannot start. Tried (3,4). "
            "Tiles it can go on: 20,15 (+4 science), 19,19 (+2 science, buy) "
            "+7 more. Use place_map_tack to check another tile."
        )

    def test_unconfirmed_request_for_a_placed_item_names_its_tile(self):
        """MAYBE with PLACED → no advice to pick another tile."""
        gs = _gs(
            write_lines=[
                ["MAYBE:PRODUCING|BUILDING_PETRA|canStart=false|PLACED:18,25"]
            ],
            read_lines=[["NOT_SET|current=NONE|expected=BUILDING_PETRA"]],
        )
        result = asyncio.run(
            gs.set_city_production(458758, "BUILDING", "BUILDING_PETRA")
        )
        assert result == (
            "Error: CANNOT_START|BUILDING_PETRA cannot start. "
            "It is already placed at 18,25."
        )

    def test_verify_failure_falls_through(self):
        """If verify itself throws, return the original OK optimistically."""

        class _ThrowingConn:
            async def execute_write(self, lua):
                return ["OK:PRODUCING|UNIT_WARRIOR|2 turns"]

            async def execute_read(self, lua):
                raise RuntimeError("connection dropped")

        gs = GameState.__new__(GameState)
        gs.conn = _ThrowingConn()
        result = asyncio.run(gs.set_city_production(65536, "UNIT", "UNIT_WARRIOR"))
        assert result == "PRODUCING|UNIT_WARRIOR|2 turns"
