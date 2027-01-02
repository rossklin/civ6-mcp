"""Tests for the deal commands (propose_trade, propose_peace, form_alliance).

Covers:
  - ``build_check_proposal_eligibility`` / ``_eligibility_guard_lua`` (the
    shared guard that ``build_propose_peace`` and ``build_form_alliance``
    embed, so the mailbox check and the engine path cannot drift).
  - ``_lua_add_deal_item`` handling both subtype encodings (agent enum name
    vs. human int), alliance value-type resolution, and resource index
    resolution by name.
  - which deals go to the mailbox (managed civs) and which to the engine.
"""

import asyncio
import re

import pytest

from civ_mcp import server
from civ_mcp.commands import ParamError, bind_params
from civ_mcp.connection import _parse_mcpdeal_line
from civ_mcp.deal_mailbox import DealMailbox, SerializedDealItem
from civ_mcp.handoff import HandoffConfig, build_execute_deal_lua
from civ_mcp.lua.diplomacy import lua_add_deal_item
from civ_mcp.lua.diplomacy import (
    _eligibility_guard_lua,
    build_check_proposal_eligibility,
    build_form_alliance,
    build_propose_peace,
)
from helpers import make_game


# ---------------------------------------------------------------------------
# Eligibility guard + check builder
# ---------------------------------------------------------------------------


class TestEligibilityGuard:
    def test_peace_guard_checks_war_and_canmakepeace(self):
        lua = _eligibility_guard_lua(3, "MAKE_PEACE")
        assert "IsAtWarWith(target)" in lua
        assert "CanMakePeaceWith(target)" in lua
        assert "ERR:NOT_AT_WAR" in lua
        assert "ERR:CANNOT_MAKE_PEACE" in lua

    def test_alliance_guard_checks_friends_and_civic(self):
        lua = _eligibility_guard_lua(3, "ALLIANCE")
        assert "HasMet(target)" in lua
        assert "IsAtWarWith(target)" in lua
        assert "GetDiplomaticStateIndex(me)" in lua
        assert "ERR:ALREADY_ALLIED" in lua
        assert "ERR:NOT_FRIENDS" in lua
        assert "mcpAllianceMissingCivics(me, target)" in lua
        assert "ERR:NO_CIVIC" in lua

    def test_peace_guard_does_not_mention_alliance_conditions(self):
        lua = _eligibility_guard_lua(3, "MAKE_PEACE")
        assert "mcpAllianceMissingCivics" not in lua
        assert "GetDiplomaticStateIndex" not in lua

    def test_alliance_guard_does_not_mention_peace_conditions(self):
        lua = _eligibility_guard_lua(3, "ALLIANCE")
        assert "CanMakePeaceWith" not in lua


class TestCheckProposalEligibilityBuilder:
    def test_peace_ok_on_success(self):
        lua = build_check_proposal_eligibility(3, "MAKE_PEACE")
        # Declares the locals the guard expects, then prints OK and sentinel.
        assert "local me = Game.GetLocalPlayer()" in lua
        assert "local target = 3" in lua
        assert "local pDiplo = Players[me]:GetDiplomacy()" in lua
        assert 'print("OK|MAKE_PEACE")' in lua
        assert "---END---" in lua

    def test_alliance_ok_on_success(self):
        lua = build_check_proposal_eligibility(5, "alliance")
        # kind is normalised to upper case.
        assert 'print("OK|ALLIANCE")' in lua
        assert "local target = 5" in lua

    def test_does_not_open_session_or_send_deal(self):
        """The check is pure — it must not mutate any working deal or session."""
        lua = build_check_proposal_eligibility(3, "MAKE_PEACE")
        assert "RequestSession" not in lua
        assert "SendWorkingDeal" not in lua
        assert "ClearWorkingDeal" not in lua
        assert "AddItemOfType" not in lua

    def test_kind_normalised(self):
        lua = build_check_proposal_eligibility(3, "make_peace")
        assert 'print("OK|MAKE_PEACE")' in lua


