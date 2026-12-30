"""Server-side deal mailbox — intercepts trades with managed civs.

Under the human-vs-agent handoff, deals with a managed civ are auto-resolved
by the built-in AI because the whole AI response happens inside a single C++
call (``DealManager.SendWorkingDeal``).  There is no Lua-visible moment between
"proposed" and "AI decided", so the deal must simply never be sent.

The mailbox holds proposals that are waiting for the target's response.  Both
directions (agent→managed, human→managed) write to the same mailbox; agents
read pending proposals through ``get_pending_trades``, and the human is alerted
via in-game notifications on their turn.

No mod is required — every hook point is a writable global in an addressable
Lua state.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field

log = logging.getLogger(__name__)


@dataclass
class SerializedDealItem:
    """One item in a deal proposal, as read from the engine's working deal."""

    item_type: str  # "GOLD", "RESOURCE", "AGREEMENT", "FAVOR", "CITY", "GREAT_WORK"
    from_player_id: int  # who provides this item
    amount: int
    duration: int  # 0 = lump sum, >0 = per-turn
    # The engine's value for the item: resource index, city ID, great work
    # index, war target, alliance type hash. None when the item has none. Do
    # not test its sign: most alliance hashes are negative.
    value_type: int | None = None
    # Agreement subtype. Two encodings coexist:
    #  - agent-constructed items carry the DealAgreementTypes enum NAME
    #    (e.g. "OPEN_BORDERS", "MAKE_PEACE", "ALLIANCE"); rendered in Lua as
    #    DealAgreementTypes.<name>.
    #  - human-constructed items (read off the engine via item:GetSubType())
    #    carry the enum's integer value; rendered bare.
    subtype: int | str = -1
    name: str = ""  # resource type string for agent-constructed RESOURCE items
    alliance_type: str = ""  # e.g. "MILITARY" for agent-constructed ALLIANCE items
    # The WarType parameter of a war agreement (THIRD_PARTY_WAR), from the
    # engine's option entry; -1 when the item has none.
    war_type: int = -1
    # Agent-readable label resolved by the deal shim at serialization time
    # (enum names + GameInfo are only available in the game's Lua states):
    # e.g. "Peace Treaty", "Joint War vs Rome (30 turns)", "Research Alliance".
    # Display-only — the executor reads the raw fields above.
    label: str = ""

    @classmethod
    def from_params(cls, item: dict, from_player_id: int) -> SerializedDealItem:
        """The item for one deal-item dict the server built from an agent's
        flat params (``server._parse_trade_params``)."""
        return cls(
            item_type=item["type"],
            from_player_id=from_player_id,
            amount=item.get("amount", 0),
            duration=item.get("duration", 0),
            value_type=item.get("value_type"),
            subtype=item.get("subtype", -1),
            name=item.get("name", ""),
            alliance_type=item.get("alliance_type", ""),
            war_type=item.get("war_type", -1),
            label=item.get("label", ""),
        )

    @property
    def is_gold_lump(self) -> bool:
        return self.item_type == "GOLD" and self.duration == 0

    @property
    def is_gold_per_turn(self) -> bool:
        return self.item_type == "GOLD" and self.duration > 0


@dataclass
class PendingProposal:
    """A deal waiting for the target's response."""

    proposal_id: str = ""
    from_player: int = -1
    to_player: int = -1
    items_from_proposer: list[SerializedDealItem] = field(default_factory=list)
    items_from_target: list[SerializedDealItem] = field(default_factory=list)
    turn_proposed: int = 0
    # Where the proposal came from — determines the delivery path.
    proposed_by: str = ""  # "agent" or "human"
    # Why the deal could not go through when it was accepted or shown (set by
    # DealMailbox.invalidate), e.g. a resource the giver no longer has.
    invalid_reason: str = ""

    @property
    def key(self) -> tuple[int, int]:
        return (self.from_player, self.to_player)


