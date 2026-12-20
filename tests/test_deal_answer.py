"""Deals proposed to an AI-answered civ (propose_deal.lua, then
deal_answer.lua polled until the answer event has come): enacted only when
the AI's answer (Events.DiplomacyIncomingDeal) is ACCEPTED. A counter-offer
(ADJUSTED) is reported with a propose_trade command for its terms."""

import asyncio
import json
import types

from civ_mcp.command_executor import sanitize_params
from civ_mcp.game_state import GameState
from civ_mcp.lua.diplomacy import (
    alliance_formed_check_lua,
    build_deal_answer_query,
    build_form_alliance,
    build_propose_trade,
    format_deal_answer,
)

GOLD_5 = [{"type": "GOLD", "amount": 5, "duration": 0}]


def _answer_lua(final=False, after=""):
    return build_deal_answer_query(3, final, after)


class TestProposeDealLua:
    def test_templates_are_filled(self):
        for lua in (
            build_propose_trade(3, GOLD_5, []),
            build_form_alliance(3, "MILITARY"),
            _answer_lua(),
            _answer_lua(True, alliance_formed_check_lua("MILITARY")),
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
        lua = _answer_lua(True, alliance_formed_check_lua("MILITARY"))
        assert lua.count("SendWorkingDeal(DealProposalAction.ACCEPTED") == 1
        assert "local enact = answer == DealProposalAction.ACCEPTED" in lua
        # ADJUSTED is enacted only with the terms we sent.
        assert "mcpDealSignature(reply) == sent" in lua
        guard = lua.index("if enact then")
        assert guard < lua.index("SendWorkingDeal(DealProposalAction.ACCEPTED")
        assert lua.rindex("if enact then") < lua.index('print("ALLIANCE_FORMED|"')

    def test_send_records_the_terms_it_sends(self):
        lua = build_propose_trade(3, GOLD_5, [])
        record = lua.index("__MCP_dealSent[tostring(target)")
        assert lua.index("AddItemOfType") < record
        assert record < lua.index("SendWorkingDeal(DealProposalAction.PROPOSED")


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
    result = asyncio.run(GameState._propose_deal(gs, "send", 3, "trade"))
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


def _answer(action, items, extra=()):
    return (
        [f"DEAL_ANSWER|{action}|1|3|Brazil"]
        + [f"DEAL_ITEM|{i}" for i in items]
        + list(extra)
        + ["---END---"]
    )


# The live T85 counter-offer: we asked 3 Horses for our Diamonds; Brazil
# wanted Diamonds + Open Borders for gold.
BRAZIL_COUNTER = [
    "1|RESOURCES|RESOURCE_DIAMONDS|10|1|30|RESOURCE_DIAMONDS (30 turns) from P1",
    "1|AGREEMENTS|OPEN_BORDERS|-1|0|30|OPEN_BORDERS (30 turns) from P1",
    "3|GOLD||-1|8|0|8 gold from P3",
    "3|GOLD||-1|7|30|7 gold/turn from P3",
]


class TestFormatDealAnswer:
    def test_accepted_lists_the_terms(self):
        result = format_deal_answer(_answer("ACCEPTED", BRAZIL_COUNTER), "trade")
        assert result.startswith("ACCEPTED|Brazil accepted the trade.")
        assert "You give: RESOURCE_DIAMONDS (30 turns) from P1" in result
        assert "Brazil gives: 8 gold from P3, 7 gold/turn from P3" in result

    def test_counter_offer_is_not_accepted_and_can_be_proposed_back(self):
        result = format_deal_answer(_answer("ADJUSTED", BRAZIL_COUNTER), "trade")
        assert result.startswith("COUNTER_OFFER|")
        assert "Nothing was traded" in result
        command = json.loads(result.split("propose them: ", 1)[1].splitlines()[0])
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
        sanitize_params("propose_trade", command["params"])

    def test_counter_offer_strategic_amount_and_unsupported_items(self):
        items = [
            "3|RESOURCES|RESOURCE_HORSES|2|6|0|6 RESOURCE_HORSES from P3",
            "1|CITIES||5|0|0|city from P1",
        ]
        result = format_deal_answer(_answer("ADJUSTED", items), "trade")
        assert '"request_resources": "RESOURCE_HORSES:6"' in result
        assert "propose_trade cannot include: city from P1." in result

    def test_alliance_counter_offer_has_no_command(self):
        result = format_deal_answer(
            _answer("ADJUSTED", ["3|GOLD||-1|50|0|50 gold from P3"]), "MILITARY alliance"
        )
        assert "counter-offered" in result
        assert "propose_trade" not in result

    def test_alliance_formed(self):
        lines = _answer(
            "ACCEPTED",
            ["1|AGREEMENTS|ALLIANCE|3|0|30|ALLIANCE (30 turns) from P1"],
            ["ALLIANCE_FORMED|ALLIANCE_MILITARY"],
        )
        result = format_deal_answer(lines, "MILITARY alliance")
        assert "Alliance formed: ALLIANCE_MILITARY." in result

    def test_adjusted_to_our_own_terms_is_accepted(self):
        result = format_deal_answer(_answer("AGREED", BRAZIL_COUNTER), "trade")
        assert result.startswith("ACCEPTED|Brazil accepted the trade.")

    def test_rejected(self):
        result = format_deal_answer(_answer("REJECTED", []), "trade")
        assert result == "REJECTED|Brazil rejected the trade (REJECTED)."

    def test_no_answer_is_never_accepted(self):
        result = format_deal_answer(_answer("NONE", BRAZIL_COUNTER), "trade")
        assert result.startswith("NO_ANSWER|")

    def test_error_line(self):
        assert (
            format_deal_answer(["ERR:AT_WAR|Cannot trade while at war"], "trade")
            == "Error: AT_WAR|Cannot trade while at war"
        )