class TestBuildersReuseGuard:
    """build_propose_peace / build_form_alliance embed the shared guard rather
    than re-declaring the conditions inline — so the mailbox check and the
    engine path stay in lockstep."""

    def test_propose_peace_uses_peace_guard(self):
        lua = build_propose_peace(3, [], [])
        # The guard's bail strings appear exactly once (no duplicate inline copy).
        assert lua.count("ERR:NOT_AT_WAR") == 1
        assert lua.count("ERR:CANNOT_MAKE_PEACE") == 1
        assert "CanMakePeaceWith(target)" in lua
        # And it sends a deal holding the peace agreement.
        assert "SetSubType(DealAgreementTypes.MAKE_PEACE)" in lua

    def test_form_alliance_uses_alliance_guard(self):
        lua = build_form_alliance(3, "MILITARY", [], [])
        assert lua.count("ERR:NOT_FRIENDS") == 1
        assert lua.count("ERR:NO_CIVIC") == 1
        assert lua.count("ERR:TARGET_NO_CIVIC") == 1
        # The civics come from the game data, for both sides.
        assert "action.InitiatorPrereqCivic" in lua
        assert "action.TargetPrereqCivic" in lua
        # And it still adds the ALLIANCE agreement item with a value type.
        assert "SetSubType(DealAgreementTypes.ALLIANCE)" in lua
        assert "ai:SetValueType(r.Index)" in lua
        assert 'GameInfo.Alliances["ALLIANCE_MILITARY"]' in lua


# ---------------------------------------------------------------------------
# lua_add_deal_item (the single item builder of every deal path)
# ---------------------------------------------------------------------------


def _lua_add_deal_item(from_var, item):
    return lua_add_deal_item(item, from_var, "other")


def _item(**kw):
    """Build a SerializedDealItem with sensible defaults."""
    return SerializedDealItem(
        item_type=kw.pop("item_type", "AGREEMENT"),
        from_player_id=kw.pop("from_player_id", 1),
        amount=kw.pop("amount", 0),
        duration=kw.pop("duration", 0),
        **kw,
    )


