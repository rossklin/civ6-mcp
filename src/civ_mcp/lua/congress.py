"""World Congress domain — Lua builders and parsers.

How a session runs (live-verified 2026-12-05, see "World Congress" in
docs/engine-and-project-notes.md): the resolutions do not exist until the
session opens, which happens after the last managed player has ended its turn
and the built-in AI players have moved. The engine then re-activates the same
turn for the local player and waits for its votes; everyone else is voted for
by the built-in AI. Only one player can really vote, so the handoff makes the
human the local player by then (handoff_return_to_human.lua) and the agents
only read the outcome. The vote and submit builders remain as the fallback for a session
that opens for an agent seat anyway.
"""

from __future__ import annotations

import logging
import re

from civ_mcp.lua._helpers import SENTINEL, load_lua_template
from civ_mcp.lua.effects import clean_game_text
from civ_mcp.lua.models import (
    CongressProposal,
    CongressResolution,
    CongressVote,
    WorldCongressStatus,
)

log = logging.getLogger(__name__)


# In resolution text an icon stands in front of the term it illustrates
# ("[ICON_TradeRoute] Trade Routes", "[ICON_GreatPerson] Great People"), so
# the icon is dropped; turning it into a word would only repeat the term.
_ICON_TAG_RE = re.compile(r"\[ICON_[^\]]*\]\s*", re.IGNORECASE)


def _clean_effect(text: str) -> str:
    """Resolution effect text without icon, colour and newline markup."""
    return clean_game_text(_ICON_TAG_RE.sub("", text))


def _seat_expr(seat_player: int | None) -> str:
    """Lua expression for the seat's player id (the local player if unseated)."""
    return "Game.GetLocalPlayer()" if seat_player is None else str(int(seat_player))


def build_world_congress_query() -> str:
    """Status, resolutions and last-session votes (InGame context)."""
    return load_lua_template("congress_status.lua").replace(
        "__MCP_SENTINEL_TAG__", SENTINEL
    )


def parse_world_congress_response(lines: list[str]) -> WorldCongressStatus:
    """Parse WC_STATUS / WC_RES / WC_VOTE / WC_PROP lines."""
    status = WorldCongressStatus(
        is_in_session=False,
        turns_until_next=-1,
        favor=0,
        max_votes=5,
        favor_costs=[],
        resolutions=[],
        proposals=[],
    )
    votes: list[tuple[str, CongressVote]] = []
    for line in lines:
        if line.startswith("WC_STATUS|"):
            parts = line.split("|")
            status.is_in_session = parts[1] == "true"
            status.turns_until_next = int(parts[2])
            status.favor = int(parts[3])
            status.max_votes = int(parts[4])
            if len(parts) > 5 and parts[5]:
                status.favor_costs = [int(x) for x in parts[5].split(",")]
            if len(parts) > 6:
                status.first_session_era = parts[6].strip()
        elif line.startswith("WC_RES|"):
            parts = line.split("|")
            targets = parts[10].split("~") if len(parts) > 10 and parts[10] else []
            status.resolutions.append(
                CongressResolution(
                    resolution_type=parts[2],
                    resolution_hash=int(parts[1]),
                    name=parts[3],
                    target_kind=parts[4],
                    effect_a=_clean_effect(parts[5]),
                    effect_b=_clean_effect(parts[6]),
                    possible_targets=targets,
                    is_passed=parts[7] == "1",
                    winner=int(parts[8]),
                    chosen_thing=parts[9],
                )
            )
        elif line.startswith("WC_VOTE|"):
            parts = line.split("|")
            if len(parts) < 7:
                log.warning("Malformed World Congress vote line: %s", line)
                continue
            try:
                vote = CongressVote(
                    player_id=int(parts[2]),
                    player_name=parts[3],
                    option_label=parts[4],
                    votes=int(parts[5]),
                    target=parts[6],
                )
            except ValueError:
                log.warning("Malformed World Congress vote line: %s", line)
                continue
            votes.append((parts[1], vote))
        elif line.startswith("WC_PROP|"):
            parts = line.split("|")
            status.proposals.append(
                CongressProposal(
                    sender_id=int(parts[1]),
                    sender_name=parts[2],
                    target_id=int(parts[3]),
                    target_name=parts[4],
                    proposal_type=int(parts[5]),
                    description=parts[6] if len(parts) > 6 else "",
                )
            )
        elif line.startswith(("WARN:", "ERR:")):
            log.warning("World Congress query reported: %s", line)
    by_type = {r.resolution_type: r for r in status.resolutions}
    for res_type, vote in votes:
        res = by_type.get(res_type)
        if res is None:
            log.warning(
                "World Congress vote for a resolution that is not listed: %s",
                res_type,
            )
            continue
        res.votes.append(vote)
    return status


def build_congress_vote(
    resolution_hash: int, option: int, target_index: int, num_votes: int
) -> str:
    """Vote on a World Congress resolution (InGame context).

    option: 1=A, 2=B
    target_index: 0-based index into the resolution's target list
    num_votes: how many votes to cast on the chosen option
    """
    return (
        load_lua_template("congress_vote.lua")
        .replace("__MCP_SENTINEL_TAG__", SENTINEL)
        .replace("__MCP_RESOLUTION_HASH__", str(int(resolution_hash)))
        .replace("__MCP_OPTION__", str(int(option)))
        .replace("__MCP_TARGET_INDEX__", str(int(target_index)))
        .replace("__MCP_NUM_VOTES__", str(int(num_votes)))
    )


def build_congress_submit() -> str:
    """Submit the votes and resume turn processing (InGame context)."""
    return load_lua_template("congress_submit.lua").replace(
        "__MCP_SENTINEL_TAG__", SENTINEL
    )


def build_congress_session_check(seat_player: int | None) -> str:
    """Is a session open and waiting for this seat? (InGame context)

    Run it with ``perspective=False``.
    """
    return (
        load_lua_template("congress_session_check.lua")
        .replace("__MCP_SENTINEL_TAG__", SENTINEL)
        .replace("__MCP_SEAT__", _seat_expr(seat_player))
    )


def parse_congress_session_check(lines: list[str]) -> bool:
    """True when build_congress_session_check reported an open session."""
    for line in lines:
        if line.startswith("ERR|"):
            log.warning("World Congress session check reported a Lua error: %s", line)
    return any(line.strip() == "WC_SESSION|true" for line in lines)


def build_seat_turn_active(seat_player: int | None, turn_before: int | None) -> str:
    """Is the seat's turn active again in the same game turn? (GameCore context)

    Run it with ``perspective=False``.
    """
    turn = "Game.GetCurrentGameTurn()" if turn_before is None else str(int(turn_before))
    return (
        load_lua_template("seat_turn_active.lua")
        .replace("__MCP_SENTINEL_TAG__", SENTINEL)
        .replace("__MCP_SEAT__", _seat_expr(seat_player))
        .replace("__MCP_TURN_BEFORE__", turn)
    )


def parse_seat_turn_active(lines: list[str]) -> bool:
    """True when build_seat_turn_active reported a re-activated turn."""
    for line in lines:
        if line.startswith("ERR|"):
            log.warning("Seat turn check reported a Lua error: %s", line)
    return any(line.strip() == "SEAT_TURN|true" for line in lines)
