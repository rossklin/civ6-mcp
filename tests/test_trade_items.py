"""Tests for the trade items of a deal command (propose_trade, propose_peace,
form_alliance).

Every item an agent names beyond gold, favor and open borders is resolved
against the engine's possible deal items (trade_items_check.lua), which gives
the values its deal item needs:
- resources: an accumulating (strategic) resource is a lump sum (amount,
  duration 0), any other (luxury) one copy for 30 turns, so agents write
  ``RESOURCE_IRON:20`` for a strategic resource and ``RESOURCE_DIAMONDS``
  for a luxury;
- cities: ``[owner player ID, city ID]``; the engine entry gives the subtype
  (2 = cede own city or return it, 1 = formally cede a city the receiver
  occupies);
- great works, captured spies: their IDs; third-party war: the target;
  research agreement: the tech.
"""

import asyncio

import pytest

from civ_mcp import deals
from civ_mcp.commands import ParamError, ResourceList, bind_params
from civ_mcp.game_state import GameState
from civ_mcp.lua.diplomacy import build_propose_trade, build_trade_items_check


def _terms(params):
    """The terms of an agent's flat params, as the command gets them."""
    method = GameState.__new__(GameState).propose_trade
    bound = bind_params(method, {"other_player_id": 1, **params})
    del bound["other_player_id"]
    return bound


class TestParseResourceList:
    def test_amounts_are_optional(self):
        assert ResourceList.parse("RESOURCE_IRON:20, RESOURCE_DIAMONDS,") == [
            ("RESOURCE_IRON", 20),
            ("RESOURCE_DIAMONDS", None),
        ]

    @pytest.mark.parametrize(
        "bad", ["RESOURCE_IRON:", "RESOURCE_IRON:0", "RESOURCE_IRON:-3", ":5", "A B"]
    )
    def test_malformed_entries_are_rejected(self, bad):
        with pytest.raises(ParamError):
            ResourceList.parse(bad)

    def test_validator_accepts_amounts_and_rejects_injection(self):
        assert _terms({"offer_resources": "RESOURCE_IRON:20,RESOURCE_TEA"}) == {
            "offer_resources": [("RESOURCE_IRON", 20), ("RESOURCE_TEA", None)]
        }
        for bad in ('RESOURCE_IRON"]', "RESOURCE_IRON:2x", 5):
            with pytest.raises(ParamError, match="request_resources"):
                _terms({"request_resources": bad})


class TestItemParamValidation:
    def test_cities_are_owner_and_id_pairs(self):
        assert _terms({"request_cities": [[0, "393221"]]}) == {
            "request_cities": [(0, 393221)]
        }
        for bad in ([393221], [[0]], [[0, "x"]], "0,393221", [[0, 'a"]']]):
            with pytest.raises(ParamError, match="request_cities"):
                _terms({"request_cities": bad})

    def test_id_lists_and_war_target(self):
        assert _terms(
            {"offer_great_works": [4, "5"], "request_captives": [9], "request_third_party_war": "0"},
        ) == {
            "offer_great_works": [4, 5], "request_captives": [9], "request_third_party_war": 0,
        }
        with pytest.raises(ParamError):
            _terms({"offer_great_works": 4})