class TestLuaAddDealItemAgreement:
    def test_agent_string_subtype_gets_enum_prefix(self):
        """Agent-constructed items carry the enum NAME — must render as
        DealAgreementTypes.<name>, not a bare global lookup (which is nil)."""
        lua = _lua_add_deal_item("me", _item(subtype="OPEN_BORDERS"))
        assert "SetSubType(DealAgreementTypes.OPEN_BORDERS)" in lua
        assert "SetSubType(OPEN_BORDERS)" not in lua  # no bare form

    def test_agent_peace_uses_enum_name(self):
        lua = _lua_add_deal_item("me", _item(subtype="MAKE_PEACE"))
        assert "SetSubType(DealAgreementTypes.MAKE_PEACE)" in lua

    def test_human_int_subtype_rendered_bare(self):
        """Human-constructed items carry the enum's integer value; the int
        works directly since enum members are ints."""
        lua = _lua_add_deal_item("me", _item(subtype=547027585))
        assert "SetSubType(547027585)" in lua
        assert "DealAgreementTypes.547027585" not in lua

    def test_joint_war_agent_item_sets_target(self):
        """Regression: the presentation path must SetValueType(target) +
        WarType parameter + duration for JOINT_WAR items — without the
        ValueType the item is a war against nobody, which the engine's deal
        validation silently drops (live-observed: empty deal table)."""
        lua = _lua_add_deal_item("me", _item(subtype="JOINT_WAR", value_type=2))
        assert "SetSubType(DealAgreementTypes.JOINT_WAR)" in lua
        assert "ai:SetValueType(2)" in lua
        assert 'SetParameterValue("WarType"' in lua
        assert 'GameInfo.Wars["JOINT_WAR"]' in lua
        assert "if dur then ai:SetDuration(dur) end" in lua

    def test_joint_war_human_int_item_sets_target(self):
        """Human-constructed joint war items (int subtype from the engine)
        get the same treatment."""
        lua = _lua_add_deal_item(
            "me", _item(subtype=-768271062, value_type=2, duration=30)
        )
        assert "SetSubType(-768271062)" in lua
        assert "ai:SetValueType(2)" in lua
        assert 'SetParameterValue("WarType"' in lua

    def test_duration_comes_from_engine_lookup(self):
        """Agreements take their duration from the engine's possible-items
        list (native trade screen flow), read before the item is added."""
        for sub in ("OPEN_BORDERS", "MAKE_PEACE", "JOINT_WAR"):
            lua = _lua_add_deal_item("me", _item(subtype=sub, value_type=2))
            lookup = (
                "local dur = mcpAgreementDuration(deal, me, me, other, "
                f"DealAgreementTypes.{sub}) "
            )
            assert lookup in lua
            assert lua.index(lookup) < lua.index("AddItemOfType")
            assert "if dur then ai:SetDuration(dur) end" in lua
            assert "SetDuration(30)" not in lua

    def test_human_item_duration_is_only_a_fallback(self):
        """A human-constructed item carries the engine-reported duration; it
        is used only when the lookup returns nil."""
        lua = _lua_add_deal_item("me", _item(subtype=547027585, duration=30))
        assert (
            "local dur = mcpAgreementDuration(deal, me, me, other, 547027585) or 30 "
            in lua
        )

    def test_alliance_agent_resolves_value_by_name(self):
        lua = _lua_add_deal_item(
            "me", _item(subtype="ALLIANCE", alliance_type="military")
        )
        assert "SetSubType(DealAgreementTypes.ALLIANCE)" in lua
        assert 'GameInfo.Alliances["ALLIANCE_MILITARY"]' in lua
        assert "ai:SetValueType(r.Index)" in lua

    def test_human_agreement_value_is_set_as_is(self):
        """Human agreement items carry the engine's value (alliance type
        hash, war target); it is set as it came, with no GameInfo lookup."""
        lua = _lua_add_deal_item(
            "me", _item(subtype=1764885355, value_type=1591607776)
        )
        assert "SetSubType(1764885355)" in lua
        assert "ai:SetValueType(1591607776)" in lua
        assert "GameInfo.Alliances" not in lua

    @pytest.mark.parametrize("alliance_hash", [-945164097, -686676514, -768844443])
    def test_human_alliance_with_a_negative_hash_keeps_its_type(self, alliance_hash):
        """Regression (live T104): the Military, Religious and Research hashes
        are negative. They were taken for "no value", the engine dropped the
        untyped alliance and the accepted deal was empty. From the shim's
        lines to the Lua that executes the deal."""
        event = None
        for line in (
            "MCPDEAL|PROPOSED|from=0|to=3",
            f"MCPDEAL_ITEM|AGREEMENT|from=0|amount=0|duration=0|sub=1764885355|value={alliance_hash}",
            f"MCPDEAL_ITEM|AGREEMENT|from=3|amount=0|duration=0|sub=1764885355|value={alliance_hash}",
            "MCPDEAL_END",
        ):
            event = _parse_mcpdeal_line(line)
        mailbox = DealMailbox()
        server._handle_human_deal_proposed(
            mailbox, event, HandoffConfig(human_id=0, agent_ids=(3,))
        )
        (proposal,) = mailbox.get_pending_for(3)
        lua = build_execute_deal_lua(proposal, 3)
        assert lua.count(f"ai:SetValueType({alliance_hash})") == 2

    def test_human_agreement_without_a_value(self):
        """The shim leaves value= out for open borders and peace."""
        lua = _lua_add_deal_item("me", _item(subtype=-242352742, value_type=None))
        assert "SetSubType(-242352742)" in lua
        assert "SetValueType" not in lua

    def test_war_type_from_the_engine_option(self):
        """A third-party war carries the WarType the engine's option gave."""
        lua = _lua_add_deal_item(
            "me", _item(subtype="THIRD_PARTY_WAR", value_type=0, war_type=1941490022)
        )
        assert "ai:SetValueType(0)" in lua
        assert 'ai:SetParameterValue("WarType", 1941490022)' in lua
        assert 'GameInfo.Wars["JOINT_WAR"]' not in lua

    def test_non_alliance_agreement_has_no_value_type(self):
        lua = _lua_add_deal_item("me", _item(subtype="OPEN_BORDERS"))
        assert "SetValueType" not in lua

    def test_peace_has_no_value_type(self):
        lua = _lua_add_deal_item("me", _item(subtype="MAKE_PEACE"))
        assert "SetValueType" not in lua


