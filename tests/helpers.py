"""What several test modules need."""

from civ_mcp.game_state import GameState
from civ_mcp.handoff import HandoffConfig
from civ_mcp.shared_state import SharedState


def make_game(conn, player_id=1, human_id=0, agent_ids=(1,)) -> GameState:
    """A seat's GameState on a fake connection, with empty mailboxes."""
    return GameState(
        conn, player_id, SharedState(HandoffConfig(human_id, tuple(agent_ids)))
    )
