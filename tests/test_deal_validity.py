"""A mailbox deal can become invalid between proposal and acceptance (e.g. the
giver trades the resource away). The engine then silently refuses it, so
every path that sends a deal checks it first (mcpDealProblems in deal_helpers.lua) and an
invalid proposal is cancelled with a reason the proposer is told."""

import asyncio
import types

from civ_mcp import handoff, server
from civ_mcp.deal_mailbox import DealMailbox, PendingProposal, SerializedDealItem
from civ_mcp.lua.diplomacy import (
    DEAL_INVALID_PREFIX,
    build_propose_trade,
    deal_invalid_reason,
)

DIAMONDS = SerializedDealItem(
    item_type="RESOURCE", from_player_id=1, amount=1, duration=30,
    name="RESOURCE_DIAMONDS",
)


def _proposal() -> PendingProposal:
    return PendingProposal(
        from_player=1, to_player=0, items_from_proposer=[DIAMONDS],
        proposed_by="agent",
    )


GATE = "local problems = mcpDealProblems(deal, "
HELPER = "local function mcpDealProblems(deal, a, b)"


class TestBuildersCheckBeforeSending:
    def test_execute_checks_before_sending(self):
        lua = handoff.build_execute_deal_lua(_proposal(), 0)
        assert lua.count(HELPER) == 1
        assert lua.index(HELPER) < lua.index(GATE)
        assert lua.index("AddItemOfType") < lua.index(GATE)
        assert lua.index(GATE) < lua.index("SendWorkingDeal(1, me, other)")

    def test_inject_checks_before_showing(self):
        lua = handoff.build_inject_deal_lua(0, 1, _proposal())
        assert lua.index("AddItemOfType") < lua.index(GATE)
        assert lua.index(GATE) < lua.index('print("INJECTED|')

    def test_propose_trade_checks_before_sending(self):
        lua = build_propose_trade(
            2, [{"type": "GOLD", "amount": 5, "duration": 0}], []
        )
        assert lua.index(GATE) < lua.index("RequestSession")
        assert "ERR:INVALID_DEAL|" in lua


def test_propose_trade_refuses_a_city_state():
    lua = build_propose_trade(5, [{"type": "GOLD", "amount": 5, "duration": 0}], [])
    check = lua.index("if not Players[target]:IsMajor() then")
    assert "ERR:NOT_MAJOR|P5 is not a major civilization" in lua
    # After the HasMet check, and before any deal is touched.
    assert lua.index("HasMet(target)") < check < lua.index("ClearWorkingDeal")


def test_empty_deal_is_a_problem():
    """The engine calls an empty deal VALID, so the count is checked before
    the result (after Validate, which may add items to a peace deal)."""
    lua = build_propose_trade(2, [], [])
    helper = lua[lua.index(HELPER):]
    assert (
        helper.index("deal:Validate()")
        < helper.index("if deal:GetItemCount() == 0 then")
        < helper.index("DealValidationResult.VALID")
    )


def test_deal_invalid_reason():
    assert deal_invalid_reason(["INJECTED|1 items"]) is None
    assert (
        deal_invalid_reason(["x", f"{DEAL_INVALID_PREFIX}gone", "---END---"])
        == "gone"
    )


class TestMailboxInvalidate:
    def test_pending_proposal(self):
        mb = DealMailbox()
        pid = mb.propose(_proposal())
        assert mb.invalidate(pid, "no diamonds") is not None
        assert mb.get(pid) is None
        [(p, outcome)] = mb.drain_answered(1)
        assert outcome == "invalid" and p.invalid_reason == "no diamonds"

    def test_executing_proposal(self):
        mb = DealMailbox()
        pid = mb.propose(_proposal())
        mb.begin_execution(pid)
        assert mb.invalidate(pid, "no diamonds") is not None
        assert mb.abort_execution(pid) is None  # no longer executing


class _FakeConn:
    def __init__(self, lines):
        self.lines = lines

    async def execute_write(self, lua, perspective=True):
        return self.lines


def _execute(lines):
    mb = DealMailbox()
    proposal = _proposal()
    mb.propose(proposal)
    gs = types.SimpleNamespace(conn=_FakeConn(lines))
    result = asyncio.run(server._execute_mailbox_deal(gs, mb, proposal, 0))
    return mb, proposal, result


class TestExecuteMailboxDeal:
    def test_invalid_deal_is_cancelled_and_reported(self):
        reason = "RESOURCE_DIAMONDS (30 turns) from P1 is not valid now"
        mb, proposal, result = _execute([f"{DEAL_INVALID_PREFIX}{reason}", "---END---"])
        assert "cancelled" in result and reason in result
        assert mb.get(proposal.proposal_id) is None
        [line] = server._drain_deal_answers(mb, 1)
        assert "could not go through" in line and reason in line

    def test_missing_result_keeps_the_proposal_pending(self):
        mb, proposal, result = _execute(["EXEC_FAILED|no deal object", "---END---"])
        assert result.startswith("Deal execution failed")
        assert mb.get(proposal.proposal_id) is proposal

    def test_valid_deal_is_accepted(self):
        mb, proposal, result = _execute(["DEAL_EXECUTED|1 items", "---END---"])
        assert "Deal accepted and executed" in result
        [(_, outcome)] = mb.drain_answered(1)
        assert outcome == "accepted"