class TestLuaAddDealItemResource:
    def test_agent_resource_resolved_by_name(self):
        """Agent-constructed RESOURCE items carry only the type name; the index
        must be resolved via GameInfo.Resources (the bug was SetValueType(-1))."""
        lua = _lua_add_deal_item(
            "me",
            _item(item_type="RESOURCE", name="RESOURCE_SILK", amount=1, duration=30),
        )
        assert 'GameInfo.Resources["RESOURCE_SILK"]' in lua
        assert "SetValueType(-1)" not in lua
        assert "SetAmount(1)" in lua
        assert "SetDuration(30)" in lua

    def test_strategic_resource_is_a_lump_sum(self):
        lua = _lua_add_deal_item(
            "me",
            _item(item_type="RESOURCE", name="RESOURCE_IRON", amount=20, duration=0),
        )
        assert "SetAmount(20)" in lua
        assert "SetDuration(0)" in lua

    def test_human_resource_uses_int_value_type(self):
        """Human-constructed RESOURCE items carry the int index from the engine."""
        lua = _lua_add_deal_item(
            "me",
            _item(item_type="RESOURCE", value_type=23, amount=2, duration=30),
        )
        assert "SetValueType(23)" in lua
        assert "GameInfo.Resources" not in lua

    def test_resource_without_name_or_value_falls_back_to_minus_one(self):
        lua = _lua_add_deal_item(
            "me", _item(item_type="RESOURCE", amount=1, duration=30)
        )
        assert "SetValueType(-1)" in lua


class TestLuaAddDealItemOtherTypes:
    def test_gold_unchanged(self):
        lua = _lua_add_deal_item(
            "me", _item(item_type="GOLD", amount=100, duration=0)
        )
        assert "AddItemOfType(DealItemTypes.GOLD, me)" in lua
        assert "SetAmount(100)" in lua
        assert "SetDuration(0)" in lua

    def test_city_uses_the_native_five_argument_add(self):
        """OnClickAvailableCity: AddItemOfType(CITIES, from, to, subType, id)."""
        lua = _lua_add_deal_item(
            "me", _item(item_type="CITY", subtype=1, value_type=393221)
        )
        assert "AddItemOfType(DealItemTypes.CITIES, me, other, 1, 393221)" in lua
        assert "ci:SetSubType(1)" in lua
        assert "ci:SetValueType(393221)" in lua

    def test_great_work_sets_type_and_index(self):
        lua = _lua_add_deal_item(
            "me", _item(item_type="GREAT_WORK", subtype=55, value_type=4)
        )
        assert "AddItemOfType(DealItemTypes.GREATWORK, me)" in lua
        assert "gw:SetSubType(55)" in lua
        assert "gw:SetValueType(4)" in lua

    def test_captive_sets_value(self):
        lua = _lua_add_deal_item("me", _item(item_type="CAPTIVE", value_type=9))
        assert "AddItemOfType(DealItemTypes.CAPTIVE, me)" in lua
        assert "cp:SetValueType(9)" in lua


# ---------------------------------------------------------------------------
# The deal commands: to the mailbox or to the engine
# ---------------------------------------------------------------------------


