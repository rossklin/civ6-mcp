"""Tests for resource items in propose_trade.

The engine trades an accumulating (strategic) resource as a lump sum (amount,
duration 0) and any other (luxury) resource as one copy for 30 turns
(DiplomacyDealView_Expansion2.lua). Agents write ``RESOURCE_IRON:20`` for a
strategic resource and a bare ``RESOURCE_DIAMONDS`` for a luxury.
"""

import asyncio
import types

import pytest

from civ_mcp import server
from civ_mcp.command_executor import ParamError, parse_resource_list, sanitize_params
from civ_mcp.lua.diplomacy import build_propose_trade, build_trade_resources_check


class TestParseResourceList:
    def test_amounts_are_optional(self):
        assert parse_resource_list("RESOURCE_IRON:20, RESOURCE_DIAMONDS,") == [
            ("RESOURCE_IRON", 20),
            ("RESOURCE_DIAMONDS", None),
        ]

    @pytest.mark.parametrize(
        "bad", ["RESOURCE_IRON:", "RESOURCE_IRON:0", "RESOURCE_IRON:-3", ":5", "A B"]
    )
    def test_malformed_entries_are_rejected(self, bad):
        with pytest.raises(ParamError):
            parse_resource_list(bad)

    def test_validator_accepts_amounts_and_rejects_injection(self):
        ok = {"offer_resources": "RESOURCE_IRON:20,RESOURCE_TEA"}
        assert sanitize_params("propose_trade", ok) == ok
        for bad in ('RESOURCE_IRON"]', "RESOURCE_IRON:2x", 5):
            with pytest.raises(ParamError):
                sanitize_params("propose_trade", {"request_resources": bad})


class TestParseTradeParams:
    def test_strategic_is_lump_sum_and_luxury_is_per_turn(self):
        offer, request = server._parse_trade_params(
            {
                "offer_resources": "RESOURCE_IRON:20",
                "request_resources": "RESOURCE_DIAMONDS",
            },
            {"RESOURCE_IRON": True, "RESOURCE_DIAMONDS": False},
        )
        assert offer == [
            {"type": "RESOURCE", "name": "RESOURCE_IRON", "amount": 20, "duration": 0}
        ]
        assert request == [
            {
                "type": "RESOURCE",
                "name": "RESOURCE_DIAMONDS",
                "amount": 1,
                "duration": 30,
            }
        ]

    def test_engine_builder_uses_item_amount_and_duration(self):
        lua = build_propose_trade(
            1,
            [{"type": "RESOURCE", "name": "RESOURCE_IRON", "amount": 20, "duration": 0}],
            [],
        )
        assert 'GameInfo.Resources["RESOURCE_IRON"]' in lua
        assert "SetAmount(20)" in lua
        assert "SetDuration(0)" in lua
        assert "IsValid()" in lua


class _FakeConn:
    def __init__(self, lines):
        self.lines = lines
        self.scripts = []

    async def execute_write(self, lua, perspective=True):
        self.scripts.append(lua)
        return self.lines


def _check(params, lines, proposer=0, target=1):
    gs = types.SimpleNamespace(conn=_FakeConn(lines))
    result = asyncio.run(server._check_trade_resources(gs, proposer, target, params))
    return result, gs.conn.scripts


IRON_OK = "RES|RESOURCE_IRON|0|1|RESOURCECLASS_STRATEGIC|35|1"
DIAMONDS_OK = "RES|RESOURCE_DIAMONDS|1|0|RESOURCECLASS_LUXURY|2|1"


class TestCheckTradeResources:
    def test_no_resources_skips_the_game(self):
        (err, lump), scripts = _check({"offer_gold": 10}, [])
        assert err is None and lump == {} and scripts == []

    def test_valid_trade(self):
        (err, lump), scripts = _check(
            {
                "offer_resources": "RESOURCE_IRON:20",
                "request_resources": "RESOURCE_DIAMONDS",
            },
            [IRON_OK, DIAMONDS_OK, "---END---"],
        )
        assert err is None
        assert lump == {"RESOURCE_IRON": True, "RESOURCE_DIAMONDS": False}
        # Each resource is asked about for its giver.
        assert '{name="RESOURCE_IRON", from=0}' in scripts[0]
        assert '{name="RESOURCE_DIAMONDS", from=1}' in scripts[0]

    def test_strategic_without_amount_is_rejected(self):
        (err, _), _ = _check({"offer_resources": "RESOURCE_IRON"}, [IRON_OK])
        assert "RESOURCE_IRON:" in err and "up to 35" in err

    def test_luxury_with_amount_is_rejected(self):
        (err, _), _ = _check(
            {"request_resources": "RESOURCE_DIAMONDS:2"}, [DIAMONDS_OK]
        )
        assert "without an amount" in err

    def test_amount_above_stock_is_rejected(self):
        (err, _), _ = _check({"offer_resources": "RESOURCE_IRON:50"}, [IRON_OK])
        assert "at most 35" in err

    def test_none_to_trade_is_rejected(self):
        (err, _), _ = _check(
            {"offer_resources": "RESOURCE_TEA"},
            ["RES|RESOURCE_TEA|0|0|RESOURCECLASS_LUXURY|0|1"],
        )
        assert "P0 has no RESOURCE_TEA" in err

    def test_none_to_trade_wins_over_missing_amount(self):
        (err, _), _ = _check(
            {"request_resources": "RESOURCE_IRON"},
            ["RES|RESOURCE_IRON|1|1|RESOURCECLASS_STRATEGIC|0|1"],
        )
        assert err == "P1 has no RESOURCE_IRON to trade (none to trade)."

    def test_receiver_without_room_is_rejected(self):
        (err, _), _ = _check(
            {"offer_resources": "RESOURCE_IRON:5"},
            ["RES|RESOURCE_IRON|0|1|RESOURCECLASS_STRATEGIC|35|0"],
        )
        assert "P1 cannot take RESOURCE_IRON" in err

    def test_unknown_resource_is_rejected(self):
        (err, _), _ = _check(
            {"offer_resources": "RESOURCE_FOO"}, ["RES_UNKNOWN|RESOURCE_FOO"]
        )
        assert err == "RESOURCE_FOO is not a resource type."

    def test_stock_read_failure_is_an_error(self):
        (err, _), _ = _check(
            {"offer_resources": "RESOURCE_IRON:5"},
            ["RES_NOSTOCK|RESOURCE_IRON|0|boom"],
        )
        assert "could not read" in err


def test_check_template_is_filled():
    lua = build_trade_resources_check(0, 1, [("RESOURCE_IRON", 0)])
    assert "__MCP_" not in lua
    assert "local proposer = 0" in lua
    assert "local target = 1" in lua
    assert "Resource_Consumption" in lua