class TestDealItems:
    def test_simple_and_resolved_items_of_each_side(self):
        conn = _FakeConn(["REF|0|OK|2|393221|-1|0|city Uxmal"])
        offer, request = asyncio.run(deals.resolve_terms(
            conn, 1, 0,
            _terms({"offer_gold": 5, "offer_favor": 3, "request_cities": [[0, 393221]],
                    "request_gold_per_turn": 2}),
        ))
        assert offer == [
            {"type": "GOLD", "amount": 5, "duration": 0}, {"type": "FAVOR", "amount": 3},
        ]
        assert request == [
            {"type": "CITY", "subtype": 2, "value_type": 393221, "label": "city Uxmal"},
            {"type": "GOLD", "amount": 2, "duration": 30},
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

    def test_engine_builder_adds_a_requested_city(self):
        lua = build_propose_trade(
            0, [], [{"type": "CITY", "subtype": 2, "value_type": 393221}]
        )
        assert "AddItemOfType(DealItemTypes.CITIES, target, me, 2, 393221)" in lua


class _FakeConn:
    def __init__(self, lines):
        self.lines = lines
        self.scripts = []

    async def execute_write(self, lua, perspective=True):
        self.scripts.append(lua)
        return self.lines


def _check(params, lines, proposer=0, target=1):
    """``(error, items)`` and the scripts sent."""
    conn = _FakeConn(lines)
    try:
        items = asyncio.run(
            deals._check_trade_items(conn, proposer, target, _terms(params))
        )
    except deals.TermsError as e:
        return (str(e), None), conn.scripts
    return (None, items), conn.scripts


IRON_OK = "REF|0|RES|1|RESOURCECLASS_STRATEGIC|35|1"
DIAMONDS_OK = "REF|1|RES|0|RESOURCECLASS_LUXURY|2|1"


class TestCheckTradeResources:
    def test_no_items_skips_the_game(self):
        (err, items), scripts = _check({"offer_gold": 10}, [])
        assert err is None and items == {"offer": [], "request": []} and scripts == []

    def test_valid_trade(self):
        (err, items), scripts = _check(
            {
                "offer_resources": "RESOURCE_IRON:20",
                "request_resources": "RESOURCE_DIAMONDS",
            },
            [IRON_OK, DIAMONDS_OK, "---END---"],
        )
        assert err is None
        assert items == {
            "offer": [{"type": "RESOURCE", "name": "RESOURCE_IRON", "amount": 20, "duration": 0}],
            "request": [
                {"type": "RESOURCE", "name": "RESOURCE_DIAMONDS", "amount": 1, "duration": 30}
            ],
        }
        # Each resource is asked about for its giver.
        assert '{i=0, kind="RESOURCE", from=0, to=1, name="RESOURCE_IRON"}' in scripts[0]
        assert '{i=1, kind="RESOURCE", from=1, to=0, name="RESOURCE_DIAMONDS"}' in scripts[0]

    def test_strategic_without_amount_is_rejected(self):
        (err, _), _ = _check({"offer_resources": "RESOURCE_IRON"}, [IRON_OK])
        assert "RESOURCE_IRON:" in err and "up to 35" in err

    def test_luxury_with_amount_is_rejected(self):
        (err, _), _ = _check(
            {"request_resources": "RESOURCE_DIAMONDS:2"},
            ["REF|0|RES|0|RESOURCECLASS_LUXURY|2|1"],
        )
        assert "without an amount" in err

    def test_amount_above_stock_is_rejected(self):
        (err, _), _ = _check({"offer_resources": "RESOURCE_IRON:50"}, [IRON_OK])
        assert "at most 35" in err

    def test_none_to_trade_is_rejected(self):
        (err, _), _ = _check(
            {"offer_resources": "RESOURCE_TEA"},
            ["REF|0|RES|0|RESOURCECLASS_LUXURY|0|1"],
        )
        assert "P0 has no RESOURCE_TEA" in err

    def test_none_to_trade_wins_over_missing_amount(self):
        (err, _), _ = _check(
            {"request_resources": "RESOURCE_IRON"},
            ["REF|0|RES|1|RESOURCECLASS_STRATEGIC|0|1"],
        )
        assert err == "P1 has no RESOURCE_IRON to trade (none to trade)."

    def test_receiver_without_room_is_rejected(self):
        (err, _), _ = _check(
            {"offer_resources": "RESOURCE_IRON:5"},
            ["REF|0|RES|1|RESOURCECLASS_STRATEGIC|35|0"],
        )
        assert "P1 cannot take RESOURCE_IRON" in err

    def test_engine_refusal_is_passed_on(self):
        (err, _), _ = _check(
            {"offer_resources": "RESOURCE_FOO"},
            ["REF|0|NO|RESOURCE_FOO is not a resource type"],
        )
        assert err == "RESOURCE_FOO is not a resource type."

    def test_read_failure_is_an_error(self):
        (err, _), _ = _check(
            {"offer_resources": "RESOURCE_IRON:5"},
            ["REF|0|ERR|GetPossibleDealItems failed: boom"],
        )
        assert "could not read" in err

    def test_missing_result_is_an_error(self):
        (err, _), _ = _check({"offer_resources": "RESOURCE_IRON:5"}, ["---END---"])
        assert "no result" in err


class TestCheckOtherItems:
    def test_city_takes_the_engine_subtype(self):
        (err, items), scripts = _check(
            {"request_cities": [[0, 393221]]},
            ["REF|0|OK|2|393221|-1|0|city Uxmal [owner P0, id 393221] from P0"],
            proposer=1,
            target=0,
        )
        assert err is None
        assert items["request"] == [
            {"type": "CITY", "subtype": 2, "value_type": 393221,
             "label": "city Uxmal [owner P0, id 393221] from P0"}
        ]
        assert '{i=0, kind="CITY", from=0, to=1, owner=0, id=393221}' in scripts[0]

    def test_uncedable_city_is_refused_with_the_engine_reason(self):
        (err, _), _ = _check(
            {"request_cities": [[0, 65536]]},
            ["REF|0|NO|Mikisiw-Wacîhk [owner P0, id 65536] is not a city P0 can give P1"],
            proposer=1,
            target=0,
        )
        assert err.startswith("Mikisiw-Wacîhk")

    def test_third_party_war_takes_war_type_and_duration(self):
        (err, items), scripts = _check(
            {"request_third_party_war": 0},
            ["REF|0|OK|-1258934878|0|1941490022|30|THIRD_PARTY_WAR against Cree (P0) from P2"],
            proposer=1,
            target=2,
        )
        assert items["request"][0] == {
            "type": "AGREEMENT", "subtype": "THIRD_PARTY_WAR", "value_type": 0,
            "war_type": 1941490022, "duration": 30,
            "label": "THIRD_PARTY_WAR against Cree (P0) from P2",
        }
        assert 'sub="THIRD_PARTY_WAR", value=0' in scripts[0]

    def test_joint_war_is_checked_and_added_for_both_sides(self):
        """Against P0: 0 is a player ID, not "no target". The target must land
        under "value_type", the key the mailbox and the Lua builder read."""
        (err, items), scripts = _check(
            {"joint_war_target": 0},
            [
                "REF|0|OK|-768271062|0|1941490022|30|JOINT_WAR against Cree (P0) from P1",
                "REF|1|OK|-768271062|0|1941490022|30|JOINT_WAR against Cree (P0) from P2",
            ],
            proposer=1,
            target=2,
        )
        assert err is None
        for side, giver in (("offer", 1), ("request", 2)):
            assert items[side] == [
                {
                    "type": "AGREEMENT", "subtype": "JOINT_WAR", "value_type": 0,
                    "war_type": 1941490022, "duration": 30,
                    "label": f"JOINT_WAR against Cree (P0) from P{giver}",
                }
            ]
        assert 'from=1, to=2, sub="JOINT_WAR", value=0' in scripts[0]
        assert 'from=2, to=1, sub="JOINT_WAR", value=0' in scripts[0]

    def test_joint_war_not_on_offer_is_refused_once(self):
        """The engine drops such an item from the deal without a word, and the
        AI then accepted the empty deal."""
        reason = "JOINT_WAR is not offered between P1 and P2 now"
        (err, _), _ = _check(
            {"joint_war_target": 3},
            [f"REF|0|NO|{reason}", f"REF|1|NO|{reason}"],
            proposer=2,
            target=1,
        )
        assert err == reason + "."

    def test_research_agreement_is_offered_with_its_tech(self):
        (err, items), scripts = _check(
            {"research_agreement_tech": "TECH_WRITING"},
            ["REF|0|OK|1618981909|7|-1|10|RESEARCH_AGREEMENT TECH_WRITING from P1"],
            proposer=1,
            target=2,
        )
        assert items["offer"][0]["subtype"] == "RESEARCH_AGREEMENT"
        assert items["offer"][0]["value_type"] == 7
        assert 'tech="TECH_WRITING"' in scripts[0]

    def test_great_works_and_captives(self):
        (err, items), _ = _check(
            {"offer_great_works": [4], "request_captives": [9]},
            ["REF|0|OK|55|4|-1|0|great work X", "REF|1|OK|0|9|-1|0|captured spy"],
        )
        assert items["offer"] == [
            {"type": "GREAT_WORK", "subtype": 55, "value_type": 4, "label": "great work X"}
        ]
        assert items["request"] == [{"type": "CAPTIVE", "value_type": 9, "label": "captured spy"}]


def test_check_template_is_filled():
    lua = build_trade_items_check(
        [{"kind": "RESOURCE", "from": 0, "to": 1, "name": "RESOURCE_IRON"}]
    )
    assert "__MCP_" not in lua
    assert "local function mcpItemText(" in lua
    assert "Resource_Consumption" in lua
