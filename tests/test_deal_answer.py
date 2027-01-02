"""Deals proposed to an AI-answered civ (propose_deal.lua, then
deal_answer.lua polled until the AI's MAKE_DEAL statement has come): enacted
only when the answer is ACCEPTED, or ADJUSTED to the terms we sent. Any other
ADJUSTED reply is a counter-offer, reported with the command (propose_trade,
propose_peace or form_alliance) that proposes its terms."""

import asyncio
import json
import types

from civ_mcp import diplo_session
from civ_mcp.commands import bind_params
from civ_mcp.game_state import GameState
from civ_mcp.lua.diplomacy import (
    PEACE_COMMAND,
    TRADE_COMMAND,
    alliance_command,
    build_alliance_check,
    build_deal_answer_query,
    build_form_alliance,
    build_propose_peace,
    build_propose_trade,
    format_deal_answer,
)
from helpers import make_game

GOLD_5 = [{"type": "GOLD", "amount": 5, "duration": 0}]


def _answer_lua(final=False):
    return build_deal_answer_query(3, final)


class TestProposeDealLua:
    def test_templates_are_filled(self):
        for lua in (
            build_propose_trade(3, GOLD_5, []),
            build_form_alliance(3, "MILITARY", [], []),
            build_propose_peace(3, [], GOLD_5),
            _answer_lua(),
            _answer_lua(True),
        ):
            rest = lua.replace("__MCP_dealStatement", "").replace("__MCP_dealSent", "")
            assert "__MCP_" not in rest
            assert "local target = 3" in lua

    def test_send_installs_the_answer_handler_and_never_accepts(self):
        lua = build_propose_trade(3, GOLD_5, [])
        add = lua.index("Events.DiplomacyStatement.Add(__MCP_dealStatementHandler)")
        send = lua.index("SendWorkingDeal(DealProposalAction.PROPOSED")
        assert add < send
        assert "DealProposalAction.ACCEPTED" not in lua
        # The session stays open for the answer script.
        assert lua.count("CloseSession") == 1  # only on a failed send

    def test_answer_waits_unless_final(self):
        assert "if answer == nil and not false then" in _answer_lua(False)
        assert "if answer == nil and not true then" in _answer_lua(True)

    def test_only_an_agreed_answer_is_enacted(self):
        lua = _answer_lua(True)
        assert lua.count("SendWorkingDeal(DealProposalAction.ACCEPTED") == 1
        assert "local enact = answer == DealProposalAction.ACCEPTED" in lua
        # ADJUSTED is enacted only with the terms we sent.
        assert "mcpDealSignature(reply) == sent" in lua
        guard = lua.rindex("if enact then")
        assert guard < lua.index("SendWorkingDeal(DealProposalAction.ACCEPTED")

    def test_empty_reply_to_an_enacted_deal_shows_the_sent_deal(self):
        lua = _answer_lua(True)
        fallback = lua.index("shown = DealManager.GetWorkingDeal(DealDirection.OUTGOING")
        assert lua.index("if enact and (reply == nil or reply:GetItemCount() == 0)") < fallback
        assert fallback < lua.index("for item in shown:Items()")

    def test_send_records_the_terms_it_sends(self):
        lua = build_propose_trade(3, GOLD_5, [])
        record = lua.index("__MCP_dealSent[tostring(target)")
        assert lua.index("AddItemOfType") < record
        assert record < lua.index("SendWorkingDeal(DealProposalAction.PROPOSED")


class TestPeaceAndAllianceCarryTradeItems:
    def test_peace_is_a_deal_with_a_locked_peace_item(self):
        lua = build_propose_peace(3, GOLD_5, [])
        peace = lua.index("SetSubType(DealAgreementTypes.MAKE_PEACE)")
        assert "pi:SetLocked(true)" in lua
        assert peace < lua.index("AddItemOfType(DealItemTypes.GOLD, me)")
        assert 'RequestSession(me, target, "MAKE_DEAL")' in lua
        assert '"MAKE_PEACE")' not in lua  # no MAKE_PEACE session

    def test_alliance_carries_trade_items(self):
        lua = build_form_alliance(3, "MILITARY", [], GOLD_5)
        assert "SetSubType(DealAgreementTypes.ALLIANCE)" in lua
        assert "AddItemOfType(DealItemTypes.GOLD, target)" in lua


class _ScriptedConn:
    """Answers each execute_write with the next scripted output."""

    def __init__(self, outputs):
        self.outputs = list(outputs)
        self.scripts = []

    async def execute_write(self, lua, perspective=True):
        self.scripts.append(lua)
        return self.outputs.pop(0)