class DealMailbox:
    """Pending proposals keyed by ``(from_player, to_player)``.

    Lives on the shared :class:`AppContext` alongside :class:`SeatRegistry` —
    not on a per-seat ``GameState``, because proposals span seats (an agent
    proposes to the human, the human answers on their own turn).
    """

    def __init__(self) -> None:
        self._pending: dict[str, PendingProposal] = {}  # proposal_id -> proposal
        # Proposals whose deal is being executed right now (begin_execution).
        # They are neither pending nor answered until the execution ends.
        self._executing: dict[str, PendingProposal] = {}
        # Answered proposals the proposer has not been told about yet, as
        # (proposal, "accepted" | "rejected" | "invalid"). Read once with
        # drain_answered.
        self._answered: list[tuple[PendingProposal, str]] = []

    # ------------------------------------------------------------------
    # Proposal lifecycle
    # ------------------------------------------------------------------

    def propose(self, proposal: PendingProposal) -> str:
        """File a proposal. Returns the proposal id."""
        if not proposal.proposal_id:
            proposal.proposal_id = uuid.uuid4().hex[:12]
        self._pending[proposal.proposal_id] = proposal
        log.info(
            "Mailbox: P%d→P%d proposal %s (%d+%d items)",
            proposal.from_player,
            proposal.to_player,
            proposal.proposal_id,
            len(proposal.items_from_proposer),
            len(proposal.items_from_target),
        )
        return proposal.proposal_id

    def get(self, proposal_id: str) -> PendingProposal | None:
        return self._pending.get(proposal_id)

    def begin_execution(self, proposal_id: str) -> PendingProposal | None:
        """Take a pending proposal out of the mailbox to execute its deal.

        Returns None when the proposal is no longer pending, which is how a
        second, concurrent accept of the same proposal finds out that it must
        not execute the deal again.  Follow with :meth:`accept` once the deal
        is done, or :meth:`abort_execution` if it failed.
        """
        p = self._pending.pop(proposal_id, None)
        if p:
            self._executing[proposal_id] = p
        return p

    def abort_execution(self, proposal_id: str) -> PendingProposal | None:
        """Put a proposal back as pending after its execution failed."""
        p = self._executing.pop(proposal_id, None)
        if p:
            self._pending[proposal_id] = p
        return p

    def accept(self, proposal_id: str) -> PendingProposal | None:
        """Mark a proposal accepted and return it.

        Works on a pending proposal and on one taken with
        :meth:`begin_execution`.
        """
        p = self._executing.pop(proposal_id, None) or self._pending.pop(
            proposal_id, None
        )
        if p:
            self._answered.append((p, "accepted"))
            log.info(
                "Mailbox: P%d accepted proposal %s from P%d",
                p.to_player,
                proposal_id,
                p.from_player,
            )
        return p

    def reject(self, proposal_id: str) -> PendingProposal | None:
        """Mark a proposal rejected."""
        p = self._pending.pop(proposal_id, None)
        if p:
            self._answered.append((p, "rejected"))
            log.info(
                "Mailbox: P%d rejected proposal %s from P%d",
                p.to_player,
                proposal_id,
                p.from_player,
            )
        return p

    def invalidate(self, proposal_id: str, reason: str) -> PendingProposal | None:
        """Close a proposal whose deal the game would no longer accept.

        Works on a pending proposal and on one taken with
        :meth:`begin_execution`. The proposer is told, with *reason*, through
        :meth:`drain_answered` (outcome ``"invalid"``).
        """
        p = self._executing.pop(proposal_id, None) or self._pending.pop(
            proposal_id, None
        )
        if p:
            p.invalid_reason = reason
            self._answered.append((p, "invalid"))
            log.info(
                "Mailbox: proposal %s from P%d to P%d is no longer valid: %s",
                proposal_id,
                p.from_player,
                p.to_player,
                reason,
            )
        return p

    def drain_answered(self, player_id: int) -> list[tuple[PendingProposal, str]]:
        """Proposals *player_id* sent that have been answered since the last
        call, each with ``"accepted"``, ``"rejected"`` or ``"invalid"`` (the
        deal could no longer go through: see ``invalid_reason``). An accepted
        deal has already been executed. Each outcome is returned once."""
        mine = [a for a in self._answered if a[0].from_player == player_id]
        self._answered = [a for a in self._answered if a[0].from_player != player_id]
        return mine

    def expire(self, proposal_id: str) -> PendingProposal | None:
        """Remove a stale proposal (e.g. target civ eliminated)."""
        return self._pending.pop(proposal_id, None)

    def clear(self) -> None:
        """Drop every proposal and every unreported answer.

        For a save load: the loaded game may be from before a proposal was
        made or answered, so accepting one, or reporting its answer, would
        act on something that did not happen in that game.
        """
        dropped = len(self._pending) + len(self._executing) + len(self._answered)
        if dropped:
            log.info("Mailbox: cleared (%d proposals and answers dropped)", dropped)
        self._pending.clear()
        self._executing.clear()
        self._answered.clear()

    # ------------------------------------------------------------------
    # Queries
    # ------------------------------------------------------------------

    def get_pending_for(self, player_id: int) -> list[PendingProposal]:
        """All proposals where *player_id* is the target."""
        return [p for p in self._pending.values() if p.to_player == player_id]

    def get_sent_by(self, player_id: int) -> list[PendingProposal]:
        """All proposals *player_id* has sent that are still waiting."""
        return [p for p in self._pending.values() if p.from_player == player_id]

    def get_between(
        self, from_player: int, to_player: int
    ) -> list[PendingProposal]:
        """Proposals from one specific player to another."""
        return [
            p
            for p in self._pending.values()
            if p.from_player == from_player and p.to_player == to_player
        ]

    def has_pending(self, from_player: int, to_player: int) -> bool:
        return any(
            p.from_player == from_player and p.to_player == to_player
            for p in self._pending.values()
        )

    @property
    def pending_count(self) -> int:
        return len(self._pending)

    def all_pending(self) -> list[PendingProposal]:
        return list(self._pending.values())