class _DealConn:
    """Plays the game's answers to what a deal command asks, and records the
    deals sent to the engine, which refuses them (so nothing is polled)."""

    def __init__(self, ref_line="", eligibility="OK|yes", early_empire=(0, 1, 2)):
        self.ref_line = ref_line
        self.eligibility = eligibility
        self.early_empire = early_empire
        self.sent: list[str] = []

    async def execute_write(self, lua, perspective=True):
        if "local refs = " in lua:
            return [self.ref_line]
        if "SendWorkingDeal(DealProposalAction.PROPOSED" in lua:
            self.sent.append(lua)
            return ["ERR:REFUSED|by the test"]
        if 'print("OK|' in lua:
            return [self.eligibility] if self.eligibility else []
        assert "KIND|" in lua, lua
        return ["KIND|MAJOR"]

    async def execute_read(self, lua, perspective=True):
        assert "CIVIC_EARLY_EMPIRE" in lua
        asked = [int(pid) for pid in re.findall(r"hasEE\((\d+)\)", lua)]
        return ["EE|" + "|".join(f"{p}={int(p in self.early_empire)}" for p in asked)]


def _propose(action, target, conn=None, **params):
    """Run a deal command of P1 (the human is P0, both are managed); its
    result, the mailbox's proposals and the deals sent to the engine."""
    gs = make_game(conn or _DealConn())
    method = getattr(gs, action)
    args = bind_params(method, {"other_player_id": target, **params})
    result = asyncio.run(method(**args))
    return result, gs.shared.deals.all_pending(), gs.conn.sent


_ALLIANCE = {"alliance_type": "military"}


class TestDealsWithAManagedCiv:
    @pytest.mark.parametrize(
        ("action", "extra", "agreement"),
        [
            ("propose_trade", {}, []),
            ("propose_peace", {}, [("MAKE_PEACE", "")]),
            ("form_alliance", _ALLIANCE, [("ALLIANCE", "MILITARY")]),
        ],
    )
    def test_are_filed_in_the_mailbox(self, action, extra, agreement):
        """Peace and an alliance are items both sides give."""
        result, (p,), sent = _propose(action, 0, offer_gold=50, **extra)
        assert "awaiting response" in result and p.proposal_id in result
        assert (p.from_player, p.to_player, p.proposed_by) == (1, 0, "agent")
        gold, *ours = p.items_from_proposer
        assert (gold.item_type, gold.amount, gold.from_player_id) == ("GOLD", 50, 1)
        for items in (ours, p.items_from_target):
            assert [(i.subtype, i.alliance_type) for i in items] == agreement
        assert sent == []

    @pytest.mark.parametrize(
        ("eligibility", "reason"),
        [("ERR:NOT_AT_WAR|x", "Error: NOT_AT_WAR|x"), ("", "no result")],
    )
    def test_what_is_not_possible_is_not_filed(self, eligibility, reason):
        for action, extra in (("propose_peace", {}), ("form_alliance", _ALLIANCE)):
            conn = _DealConn(eligibility=eligibility)
            result, filed, sent = _propose(action, 0, conn, **extra)
            assert reason in result
            assert filed == [] and sent == []

    def test_open_borders_as_a_diplomatic_action(self):
        """It went to the engine, where the built-in AI answered for the
        player."""
        gs = make_game(_DealConn())
        asyncio.run(gs.send_diplomatic_action(0, "open_borders"))
        (p,) = gs.shared.deals.all_pending()
        for items in (p.items_from_proposer, p.items_from_target):
            assert [i.subtype for i in items] == ["OPEN_BORDERS"]
        assert gs.conn.sent == []


class TestDealsWithABuiltInAI:
    @pytest.mark.parametrize(
        ("action", "extra", "lua"),
        [
            ("propose_trade", {}, "Cannot trade while at war"),
            ("propose_peace", {}, "DealAgreementTypes.MAKE_PEACE"),
            ("form_alliance", _ALLIANCE, 'GameInfo.Alliances["ALLIANCE_MILITARY"]'),
        ],
    )
    def test_are_sent_to_the_engine_with_their_items(self, action, extra, lua):
        result, filed, (sent,) = _propose(
            action, 2, offer_gold=100, request_gold_per_turn=3, **extra
        )
        assert result == "Error: REFUSED|by the test"
        assert filed == []
        assert lua in sent
        assert "AddItemOfType(DealItemTypes.GOLD, me)" in sent
        assert "AddItemOfType(DealItemTypes.GOLD, target)" in sent