def _propose(outputs, polls=3):
    gs = types.SimpleNamespace(
        conn=_ScriptedConn(outputs),
        DEAL_ANSWER_POLLS=polls,
        DEAL_ANSWER_POLL_INTERVAL=0,
    )
    result = asyncio.run(GameState._propose_deal(gs, "send", 3, TRADE_COMMAND))
    return result, gs.conn.scripts


class TestProposeDealPolling:
    def test_polls_until_the_answer_comes(self):
        answer = ["DEAL_ANSWER|REJECTED|1|3|Brazil", "---END---"]
        result, scripts = _propose(
            [["DEAL_SENT"], ["DEAL_WAITING"], ["DEAL_WAITING"], answer]
        )
        assert result.startswith("REJECTED|")
        assert len(scripts) == 4
        assert "not true then" in scripts[-1]  # the last poll is final

    def test_last_poll_is_final_and_closes_the_session(self):
        result, scripts = _propose(
            [["DEAL_SENT"], ["DEAL_WAITING"], ["DEAL_WAITING"],
             ["DEAL_ANSWER|NONE|1|3|Brazil"]]
        )
        assert result.startswith("NO_ANSWER|")
        assert "not false then" in scripts[1]
        assert "not true then" in scripts[3]

    def test_nothing_sent_skips_polling(self):
        result, scripts = _propose([["ERR:AT_WAR|Cannot trade while at war"]])
        assert result == "Error: AT_WAR|Cannot trade while at war"
        assert len(scripts) == 1


def _form_alliance(monkeypatch, outputs):
    closed: list[str] = []

    async def close_leader_screen(conn):
        closed.append("screen")

    monkeypatch.setattr(diplo_session, "close_leader_screen", close_leader_screen)
    monkeypatch.setattr(GameState, "DEAL_ANSWER_POLLS", 3)
    monkeypatch.setattr(GameState, "DEAL_ANSWER_POLL_INTERVAL", 0)
    result = asyncio.run(make_game(_ScriptedConn(outputs)).form_alliance(2, "RESEARCH"))
    assert closed == ["screen"]
    return result


class TestAllianceCheck:
    """The alliance shows on a later frame than the accept (live T126)."""

    ACCEPTED = ["DEAL_ANSWER|ACCEPTED|2|1|Maya"]

    def test_polled_until_formed(self, monkeypatch):
        result = _form_alliance(
            monkeypatch,
            [["DEAL_SENT"], self.ACCEPTED,
             ["ALLIANCE_NOT_FORMED|diplomatic state 1"],
             ["ALLIANCE_FORMED|ALLIANCE_RESEARCH"]]
        )
        assert result.endswith("Alliance formed: ALLIANCE_RESEARCH.")

    def test_never_formed_is_reported(self, monkeypatch):
        not_formed = ["ALLIANCE_NOT_FORMED|diplomatic state 1"]
        result = _form_alliance(
            monkeypatch,
            [["DEAL_SENT"], self.ACCEPTED, not_formed, not_formed, not_formed]
        )
        assert "does not show as formed" in result

    def test_check_script(self):
        lua = build_alliance_check(1)
        assert "local target = 1" in lua
        assert "GetDiplomaticStateIndex(me)" in lua


def _answer(action, items, extra=()):
    return (
        [f"DEAL_ANSWER|{action}|1|3|Brazil"]
        + [f"DEAL_ITEM|{i}" for i in items]
        + list(extra)
        + ["---END---"]
    )


def _command_in(result):
    return json.loads(result.split("propose them: ", 1)[1].splitlines()[0])


# The live T85 counter-offer to "Diamonds for 3 gold/turn": Brazil wanted
# Diamonds + Open Borders for 8 gold + 7 gold/turn.
BRAZIL_COUNTER = [
    "1|RESOURCES|RESOURCE_DIAMONDS|10|1|30||RESOURCE_DIAMONDS (30 turns) from P1",
    "1|AGREEMENTS|OPEN_BORDERS|-1|0|30||OPEN_BORDERS (30 turns) from P1",
    "3|GOLD||-1|8|0||8 gold from P3",
    "3|GOLD||-1|7|30||7 gold/turn from P3",
]


