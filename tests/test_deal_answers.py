"""Tests for reporting the answer to a trade proposal back to its proposer.

The human answers an agent's proposal on the native trade screen; the deal
shim prints ``MCPDEAL_RESPONDED`` and the server records it. An agent answers
the human's proposal with ``respond_to_trade``. Either way the proposer is
told once: an agent at its next turn start, the human in chat.
"""

import asyncio

import pytest

from civ_mcp import handoff, server
from civ_mcp.connection import _parse_mcpdeal_line
from civ_mcp.deal_mailbox import DealMailbox, PendingProposal, SerializedDealItem
from civ_mcp.handoff import HandoffConfig


def _propose(mb, from_player=1, to_player=0):
    """The proposer offers 50 gold for 20 iron."""
    return mb.propose(PendingProposal(
        from_player=from_player,
        to_player=to_player,
        items_from_proposer=[SerializedDealItem(
            item_type="GOLD", from_player_id=from_player, amount=50, duration=0
        )],
        items_from_target=[SerializedDealItem(
            item_type="RESOURCE", from_player_id=to_player, amount=20, duration=0,
            name="RESOURCE_IRON",
        )],
    ))


class TestParseDealResponded:
    def test_accepted(self):
        assert _parse_mcpdeal_line("MCPDEAL_RESPONDED|abc123|ACCEPTED") == {
            "type": "deal_responded",
            "proposal_id": "abc123",
            "response": "ACCEPTED",
        }

    def test_rejected(self):
        result = _parse_mcpdeal_line("MCPDEAL_RESPONDED|abc123|REJECTED")
        assert result["response"] == "REJECTED"

    def test_malformed_is_dropped(self):
        assert _parse_mcpdeal_line("MCPDEAL_RESPONDED|abc123") is None


class TestShimReportsTheAnswer:
    def test_accept_is_reported_before_the_flag_is_cleared(self):
        lua = handoff.build_deal_shim_install_lua((1,))
        accepted = lua.index('.. "|ACCEPTED")')
        send = lua.index("return origSWD(DealProposalAction.ACCEPTED, fromP, toP)")
        cleared = lua.index("__MCP_deal_proposal_id = nil", accepted)
        assert accepted < cleared < send

    def test_close_without_accept_is_reported_as_rejected(self):
        lua = handoff.build_deal_shim_install_lua((1,))
        wrapper = lua[lua.index("OnContinue = function()"):]
        assert wrapper.index('.. "|REJECTED")') < wrapper.index(
            "__MCP_deal_proposal_id = nil"
        )


class TestDrainAnswered:
    def test_accept_and_reject_are_kept_for_the_proposer(self):
        mb = DealMailbox()
        a = _propose(mb)
        b = _propose(mb)
        mb.accept(a)
        mb.reject(b)
        answered = mb.drain_answered(1)
        assert [(p.proposal_id, o) for p, o in answered] == [
            (a, "accepted"), (b, "rejected"),
        ]

    def test_returned_once(self):
        mb = DealMailbox()
        mb.accept(_propose(mb))
        assert len(mb.drain_answered(1)) == 1
        assert mb.drain_answered(1) == []

    def test_only_the_proposers_own(self):
        mb = DealMailbox()
        mb.accept(_propose(mb, from_player=1, to_player=0))
        mb.reject(_propose(mb, from_player=0, to_player=1))
        assert len(mb.drain_answered(0)) == 1
        assert len(mb.drain_answered(1)) == 1

    def test_expired_proposal_is_not_an_answer(self):
        mb = DealMailbox()
        mb.expire(_propose(mb))
        assert mb.drain_answered(1) == []

    def test_unknown_id_records_nothing(self):
        mb = DealMailbox()
        assert mb.accept("nope") is None
        assert mb.drain_answered(1) == []


class TestHandleDealResponse:
    def test_accepted(self):
        mb = DealMailbox()
        pid = _propose(mb)
        server._handle_deal_response(mb, {"proposal_id": pid, "response": "ACCEPTED"})
        assert mb.pending_count == 0
        assert server._drain_deal_answers(mb, 1) == [
            f"P0 accepted your trade proposal {pid}; the deal is in effect."
        ]

    def test_rejected_describes_the_deal_from_the_proposers_side(self):
        mb = DealMailbox()
        pid = _propose(mb)
        server._handle_deal_response(mb, {"proposal_id": pid, "response": "REJECTED"})
        assert server._drain_deal_answers(mb, 1) == [
            f"P0 declined your trade proposal {pid} "
            "(you give 50 Gold; you get 20 RESOURCE_IRON)."
        ]

    def test_invalid_describes_the_deal_and_gives_the_reason(self):
        mb = DealMailbox()
        pid = _propose(mb)
        mb.invalidate(pid, "20 RESOURCE_IRON from P0 is not valid now")
        assert server._drain_deal_answers(mb, 1) == [
            f"Your trade proposal {pid} to P0 "
            "(you give 50 Gold; you get 20 RESOURCE_IRON) could not go through "
            "and was cancelled: 20 RESOURCE_IRON from P0 is not valid now."
        ]

    def test_unknown_proposal_no_crash(self):
        mb = DealMailbox()
        server._handle_deal_response(mb, {"proposal_id": "nope", "response": "ACCEPTED"})
        assert server._drain_deal_answers(mb, 1) == []

    def test_second_response_is_ignored(self):
        """The accept clears the review; a later close must not flip it."""
        mb = DealMailbox()
        pid = _propose(mb)
        server._handle_deal_response(mb, {"proposal_id": pid, "response": "ACCEPTED"})
        server._handle_deal_response(mb, {"proposal_id": pid, "response": "REJECTED"})
        assert len(server._drain_deal_answers(mb, 1)) == 1


class TestReportDealAnswersToHuman:
    def test_chat_line_per_answer(self, monkeypatch):
        async def _get_roster(conn, player_ids):
            return {1: ("Maya", "Lady Six Sky", True)}

        pushed: list[tuple[int, int, str]] = []

        async def _push(conn, from_pid, to_pid, text):
            pushed.append((from_pid, to_pid, text))

        monkeypatch.setattr(handoff, "get_roster", _get_roster)
        monkeypatch.setattr(server, "_push_chat", _push)

        mb = DealMailbox()
        mb.accept(_propose(mb, from_player=0, to_player=1))
        mb.reject(_propose(mb, from_player=0, to_player=1))
        cfg = HandoffConfig(human_id=0, agent_ids=(1,))

        asyncio.run(server._report_deal_answers_to_human(None, mb, cfg))

        assert pushed == [
            (1, 0, "Lady Six Sky accepted your trade proposal — the deal is in effect."),
            (1, 0, "Lady Six Sky declined your trade proposal."),
        ]
        assert mb.drain_answered(0) == []