class TestTermsAreRefused:
    def test_unknown_alliance_type(self):
        result, filed, sent = _propose("form_alliance", 0, alliance_type="MILTARY")
        assert "alliance_type must be one of MILITARY" in result
        assert filed == [] and sent == []

    @pytest.mark.parametrize("target", [0, 2])
    def test_open_borders_without_the_civic(self, target):
        """A mailbox deal is forced through without the engine's checks."""
        conn = _DealConn(early_empire=(1,))
        result, filed, sent = _propose("propose_trade", target, conn, request_open_borders=True)
        assert result.startswith("Error: Open Borders requires the Early Empire civic")
        assert f"P{target} does not have" in result
        assert filed == [] and sent == []
        # Only the side that grants it needs the civic
        _, filed, sent = _propose("propose_trade", target, conn, offer_open_borders=True)
        assert len(filed) + len(sent) == 1

    @pytest.mark.parametrize(
        ("action", "param"),
        [
            ("propose_trade", "offer_peace"), ("propose_trade", "offer_alliance"),
            ("propose_peace", "offer_peace"), ("propose_trade", "offer_golds"),
        ],
    )
    def test_params_that_are_not_terms(self, action, param):
        with pytest.raises(ParamError, match=f"unknown parameter '{param}'"):
            _propose(action, 0, **{param: 1})


_GREAT_WORK_REF = (
    "REF|0|OK|55|0|-1|0|great work The Art of War [index 0] from P4"
)


class TestResolvedItemsReachTheDeal:
    @pytest.mark.parametrize(
        "action, extra",
        [
            ("propose_trade", {}),
            ("propose_peace", {}),
            ("form_alliance", {"alliance_type": "MILITARY"}),
        ],
    )
    @pytest.mark.parametrize(
        "item, ref_line, expected",
        [
            (
                {"request_great_works": [0]},
                _GREAT_WORK_REF,
                "gw:SetSubType(55) gw:SetValueType(0)",
            ),
            (
                {"offer_great_works": [0]},
                "REF|0|OK|55|0|-1|0|great work The Art of War [index 0] from P1",
                "gw:SetSubType(55) gw:SetValueType(0)",
            ),
            (
                {"request_cities": [[4, 393221]]},
                "REF|0|OK|2|393221|-1|0|city Uxmal [owner P4, id 393221] from P4",
                "DealItemTypes.CITIES, target, me, 2, 393221)",
            ),
            (
                {"offer_captives": [9]},
                "REF|0|OK|0|9|-1|0|captured spy Ana [id 9] from P1",
                "cp:SetValueType(9)",
            ),
            (
                {"request_third_party_war": 0},
                "REF|0|OK|-1258934878|0|1941490022|30|THIRD_PARTY_WAR against Cree (P0) from P4",
                'ai:SetParameterValue("WarType", 1941490022)',
            ),
            (
                {"research_agreement_tech": "TECH_WRITING"},
                "REF|0|OK|1618981909|7|-1|10|RESEARCH_AGREEMENT TECH_WRITING from P1",
                "ai:SetValueType(7)",
            ),
        ],
    )
    def test_item_reaches_the_deal(self, action, extra, item, ref_line, expected):
        _, _, (sent,) = _propose(action, 4, _DealConn(ref_line), **extra, **item)
        assert expected in sent

    def test_mailbox_items_keep_their_label(self):
        _, (proposal,), _ = _propose(
            "propose_trade", 0, _DealConn(_GREAT_WORK_REF), request_great_works=[0]
        )
        (item,) = proposal.items_from_target
        assert item.label == "great work The Art of War [index 0] from P4"