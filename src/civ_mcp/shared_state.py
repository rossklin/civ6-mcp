"""What the seats of one game share."""

from __future__ import annotations

from dataclasses import dataclass, field

from civ_mcp.deal_mailbox import DealMailbox
from civ_mcp.diplo_mailbox import DiploMailbox
from civ_mcp.handoff import HandoffConfig
from civ_mcp.message_mailbox import MessageMailbox


@dataclass
class SharedState:
    """Who plays which civ, and the mailboxes between the managed players.

    There is one, made with the server's AppContext. Every seat's GameState
    holds it, because a proposal or a message spans two seats.
    """

    config: HandoffConfig
    # Trades with managed civs, which the built-in AI would otherwise answer.
    deals: DealMailbox = field(default_factory=DealMailbox)
    # Same idea for friendship, delegation and embassy (diplo_mailbox.py).
    diplo: DiploMailbox = field(default_factory=DiploMailbox)
    # Chat between managed players (docs/managed-player-messaging.md).
    messages: MessageMailbox = field(default_factory=MessageMailbox)