class TestFormatDealAnswer:
    def test_accepted_lists_the_terms(self):
        result = format_deal_answer(_answer("ACCEPTED", BRAZIL_COUNTER), TRADE_COMMAND)
        assert result.startswith("ACCEPTED|Brazil accepted the trade.")
        assert "You give: RESOURCE_DIAMONDS (30 turns) from P1" in result
        assert "Brazil gives: 8 gold from P3, 7 gold/turn from P3" in result

    def test_counter_offer_is_not_accepted_and_can_be_proposed_back(self):
        result = format_deal_answer(_answer("ADJUSTED", BRAZIL_COUNTER), TRADE_COMMAND)
        assert result.startswith("COUNTER_OFFER|")
        assert "Nothing was traded" in result
        command = _command_in(result)
        assert command == {
            "action": "propose_trade",
            "params": {
                "other_player_id": 3,
                "offer_open_borders": True,
                "request_gold": 8,
                "request_gold_per_turn": 7,
                "offer_resources": "RESOURCE_DIAMONDS",
            },
        }
        # The command passes the param validation as it stands.
        bind_params(make_game(None).propose_trade, command["params"])

    def test_counter_offer_strategic_amount_and_unsupported_items(self):
        items = [
            "3|RESOURCES|RESOURCE_HORSES|2|6|0||6 RESOURCE_HORSES from P3",
            "1|UNITS||5|0|0||item of type UNITS from P1",
        ]
        result = format_deal_answer(_answer("ADJUSTED", items), TRADE_COMMAND)
        assert '"request_resources": "RESOURCE_HORSES:6"' in result
        assert "propose_trade cannot include: item of type UNITS from P1." in result

    def test_counter_offer_with_cities_great_works_and_wars(self):
        items = [
            "1|CITIES||131073|0|0|1|city Coba [owner P1, id 131073] from P1",
            "3|CITIES||393221|0|0|3|city Uxmal [owner P3, id 393221] from P3",
            "3|GREATWORK||4|0|0||great work X [index 4] from P3",
            "3|AGREEMENTS|THIRD_PARTY_WAR|0|0|30||THIRD_PARTY_WAR against Cree (P0) from P3",
        ]
        command = _command_in(format_deal_answer(_answer("ADJUSTED", items), TRADE_COMMAND))
        assert command["params"]["offer_cities"] == [[1, 131073]]
        assert command["params"]["request_cities"] == [[3, 393221]]
        assert command["params"]["request_great_works"] == [4]
        assert command["params"]["request_third_party_war"] == 0
        bind_params(make_game(None).propose_trade, command["params"])

    def test_alliance_counter_offer_is_a_form_alliance_command(self):
        items = [
            "1|AGREEMENTS|ALLIANCE|3|0|30||ALLIANCE (30 turns) from P1",
            "3|AGREEMENTS|ALLIANCE|3|0|30||ALLIANCE (30 turns) from P3",
            "1|GOLD||-1|50|0||50 gold from P1",
        ]
        result = format_deal_answer(_answer("ADJUSTED", items), alliance_command("military"))
        assert "MILITARY alliance" in result
        assert _command_in(result) == {
            "action": "form_alliance",
            "params": {"other_player_id": 3, "alliance_type": "MILITARY", "offer_gold": 50},
        }

    def test_peace_counter_offer_is_a_propose_peace_command(self):
        items = [
            "1|AGREEMENTS|MAKE_PEACE|-1|0|0||MAKE_PEACE from P1",
            "3|AGREEMENTS|MAKE_PEACE|-1|0|0||MAKE_PEACE from P3",
            "1|GOLD||-1|5|30||5 gold/turn from P1",
        ]
        result = format_deal_answer(_answer("ADJUSTED", items), PEACE_COMMAND)
        assert "cannot include" not in result
        assert _command_in(result) == {
            "action": "propose_peace",
            "params": {"other_player_id": 3, "offer_gold_per_turn": 5},
        }

    def test_adjusted_to_our_own_terms_is_accepted(self):
        result = format_deal_answer(_answer("AGREED", BRAZIL_COUNTER), TRADE_COMMAND)
        assert result.startswith("ACCEPTED|Brazil accepted the trade.")

    def test_rejected(self):
        result = format_deal_answer(_answer("REJECTED", []), PEACE_COMMAND)
        assert result == "REJECTED|Brazil rejected the peace (REJECTED)."

    def test_no_answer_is_never_accepted(self):
        result = format_deal_answer(_answer("NONE", BRAZIL_COUNTER), TRADE_COMMAND)
        assert result.startswith("NO_ANSWER|")

    def test_error_line(self):
        assert (
            format_deal_answer(["ERR:AT_WAR|Cannot trade while at war"], TRADE_COMMAND)
            == "Error: AT_WAR|Cannot trade while at war"
        )
