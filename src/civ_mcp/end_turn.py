"""End-turn state machine — blocker resolution, turn advancement.

What changed during the turn rollover is not reported here: the change
tracker (change_tracker.py) reports it on the seat's first read of its next
turn.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

from civ_mcp import handoff, lua as lq
from civ_mcp.connection import LuaError
from civ_mcp.crash_dialogs import detect_crash_dialogs
from civ_mcp.diplo_session import close_leader_screen

if TYPE_CHECKING:
    from civ_mcp.game_state import GameState
    from civ_mcp.seats import Seat

log = logging.getLogger(__name__)


async def _seat_released(gs: GameState, seat: Seat) -> bool:
    """True when the seat's civ no longer holds the local-player slot.

    Under the human-vs-agent handoff the turn counter does not move when an
    agent ends its turn — play passes to the next civ in the same round.  The
    signal that the agent's turn is genuinely over is losing the human slot.
    """
    try:
        ownership = await handoff.get_ownership(gs.conn)
    except Exception:
        log.debug("Seat-release probe failed", exc_info=True)
        return False
    return (
        ownership.local_player is not None and ownership.local_player != seat.player_id
    )


async def _poll_advanced(
    gs: GameState, turn_before: int | None, seat: Seat
) -> tuple[int | None, bool]:
    """One advancement probe. Returns ``(turn_now, advanced)``.

    "Advanced" means the game turn incremented, or the seat handed the human
    slot on to the next player.
    """
    turn_now = await _get_turn_number(gs)
    if turn_now is not None and turn_before is not None and turn_now > turn_before:
        return turn_now, True
    if await _seat_released(gs, seat):
        return turn_now, True
    return turn_now, False


# ---------------------------------------------------------------------------
# World Congress
#
# Agents do not vote.  The session opens after the last managed player has
# ended its turn and the built-in AI players have moved; the engine then
# re-activates the same turn for the local player and waits for its votes,
# while every other player is voted for by the built-in AI (live-verified
# 2026-12-05, see "World Congress" in docs/engine-and-project-notes.md).  Only
# one player can really vote, and that player is the human: the handoff gives
# the local-player slot back to the human as soon as the first built-in AI
# player starts its turn (lua/handoff_return_to_human.lua), so the session
# opens for the human.  The agents get the built-in AI's votes and read the
# outcome in the game state and in the change report of their next turn.
#
# If a session opens for an agent seat all the same, end_turn casts one free
# vote for option A on each resolution and submits, so the game cannot stall.
# ---------------------------------------------------------------------------

# How often a session that is still open after a submit is submitted again
# (a further stage of the same session) before it is reported as stuck.
_MAX_CONGRESS_SUBMITS = 3


async def _note_congress_due(gs: GameState, turn: int | None) -> None:
    """Remember that a session is held at the end of this turn.

    Called right before the end-turn request is sent, so that the seat's next
    change report can say what the session decided (congress_outcome_notes).
    """
    try:
        status = await gs.get_world_congress()
    except Exception:
        log.warning("World Congress read before end turn failed", exc_info=True)
        return
    if status.session_due_this_turn:
        gs._congress_due_turn = turn
        log.info("World Congress session due at the end of turn %s", turn)


async def _congress_session_open(gs: GameState, seat: Seat) -> bool:
    """True when a session is open and waiting for this seat (InGame query).

    Only call this while the game is idle on this seat: InGame queries during
    AI turn processing can stall the AI.
    """
    try:
        lines = await gs.conn.execute_write(
            lq.build_congress_session_check(seat.player_id),
            perspective=False,
        )
    except Exception:
        log.warning("World Congress session check failed", exc_info=True)
        return False
    return lq.parse_congress_session_check(lines)


async def _seat_turn_reactivated(
    gs: GameState, seat: Seat, turn_before: int | None
) -> bool:
    """True when the seat's turn is active again in the same game turn.

    A GameCore query, so it is safe while other players are processing.  It
    is the cue for looking into the end-turn request from InGame
    (_poll_or_recover).
    """
    try:
        lines = await gs.conn.execute_read(
            lq.build_seat_turn_active(seat.player_id, turn_before),
            perspective=False,
        )
    except Exception:
        log.warning("Seat turn re-activation check failed", exc_info=True)
        return False
    return lq.parse_seat_turn_active(lines)


async def _cast_default_votes(gs: GameState) -> None:
    """Cast one free vote for option A on the first target of each resolution.

    The game's own screen does not let a player submit without a choice on
    every resolution, so nothing is left blank here either.  What was cast is
    noted for the seat's next change report.
    """
    try:
        status = await gs.get_world_congress()
    except Exception:
        log.warning("World Congress read before submit failed", exc_info=True)
        return
    for res in status.resolutions:
        target = res.possible_targets[0].partition(":")[2] if res.possible_targets else ""
        try:
            result = await gs._vote_world_congress(res.resolution_hash, 1, 0, 1)
        except Exception:
            log.warning(
                "Default World Congress vote on %s failed", res.name, exc_info=True
            )
            continue
        log.info("Default World Congress vote on %s: %s", res.name, result)
        if result.startswith("Error"):
            gs._change_notes.append(
                f"World Congress: the session opened for your civ, and the "
                f"automatic vote on {res.name} failed ({result})."
            )
        else:
            gs._change_notes.append(
                f"World Congress: the session opened for your civ, so one free "
                f"vote was cast automatically on {res.name} for option A"
                + (f" on {target}." if target else ".")
            )


async def _auto_resolve_congress(gs: GameState, turn: int | None) -> str | None:
    """Close a session that opened for an agent seat: default votes, submit.

    This is the fallback for when the handover to the human did not happen.
    Returns a message for the agent when the session cannot be closed, or
    None when the submit was sent and end_turn should go on waiting.
    """
    if gs._wc_auto_turn != turn:
        gs._wc_auto_turn = turn
        gs._wc_auto_submits = 0
    if gs._wc_auto_submits >= _MAX_CONGRESS_SUBMITS:
        log.warning(
            "World Congress still in session after %d submits", gs._wc_auto_submits
        )
        gs._pending_end_turn = False
        gs._pending_end_turn_from = None
        return (
            "The World Congress is in session for your civ and did not close "
            f"after {gs._wc_auto_submits} automatic submits. Ask the human to "
            "look at the World Congress screen."
        )
    if gs._wc_auto_submits == 0:
        log.warning(
            "World Congress session opened for an agent seat on turn %s — the "
            "handover to the human did not happen; casting default votes",
            turn,
        )
        await _cast_default_votes(gs)
    else:
        log.warning(
            "World Congress still in session after a submit — submitting again "
            "(a further stage of the session; its votes are left to the game)"
        )
    result = await gs._submit_congress()
    gs._wc_auto_submits += 1
    if result.startswith("Error"):
        log.warning("World Congress submit refused: %s", result)
        gs._pending_end_turn = False
        gs._pending_end_turn_from = None
        return (
            f"The World Congress session could not be closed: {result}. "
            "Call end_turn() again."
        )
    log.info("World Congress session submitted (%d)", gs._wc_auto_submits)
    return None


async def _congress_interrupt(
    gs: GameState, seat: Seat, turn_before: int | None
) -> tuple[bool, str | None]:
    """Deal with a session that opened for this seat while end_turn waited.

    Returns ``(open, message)``.  ``open`` is False when no session is waiting
    for this seat.  Otherwise the session was submitted and ``message`` is
    None, or it could not be and ``message`` is what to return to the agent.
    """
    if not await _congress_session_open(gs, seat):
        return False, None
    return True, await _auto_resolve_congress(gs, turn_before)


async def congress_outcome_notes(gs: GameState) -> list[str]:
    """Report lines for a session held since this seat ended its turn.

    Read by the change tracker on every read; costs nothing unless a session
    was due (``_note_congress_due``).
    """
    if gs._congress_due_turn is None:
        return []
    try:
        status = await gs.get_world_congress()
    except Exception:
        log.warning("World Congress read for the change report failed", exc_info=True)
        return []
    if status.is_in_session or status.turns_until_next == 0:
        # Not held yet (the turn did not advance); report it next time.
        return []
    gs._congress_due_turn = None
    notes = [
        "World Congress: the session was held. The built-in AI voted for your "
        "civ; every player's votes are in the World Congress section."
    ]
    for res in status.resolutions:
        outcome = "A" if res.winner == 0 else "B" if res.winner == 1 else "?"
        effect = (
            res.effect_a if res.winner == 0 else res.effect_b if res.winner == 1 else ""
        )
        chosen = f" ({res.chosen_thing})" if res.chosen_thing else ""
        notes.append(
            f"World Congress: {res.name} passed as option {outcome}{chosen}: {effect}"
        )
    return notes


async def clear_diplomacy(gs: GameState) -> None:
    """Diplomacy housekeeping at the start of a turn (wait_for_turn) and at
    the end of a command batch: the same clean-up as in end_turn.

    Both can find a diplomacy session open that nothing of ours started
    (live-verified, see docs/engine-and-project-notes.md):

    - At the start of a turn, the seat's built-in AI may just have sent a
      statement to another civ. The seat is local by then, so the leader
      screen opens from the sender's side, with no text and no way to close
      it by mouse.
    - A command that meets a civilization opens a first-meeting session, and
      a diplomatic action sent to that civ while it is open gets no answer.

    Never raises: a failure is logged and the caller carries on.
    """
    try:
        await _auto_clear_diplomacy(gs)
    except Exception:
        log.warning("Diplomacy auto-clear failed", exc_info=True)


async def _auto_clear_diplomacy(gs: GameState) -> bool:
    """Diplomacy housekeeping at the start of a turn, after every command
    batch and at every end_turn checkpoint: reject pending deals, close open
    sessions.

    Built-in-AI proposals and deals toward a managed agent are rare (the
    agent is only a valid target while it holds the local-player slot) and
    the agent has no interactive path for them — so they are resolved
    automatically and SILENTLY: surfacing them would invite the agent to
    hunt for a way to respond that does not exist.  What the agent should
    know reaches it by other ways: a war declaration or denouncement as the
    game's own notification, a meeting from the change tracker.

    Returns True when at least one deal or session was found (and
    resolved), so callers can distinguish "nothing to do" from "cleared a
    blocker".

    Ordering matters: a pending deal IS a session, and rejecting it via
    SendWorkingDeal is the clean decline — a bare CloseSession would leave
    the offer in limbo — so deals are always handled before the blanket
    session sweep.
    """
    # 1. Reject pending trade deals (also closes their sessions).
    any_resolved = False
    try:
        deals = await gs.get_pending_deals()
        for d in deals:
            any_resolved = True
            try:
                await gs.respond_to_deal(d.other_player_id, accept=False)
                log.info(
                    "Auto-declined pending deal from %s (%s)",
                    d.other_player_name,
                    d.other_leader_name,
                )
            except Exception:
                log.warning(
                    "Auto-decline of deal from P%d failed",
                    d.other_player_id,
                    exc_info=True,
                )
    except Exception:
        log.warning("Pending deal scan failed", exc_info=True)

    # 2. Close any remaining diplomacy sessions — silently.  (Whatever the
    # session carried — proposal, demand, peace offer — the agent cannot
    # interact with it; wars and denounces reach it as notifications.)
    try:
        sessions = await gs.get_diplomacy_sessions()
    except Exception:
        log.warning("Diplomacy session scan failed", exc_info=True)
        return any_resolved
    for s in sessions:
        try:
            await gs.conn.execute_write(
                lq.build_diplomacy_respond(s.other_player_id, "EXIT")
            )
        except Exception:
            log.warning(
                "Session EXIT with P%d failed", s.other_player_id, exc_info=True
            )
            continue
        log.info(
            "Auto-dismissed diplomacy session from %s (no agent "
            "interaction path)",
            s.other_civ_name,
        )
    if sessions:
        any_resolved = True
        # Its statement may have brought up the leader screen.
        await close_leader_screen(gs.conn)
    return any_resolved


async def _check_mid_turn_diplomacy(
    gs: GameState,
    lua: str,
    turn_before: int | None,
    seat: Seat,
) -> tuple[str | None, bool]:
    """Probe for AI diplomacy during end_turn polling and auto-resolve it.

    Returns ``(message, advanced)``.  ``message`` is None unless the turn
    failed to advance after resolution (the caller tells the agent to
    re-invoke end_turn).  Proposals/deals are never surfaced to the agent —
    only auto-resolved.
    """
    try:
        resolved = await _auto_clear_diplomacy(gs)
        if not resolved:
            return None, False

        # The engine resumes AI processing once the blocking session clears;
        # the original ACTION_ENDTURN is still in flight — do NOT re-send it
        # or turns will skip.  Poll for advancement.
        advanced = False
        for _ in range(10):
            await asyncio.sleep(2.0)
            _, advanced = await _poll_advanced(gs, turn_before, seat)
            if advanced:
                break
        if advanced:
            return None, True
        # Original ACTION_ENDTURN was consumed — next call must re-send
        gs._pending_end_turn = False
        gs._pending_end_turn_from = None
        return (
            "Diplomacy was auto-resolved but the turn did not advance — "
            "call end_turn again."
        ), False
    except Exception:
        log.warning("Mid-turn diplomacy check failed", exc_info=True)
        return None, False


async def _get_turn_number(gs: GameState) -> int | None:
    """Read the current game turn number."""
    try:
        lines = await gs.conn.execute_read(
            'print(Game.GetCurrentGameTurn()); print("---END---")'
        )
        if lines:
            return int(lines[0])
    except (LuaError, ValueError, IndexError):
        pass
    return None


# Start of the message returned when blockers stop the turn ending.  server.py
# checks for it to tell a refusal from an ended turn.
BLOCKERS_PREFIX = "Turn NOT ended"


_UNITS_BLOCKER = "ENDTURN_BLOCKING_UNITS"


def _format_blockers(
    blockers: list[tuple[str, str]],
    can_force: bool,
    ready_units: list[str] | None = None,
    appeared_on_request: bool = False,
) -> str:
    """The message returned to the agent when blockers stop the turn ending.

    ``ready_units`` are the lines of the units that need orders, listed under
    the units blocker. ``appeared_on_request`` says the blockers came up
    while the engine processed the end-turn request.
    """
    lines_out: list[str] = [f"{BLOCKERS_PREFIX} — these blockers are unresolved:"]
    for bt, bm in blockers:
        hint = lq.BLOCKING_TOOL_MAP.get(bt, "Resolve the blocking notification")
        display = bt.replace("ENDTURN_BLOCKING_", "").replace("_", " ").title()
        line = f"  - {display}"
        if bm:
            line += f" ({bm})"
        line += f"  ->  {hint}"
        lines_out.append(line)
        if bt == _UNITS_BLOCKER and ready_units is not None:
            if ready_units:
                lines_out.append("    Units that need orders:")
                lines_out.extend(f"      {u}" for u in ready_units)
            else:
                lines_out.append(
                    "    The game reports this blocker, but no unit is ready "
                    "to move."
                )
    if appeared_on_request:
        lines_out.append(
            "These blockers appeared while the game carried out the end of the "
            "turn: queued moves and automated orders run then, and a unit that "
            "reaches its destination with moves left, or whose order is "
            "interrupted, needs orders again."
        )
    if can_force:
        lines_out.append(
            "Resolve them and call end_turn() again, or call "
            "end_turn(force=true) to end the turn anyway and leave them undone."
        )
    else:
        lines_out.append(
            "The game does not allow the turn to end until these are "
            "resolved, even with force. Resolve them and call end_turn() again."
        )
    return "\n".join(lines_out)


async def _blockers_message(
    gs: GameState,
    blockers: list[tuple[str, str]],
    can_force: bool,
    appeared_on_request: bool = False,
) -> str:
    """``_format_blockers``, with the units that need orders read from the
    game when the units blocker is among ``blockers`` (InGame read)."""
    ready_units: list[str] | None = None
    if any(bt == _UNITS_BLOCKER for bt, _ in blockers):
        try:
            lines = await gs.conn.execute_write(lq.build_ready_units_query())
            ready_units = [l[5:] for l in lines if l.startswith("UNIT|")]
            if not ready_units:
                log.warning(
                    "Units end-turn blocker with no unit ready to move: %s",
                    lines,
                )
        except Exception:
            log.warning("Ready units query failed", exc_info=True)
    return _format_blockers(
        blockers,
        can_force=can_force,
        ready_units=ready_units,
        appeared_on_request=appeared_on_request,
    )


async def _probe_end_turn(
    gs: GameState,
    seat: Seat,
    turn_before: int | None,
    resend: bool,
    resend_in_flight: bool = False,
) -> tuple[str, int | None]:
    """One InGame probe of the end-turn request. Returns ``(state, turn)``.

    See end_turn_probe.lua for the states.  A failed probe is logged and
    reported as UNKNOWN so the caller can fall back to the GameCore poll.
    """
    try:
        lines = await gs.conn.execute_write(
            lq.build_end_turn_probe(
                seat.player_id, turn_before, resend, resend_in_flight
            ),
            perspective=False,
        )
    except Exception:
        log.warning("End-turn probe failed", exc_info=True)
        return "UNKNOWN", None
    for line in lines:
        if line.startswith("ERR|"):
            log.warning("End-turn probe reported a Lua error: %s", line)
    return lq.parse_end_turn_probe(lines)


# How often the end-turn request is probed from InGame.  Probing goes on while
# the seat's own turn is active and stops as soon as the turn is seen to have
# ended, because InGame queries during AI turn processing can stall the AI.
_PROBE_INTERVAL_SECONDS = 0.25
# Upper bound on one round of probing (about a minute).
_PROBE_LIMIT = 240
# A request that stays in flight is looked into every so many probes (1.5 s):
# an open popup may be holding the engine.
_IN_FLIGHT_CHECK_PROBES = 6
# With no popup left to close, it is re-sent after so many probes (4.5 s).
_IN_FLIGHT_RESEND_PROBES = 18
# When InGame says the turn has ended but GameCore says it is active, popups
# are looked for in the same rhythm, and after so many probes (5 s) without one
# it is left to the long wait, which comes back here.
_HELD_LIMIT_PROBES = 20
# How many times one request is re-sent before the agent is told that the
# turn did not end.
_MAX_RESENDS = 3
# How many times popups are closed for one request.  Bounds the case of a
# popup that reports being closed but comes back every time.
_MAX_POPUP_ROUNDS = 5


@dataclass
class _RequestWatch:
    """What has been done so far to get one end-turn request through."""

    force: bool
    resends: int = 0
    popup_rounds: int = 0
    # Probes in a row that found the request in flight.
    in_flight_probes: int = 0


async def _close_popups(gs: GameState, watch: _RequestWatch) -> bool:
    """Close popups that may hold up the end-turn request (InGame).

    A popup that opens while the engine carries out the request, such as a
    natural wonder found by an auto-exploring unit, holds the engine's event
    processing until it is closed.  Returns True when something was closed.
    """
    if watch.popup_rounds >= _MAX_POPUP_ROUNDS:
        return False
    try:
        result = await gs.dismiss_popup()
    except Exception:
        log.warning("Closing popups during end turn failed", exc_info=True)
        return False
    if "Dismissed" not in result:
        return False
    watch.popup_rounds += 1
    log.info("Popup closed during the end-turn request: %s", result)
    if watch.popup_rounds >= _MAX_POPUP_ROUNDS:
        log.warning(
            "Popups were closed %d times during one end-turn request — "
            "leaving them open from now on",
            watch.popup_rounds,
        )
    return True


async def _new_blockers_message(gs: GameState) -> str | None:
    """The message for blockers that came up during the request, or None."""
    try:
        blockers = lq.parse_end_turn_blocking(
            await gs.conn.execute_write(lq.build_end_turn_blocking_query())
        )
    except Exception:
        log.warning("Blocker re-check during end turn failed", exc_info=True)
        return None
    if not blockers:
        return None
    log.info(
        "Blockers appeared during the end-turn request: %s — returning them "
        "to the agent",
        [bt for bt, _ in blockers],
    )
    return await _blockers_message(
        gs, blockers, can_force=True, appeared_on_request=True
    )


async def _settle_request(
    gs: GameState, seat: Seat, turn_before: int | None, watch: _RequestWatch
) -> tuple[str, int | None, str | None]:
    """Probe the end-turn request from InGame until it settles.

    Returns ``(state, turn, message)``.  ``message`` is what to return to the
    agent when the turn did not end, else None; ``state`` is then the last
    probe state: ADVANCED, ENDED, or UNKNOWN when the probe failed.

    The engine can accept an end-turn request and then take it back: the turn
    ends and is immediately re-activated for the same player (live-verified
    2026-11-29 with empty policy slots).  A popup that opens while the
    request is carried out does the same, and holds the event queue, so that
    InGame goes on reporting ENDED while GameCore shows the turn active
    (live-verified 2026-12-22 with a natural wonder).  Neither has to come
    with an end-turn blocker.  So as long as the seat's turn is active this
    looks for what is in the way, in order: a World Congress session, popups,
    new blockers (without force).  When there is nothing, the request is sent
    again.

    The re-send is made by the probe script itself, which checks in the same
    breath that the seat still holds the local-player slot, so it can never
    end another player's turn.

    Only call this while the seat's own turn may be active: it sends InGame
    queries.
    """
    ended_probes = 0
    last_state = None
    state: str = "UNKNOWN"
    turn: int | None = None

    def _not_ended(message: str) -> tuple[str, int | None, str]:
        # The next end_turn call has to send a request of its own.
        gs._pending_end_turn = False
        gs._pending_end_turn_from = None
        return state, turn, message

    for _ in range(_PROBE_LIMIT):
        await asyncio.sleep(_PROBE_INTERVAL_SECONDS)
        state, turn = await _probe_end_turn(gs, seat, turn_before, resend=False)
        if state != last_state:
            log.info("End-turn request of P%s: %s", seat.player_id, state)
            last_state = state

        if state == "ENDED":
            # A swallowed request also passes through "turn not active" for a
            # moment before the engine re-activates the turn, so one sighting
            # is not proof.
            watch.in_flight_probes = 0
            ended_probes += 1
            if ended_probes < 2:
                continue
            # Nor are two: while a popup holds the event queue, InGame does
            # not learn that the turn was re-activated and keeps answering
            # "ended".  GameCore knows (live-verified 2026-12-22).
            if not await _seat_turn_reactivated(gs, seat, turn_before):
                return state, turn, None
            if ended_probes == 2:
                log.info(
                    "The turn of P%s is active in GameCore but ended in InGame: "
                    "the game's event queue is held up",
                    seat.player_id,
                )
            if ended_probes % _IN_FLIGHT_CHECK_PROBES != 2:
                continue
        else:
            ended_probes = 0

        if state == "ENDED":
            pass  # held up, see above
        elif state == "IN_FLIGHT":
            watch.in_flight_probes += 1
            if watch.in_flight_probes % _IN_FLIGHT_CHECK_PROBES != 0:
                continue
        elif state == "SWALLOWED":
            watch.in_flight_probes = 0
        else:
            return state, turn, None  # ADVANCED, or UNKNOWN (probe failed)

        # The seat's turn is active and the request is stuck or gone.  The
        # game is idle on this seat, so InGame work is safe.
        wc_open, wc_msg = await _congress_interrupt(gs, seat, turn_before)
        if wc_msg is not None:
            return _not_ended(wc_msg)
        if wc_open:
            # Submitting the session re-sends the request.
            watch.in_flight_probes = ended_probes = 0
            continue

        if await _close_popups(gs, watch):
            # The engine now carries on with what the popup held up, which
            # can end the turn, re-activate it or bring up blockers: look again.
            watch.in_flight_probes = ended_probes = 0
            continue

        if state == "ENDED":
            # Held up, but not by a popup we know.  A re-send is no use before
            # InGame sees the turn as active again.
            if ended_probes < _HELD_LIMIT_PROBES:
                continue
            log.warning(
                "The game's event queue is held up during the end turn of P%s "
                "and no known popup is open",
                seat.player_id,
            )
            return state, turn, None

        in_flight = state == "IN_FLIGHT"
        if in_flight and watch.in_flight_probes < _IN_FLIGHT_RESEND_PROBES:
            continue

        if not watch.force:
            blockers_msg = await _new_blockers_message(gs)
            if blockers_msg is not None:
                return _not_ended(blockers_msg)

        if watch.resends >= _MAX_RESENDS:
            log.warning(
                "The turn of P%s did not end after %d re-sent requests "
                "(last state: %s)",
                seat.player_id,
                watch.resends,
                state,
            )
            return _not_ended(
                f"{BLOCKERS_PREFIX} — the end-turn request was sent "
                f"{watch.resends + 1} times and your turn is still active, "
                "but the game reports no blocker. Call get_turn_status(): if "
                "you are still on the clock, call end_turn() again. If this "
                "message comes back, tell the human."
            )

        state, turn = await _probe_end_turn(
            gs, seat, turn_before, resend=True, resend_in_flight=in_flight
        )
        if state == "RESENT":
            watch.resends += 1
            watch.in_flight_probes = 0
            last_state = state
            log.info(
                "End-turn request %s — re-sent ACTION_ENDTURN (%d of %d)",
                "stayed in flight" if in_flight else "was taken back by the engine",
                watch.resends,
                _MAX_RESENDS,
            )

    log.warning(
        "End-turn request of P%s did not settle within %d probes (last state: %s)",
        seat.player_id,
        _PROBE_LIMIT,
        state,
    )
    return state, turn, None


async def _poll_or_recover(
    gs: GameState, seat: Seat, turn_before: int | None, watch: _RequestWatch
) -> tuple[int | None, bool, str | None]:
    """One step of the wait after the turn has ended.

    Returns ``(turn_now, advanced, message)``.  Only GameCore is queried, as
    the other civs may be processing, unless GameCore shows the seat's own
    turn active: then the game is waiting for this seat and the request is
    looked into again (_settle_request).  ``message`` is what to return to
    the agent when that shows the turn did not end, else None.
    """
    turn_now, advanced = await _poll_advanced(gs, turn_before, seat)
    if advanced or not await _seat_turn_reactivated(gs, seat, turn_before):
        return turn_now, advanced, None
    log.warning(
        "P%s's turn is active while end_turn waits for it to pass on — "
        "checking the end-turn request",
        seat.player_id,
    )
    state, probe_turn, message = await _settle_request(gs, seat, turn_before, watch)
    if state == "ADVANCED":
        return probe_turn, True, message
    return turn_now, False, message


async def execute_end_turn(
    gs: GameState, seat: Seat, force: bool = False
) -> str:
    """End the seat's turn.

    Ending a seat's turn does not advance the game turn — it hands the
    local-player slot to the next civ — so advancement is detected by the
    seat losing the slot.

    Without ``force``, unresolved end-turn blockers are returned to the agent
    and the turn is not ended.  With ``force`` the turn is ended anyway as
    long as the game allows it.
    """

    # 0. Game-over check — don't try to advance a finished game
    gameover = await gs.check_game_over()
    if gameover is not None:
        gs._pending_end_turn = False
        gs._pending_end_turn_from = None
        gs._last_game_over = gameover
        vtype = gameover.victory_type.replace("VICTORY_", "").replace("_", " ").title()
        if gameover.is_defeat:
            return (
                f"GAME OVER — DEFEAT. {gameover.winner_leader} of {gameover.winner_name} won a {vtype} victory. "
                f"The game has ended. No further actions are possible."
            )
        else:
            return (
                f"GAME OVER — VICTORY! You won a {vtype} victory! The game has ended."
            )

    # 0b. Crash-dialog guard.  A Windows-level crash reporter / unhandled
    # exception dialog on top of the game means Lua queries return
    # degraded data and the engine state is suspect.  These dialogs are
    # the human's to read — never auto-dismissed — so abort with a
    # warning instead of advancing the turn.
    try:
        crash_dialogs = await detect_crash_dialogs()
    except Exception:
        log.warning("Crash-dialog detection failed", exc_info=True)
        crash_dialogs = []
    if crash_dialogs:
        return (
            "GAME CRASH DIALOG DETECTED (left open for the human to read): "
            + "; ".join(crash_dialogs)
            + ". The game hit an unhandled exception — Lua data is "
            "degraded and the turn cannot be advanced reliably. Do NOT "
            "take further actions; report this to the human immediately "
            "and wait for them to handle the crash."
        )

    # Record turn number at entry so we can detect external advancement
    # (e.g. game auto-ends turn when skip_remaining_units finishes all moves)
    turn_at_entry = await _get_turn_number(gs)

    # 1. Diplomacy sessions and pending deals block turn advancement.  The
    # agent has no interactive path for AI-initiated diplomacy (by design —
    # see _auto_clear_diplomacy), so resolve everything automatically:
    # reject deals and close sessions instead of blocking.
    try:
        await _auto_clear_diplomacy(gs)
    except Exception:
        log.warning("Pre-end-turn diplomacy auto-clear failed", exc_info=True)

    # 2. Pre-dismiss any ExclusivePopupManager popups (wonder, disaster, era)
    # that may hold engine locks blocking turn advancement.
    try:
        pre_dismiss = await gs.dismiss_popup()
        if "Dismissed" in pre_dismiss:
            log.info("Pre-turn popup dismissed: %s", pre_dismiss)
    except Exception:
        log.debug("Pre-turn dismiss failed", exc_info=True)

    # 2b. World Congress session already open for this seat.  Normally the
    #     session opens for the human (see the notes at the top); this is the
    #     leftover of a handover that did not happen, found on a later
    #     end_turn call.  The turn itself has already been ended, so this call
    #     only closes the session and waits for the turn to move on.
    wc_resume = await _congress_session_open(gs, seat)

    # 3. Check ALL EndTurnBlocking notifications at once, auto-resolve soft
    #    blockers, and report remaining hard blockers in a single message.
    #    Skipped when a congress session is open: the turn's own blockers
    #    were dealt with before the session opened.
    for _round in range(0 if wc_resume else 3):
        try:
            blocking_lines = await gs.conn.execute_write(
                lq.build_end_turn_blocking_query()
            )
            blockers = lq.parse_end_turn_blocking(blocking_lines)
            if not blockers:
                break  # nothing blocking

            resolved_any = False
            hard_blockers: list[tuple[str, str]] = []

            for blocking_type, blocking_msg in blockers:
                # --- Auto-resolvable soft blockers ---

                if blocking_type == "ENDTURN_BLOCKING_GOVERNOR_IDLE":
                    await gs.conn.execute_write(
                        f"local me = Game.GetLocalPlayer(); "
                        f"local list = NotificationManager.GetList(me); "
                        f"if list then "
                        f"  for _, nid in ipairs(list) do "
                        f"    local e = NotificationManager.Find(me, nid); "
                        f"    if e and not e:IsDismissed() then "
                        f"      local bt = e:GetEndTurnBlocking(); "
                        f"      if bt and bt == EndTurnBlockingTypes.ENDTURN_BLOCKING_GOVERNOR_IDLE then "
                        f"        pcall(function() NotificationManager.SendActivated(me, nid) end); "
                        f"        pcall(function() NotificationManager.Dismiss(me, nid) end) "
                        f"      end "
                        f"    end "
                        f"  end "
                        f"end; "
                        f'print("OK"); print("{lq.SENTINEL}")'
                    )
                    resolved_any = True
                    continue

                if blocking_type == "ENDTURN_BLOCKING_CONSIDER_GOVERNMENT_CHANGE":
                    await gs.conn.execute_write(
                        f"local me = Game.GetLocalPlayer(); "
                        f"Players[me]:GetCulture():SetGovernmentChangeConsidered(true); "
                        f'print("OK"); print("{lq.SENTINEL}")'
                    )
                    resolved_any = True
                    continue

                if blocking_type == "ENDTURN_BLOCKING_WORLD_CONGRESS_LOOK":
                    await gs.conn.execute_write(
                        f"local me = Game.GetLocalPlayer(); "
                        f"UI.RequestPlayerOperation(me, PlayerOperations.WORLD_CONGRESS_LOOKED_AT_AVAILABLE, {{}}); "
                        f"local list = NotificationManager.GetList(me); "
                        f"if list then "
                        f"  for _, nid in ipairs(list) do "
                        f"    pcall(function() "
                        f"      local e = NotificationManager.Find(me, nid); "
                        f"      if e and not e:IsDismissed() then "
                        f"        local bt = e:GetEndTurnBlocking(); "
                        f"        if bt and bt == EndTurnBlockingTypes.ENDTURN_BLOCKING_WORLD_CONGRESS_LOOK then "
                        f"          NotificationManager.Dismiss(me, nid) "
                        f"        end "
                        f"      end "
                        f"    end) "
                        f"  end "
                        f"end; "
                        f'local i = ContextPtr:LookUpControl("/InGame/WorldCongressIntro"); '
                        f"if i then i:SetHide(true) end; "
                        f'local p = ContextPtr:LookUpControl("/InGame/WorldCongressPopup"); '
                        f"if p then p:SetHide(true) end; "
                        f'print("OK"); print("{lq.SENTINEL}")'
                    )
                    resolved_any = True
                    continue

                if blocking_type == "ENDTURN_BLOCKING_WORLD_CONGRESS_SESSION":
                    # Never auto-resolved: the agent decides how to spend its
                    # favor.  An open session is normally caught by step 2b;
                    # this is the fallback if that check failed.
                    hard_blockers.append((blocking_type, blocking_msg))
                    continue

                # Catch-all for any other World Congress blocking types
                # (e.g. special session proposals, emergency discussions)
                # Replicates the game UI's "Pass" button: LOOKED_AT_AVAILABLE
                # + dismiss all WC-related blocking notifications.
                if "WORLD_CONGRESS" in blocking_type:
                    try:
                        wc_dismiss_lines = await gs.conn.execute_write(
                            f"local me = Game.GetLocalPlayer(); "
                            f"UI.RequestPlayerOperation(me, PlayerOperations.WORLD_CONGRESS_LOOKED_AT_AVAILABLE, {{}}); "
                            f"local dismissed = 0; "
                            f"local list = NotificationManager.GetList(me); "
                            f"if list then "
                            f"  for _, nid in ipairs(list) do "
                            f"    pcall(function() "
                            f"      local e = NotificationManager.Find(me, nid); "
                            f"      if e and not e:IsDismissed() then "
                            f"        local bt = e:GetEndTurnBlocking(); "
                            f"        if bt and bt ~= 0 then "
                            f"          for k, v in pairs(EndTurnBlockingTypes) do "
                            f'            if v == bt and k:find("WORLD_CONGRESS") then '
                            f"              NotificationManager.Dismiss(me, nid); "
                            f"              dismissed = dismissed + 1; "
                            f"              break "
                            f"            end "
                            f"          end "
                            f"        end "
                            f"      end "
                            f"    end) "
                            f"  end "
                            f"end; "
                            f'local i = ContextPtr:LookUpControl("/InGame/WorldCongressIntro"); '
                            f"if i then i:SetHide(true) end; "
                            f'local p = ContextPtr:LookUpControl("/InGame/WorldCongressPopup"); '
                            f"if p then p:SetHide(true) end; "
                            f'print("DISMISSED:" .. dismissed); print("{lq.SENTINEL}")'
                        )
                        if any(
                            "DISMISSED:" in l and not l.endswith(":0")
                            for l in wc_dismiss_lines
                        ):
                            resolved_any = True
                            log.info("Auto-dismissed WC blocker: %s", blocking_type)
                            continue
                    except Exception:
                        log.debug("WC catch-all auto-resolve failed", exc_info=True)
                    hard_blockers.append((blocking_type, blocking_msg))
                    continue

                if blocking_type == "ENDTURN_BLOCKING_CONSIDER_DISLOYAL_CITY":
                    try:
                        # GameState.end_turn holds the lock for all of this.
                        result = await gs._resolve_city_capture("keep", lock_held=True)
                        if "Error" not in result:
                            log.info("Auto-kept disloyal city: %s", result)
                            resolved_any = True
                            continue
                        log.warning("Disloyal city was not kept: %s", result)
                    except Exception:
                        log.warning("Disloyal city auto-resolve failed", exc_info=True)
                    hard_blockers.append((blocking_type, blocking_msg))
                    continue

                if blocking_type == "ENDTURN_BLOCKING_CONSIDER_RAZE_CITY":
                    try:
                        result = await gs._resolve_city_capture("keep", lock_held=True)
                        if "Error" not in result:
                            log.info("Auto-kept captured city: %s", result)
                            resolved_any = True
                            continue
                        log.warning("Captured city was not kept: %s", result)
                    except Exception:
                        log.warning("Captured city auto-resolve failed", exc_info=True)
                    hard_blockers.append((blocking_type, blocking_msg))
                    continue

                if blocking_type == "ENDTURN_BLOCKING_GIVE_INFLUENCE_TOKEN":
                    try:
                        envoy_lines = await gs.conn.execute_write(
                            f"local me = Game.GetLocalPlayer(); "
                            f"local inf = Players[me]:GetInfluence(); "
                            f"local tokens = inf:GetTokensToGive(); "
                            f"if tokens == 0 then "
                            f"  inf:SetGivingTokensConsidered(true); "
                            f'  print("AUTO_RESOLVED"); '
                            f'else print("HAS_TOKENS|" .. tokens); end; '
                            f'print("{lq.SENTINEL}")'
                        )
                        if any("AUTO_RESOLVED" in l for l in envoy_lines):
                            resolved_any = True
                            continue
                    except Exception:
                        log.debug("Envoy auto-resolve failed", exc_info=True)
                    hard_blockers.append((blocking_type, blocking_msg))
                    continue

                if blocking_type == "ENDTURN_BLOCKING_PRODUCTION":
                    try:
                        corruption_lines = await gs.conn.execute_write(
                            f"local me = Game.GetLocalPlayer(); "
                            f"local corrupted = {{}}; "
                            f"for i, c in Players[me]:GetCities():Members() do "
                            f"  local bq = c:GetBuildQueue(); "
                            f"  if bq:GetSize() > 0 and bq:GetCurrentProductionTypeHash() == 0 then "
                            f'    table.insert(corrupted, Locale.Lookup(c:GetName()) .. " (id:" .. c:GetID() .. ")") '
                            f"  end "
                            f"end; "
                            f"if #corrupted > 0 then "
                            f'  print("CORRUPTED|" .. table.concat(corrupted, ",")) '
                            f'else print("CLEAN") end; '
                            f'print("{lq.SENTINEL}")'
                        )
                        is_corrupted = any(
                            cl.startswith("CORRUPTED|") for cl in corruption_lines
                        )
                        if is_corrupted:
                            city_names = next(
                                cl.split("|", 1)[1]
                                for cl in corruption_lines
                                if cl.startswith("CORRUPTED|")
                            )
                            dismiss_lines = await gs.conn.execute_write(
                                f"local me = Game.GetLocalPlayer(); "
                                f"local dismissed = 0; "
                                f"local list = NotificationManager.GetList(me); "
                                f"if list then "
                                f"  for _, nid in ipairs(list) do "
                                f"    local e = NotificationManager.Find(me, nid); "
                                f"    if e and not e:IsDismissed() then "
                                f"      local bt = e:GetEndTurnBlocking(); "
                                f"      if bt and bt == EndTurnBlockingTypes.ENDTURN_BLOCKING_PRODUCTION then "
                                f"        NotificationManager.Dismiss(me, nid); dismissed = dismissed + 1 "
                                f"      end "
                                f"    end "
                                f"  end "
                                f"end; "
                                f'print("DISMISSED|" .. dismissed); '
                                f'print("{lq.SENTINEL}")'
                            )
                            if any(
                                "DISMISSED|" in l and not l.endswith("|0")
                                for l in dismiss_lines
                            ):
                                log.info(
                                    "Auto-dismissed corrupted production for: %s",
                                    city_names,
                                )
                                resolved_any = True
                                continue
                    except Exception:
                        log.debug("Corruption check failed", exc_info=True)

                    # Empty-queue detection: RequestOperation can silently
                    # no-op, leaving cities with size==0 queues that block
                    # turn advancement. Name them in the blocker so the
                    # agent doesn't have to round-trip get_full_game_state.
                    try:
                        empty_lines = await gs.conn.execute_write(
                            f"local me = Game.GetLocalPlayer(); "
                            f"local empty = {{}}; "
                            f"for i, c in Players[me]:GetCities():Members() do "
                            f"  local bq = c:GetBuildQueue(); "
                            f"  if bq:GetSize() == 0 then "
                            f'    table.insert(empty, Locale.Lookup(c:GetName()) .. " (id:" .. c:GetID() .. ")") '
                            f"  end "
                            f"end; "
                            f"if #empty > 0 then "
                            f'  print("EMPTY|" .. table.concat(empty, ", ")) '
                            f'else print("CLEAN") end; '
                            f'print("{lq.SENTINEL}")'
                        )
                        empty_cities = next(
                            (
                                el.split("|", 1)[1]
                                for el in empty_lines
                                if el.startswith("EMPTY|")
                            ),
                            None,
                        )
                        if empty_cities:
                            blocking_msg = (
                                f"Production — empty queue in {empty_cities}. "
                                f"Set production with set_city_production then "
                                f"retry end_turn."
                            )
                    except Exception:
                        log.debug("Empty-queue check failed", exc_info=True)

                    hard_blockers.append((blocking_type, blocking_msg))
                    continue

                # --- Stale research/civic notifications ---
                # If tech/civic is already set but the notification persists,
                # force-dismiss it (set_research may have been called but
                # the notification wasn't cleared — e.g. before MCP restart).
                if blocking_type in (
                    "ENDTURN_BLOCKING_RESEARCH",
                    "ENDTURN_BLOCKING_CIVIC",
                ):
                    try:
                        dismiss_lua = (
                            f"local me = Game.GetLocalPlayer() "
                            f"local pTechs = Players[me]:GetTechs() "
                            f"local pCulture = Players[me]:GetCulture() "
                            f"local researching = pTechs:GetResearchingTech() "
                            f"local civicing = pCulture:GetProgressingCivic() "
                            f"local isSet = false "
                            f'if "{blocking_type}" == "ENDTURN_BLOCKING_RESEARCH" and researching >= 0 then isSet = true end '
                            f'if "{blocking_type}" == "ENDTURN_BLOCKING_CIVIC" and civicing >= 0 then isSet = true end '
                            f"if isSet then "
                            f"  local list = NotificationManager.GetList(me) "
                            f"  if list then "
                            f"    for _, nid in ipairs(list) do "
                            f"      local e = NotificationManager.Find(me, nid) "
                            f"      if e and not e:IsDismissed() then "
                            f"        local bt = e:GetEndTurnBlocking() "
                            f"        if bt and bt == EndTurnBlockingTypes.{blocking_type} then "
                            f"          pcall(function() NotificationManager.SendActivated(me, nid) end) "
                            f"          pcall(function() NotificationManager.Dismiss(me, nid) end) "
                            f"        end "
                            f"      end "
                            f"    end "
                            f"  end "
                            f'  print("AUTO_CLEARED") '
                            f'else print("NOT_SET") end '
                            f'print("{lq.SENTINEL}")'
                        )
                        result_lines = await gs.conn.execute_write(dismiss_lua)
                        if any("AUTO_CLEARED" in l for l in result_lines):
                            resolved_any = True
                            continue
                    except Exception:
                        log.debug(
                            "Research/civic notification auto-clear failed",
                            exc_info=True,
                        )
                    # Research/civic was unset — add diagnostic hint
                    kind = "tech" if "RESEARCH" in blocking_type else "civic"
                    enhanced_msg = (
                        (
                            f"{blocking_msg} (no {kind} selected — "
                            f"this can happen after diplomacy events or tech completion)"
                        )
                        if blocking_msg
                        else (
                            f"No {kind} selected — "
                            f"this can happen after diplomacy events or tech completion"
                        )
                    )
                    hard_blockers.append((blocking_type, enhanced_msg))
                    continue

                # --- Unit promotion notifications (non-blocking) ---
                # Available promotions are surfaced per-unit in the ## Units
                # section of get_full_game_state (build_units_query), and the
                # agent applies them via unit_action (InGame RequestCommand,
                # which advances the level counter correctly). The engine does
                # not hard-block end_turn on an available promotion, but if it
                # does generate this notification, dismiss it so the turn
                # proceeds — promotions are the agent's choice, not a blocker.
                if blocking_type == "ENDTURN_BLOCKING_UNIT_PROMOTION":
                    try:
                        await gs.conn.execute_write(
                            f"local me = Game.GetLocalPlayer(); "
                            f"local list = NotificationManager.GetList(me); "
                            f"if list then "
                            f"  for _, nid in ipairs(list) do "
                            f"    local e = NotificationManager.Find(me, nid); "
                            f"    if e and not e:IsDismissed() then "
                            f"      local bt = e:GetEndTurnBlocking(); "
                            f"      if bt and bt == EndTurnBlockingTypes.ENDTURN_BLOCKING_UNIT_PROMOTION then "
                            f"        pcall(function() NotificationManager.SendActivated(me, nid) end); "
                            f"        pcall(function() NotificationManager.Dismiss(me, nid) end) "
                            f"      else "
                            f"        local tn = ''; "
                            f"        pcall(function() tn = e:GetTypeName() end); "
                            f"        if tn == 'NOTIFICATION_UNIT_PROMOTION_AVAILABLE' then "
                            f"          pcall(function() NotificationManager.Dismiss(me, nid) end) "
                            f"        end "
                            f"      end "
                            f"    end "
                            f"  end "
                            f"end; "
                            f'print("{lq.SENTINEL}")'
                        )
                        resolved_any = True
                        continue
                    except Exception:
                        log.debug(
                            "Promotion notification dismiss failed", exc_info=True
                        )
                    hard_blockers.append((blocking_type, blocking_msg))
                    continue

                # --- Units blocking: auto-skip if all have 0 moves ---
                if blocking_type == "ENDTURN_BLOCKING_UNITS":
                    try:
                        check_lua = (
                            f"local me = Game.GetLocalPlayer(); "
                            f"local anyMoves = false; "
                            f"for _, u in Players[me]:GetUnits():Members() do "
                            f"  if u:GetX() ~= -9999 and u:GetMovesRemaining() > 0 then "
                            f"    anyMoves = true; break end end; "
                            f"if not anyMoves then "
                            f"  for _, u in Players[me]:GetUnits():Members() do "
                            f"    if u:GetX() ~= -9999 then UnitManager.FinishMoves(u) end "
                            f'  end; print("AUTO_SKIPPED") '
                            f'else print("UNITS_NEED_ORDERS") end; '
                            f'print("{lq.SENTINEL}")'
                        )
                        skip_lines = await gs.conn.execute_read(check_lua)
                        if any("AUTO_SKIPPED" in l for l in skip_lines):
                            resolved_any = True
                            continue
                    except Exception:
                        log.debug("Auto-skip 0-move units failed", exc_info=True)
                    hard_blockers.append((blocking_type, blocking_msg))
                    continue

                # --- Spy escape route: auto-pick fastest district ---
                if blocking_type == "ENDTURN_BLOCKING_SPY_CHOOSE_ESCAPE_ROUTE":
                    try:
                        escape_lines = await gs.conn.execute_write(
                            lq.build_spy_escape_route()
                        )
                        if any("OK:ESCAPE_ROUTE" in l for l in escape_lines):
                            log.info(
                                "Auto-resolved spy escape: %s",
                                next(
                                    (l for l in escape_lines if "OK:" in l),
                                    "",
                                ),
                            )
                            resolved_any = True
                            continue
                    except Exception:
                        log.debug("Spy escape auto-resolve failed", exc_info=True)
                    hard_blockers.append((blocking_type, blocking_msg))
                    continue

                # --- Unrecognized blocker → always hard ---
                hard_blockers.append((blocking_type, blocking_msg))

            # If we have hard blockers, check if turn advanced externally
            # (e.g. game auto-end-turn after skip_remaining_units)
            if hard_blockers:
                turn_now = await _get_turn_number(gs)
                if (
                    turn_now is not None
                    and turn_at_entry is not None
                    and turn_now > turn_at_entry
                ):
                    log.info(
                        "Turn advanced externally (%s -> %s), skipping blocker report",
                        turn_at_entry,
                        turn_now,
                    )
                    break  # fall through to the end-turn request

                # Unfinished business is reported to the agent, who decides
                # whether to deal with it or to end the turn anyway with
                # force=True (turns are on a timer).
                if not force:
                    return await _blockers_message(
                        gs, hard_blockers, can_force=True
                    )

                # Forced: ask the game whether the turn can end despite the
                # blockers.  Safe here — we haven't started AI processing yet
                # (pre-end-turn phase).
                can_end = False
                try:
                    can_end_lines = await gs.conn.execute_write(
                        f"local can = UI.CanEndTurn(); "
                        f'print(can and "CAN_END" or "CANNOT_END"); '
                        f'print("{lq.SENTINEL}")'
                    )
                    can_end = any(l == "CAN_END" for l in can_end_lines)
                except Exception:
                    log.warning("UI.CanEndTurn check failed", exc_info=True)
                if can_end:
                    log.info(
                        "Forced end turn: UI.CanEndTurn()=true despite blockers "
                        "%s — proceeding",
                        [bt for bt, _ in hard_blockers],
                    )
                    break  # fall through to end_turn request
                return await _blockers_message(gs, hard_blockers, can_force=False)

            # All blockers were soft-resolved — loop to re-check
            if resolved_any:
                continue
            break  # no blockers left
        except Exception:
            log.warning("Blocking check failed, proceeding anyway", exc_info=True)
            break

    # With a congress session open the turn was ended by an earlier call.
    turn_before = turn_at_entry if wc_resume else await _get_turn_number(gs)

    # Request end turn — but skip if a previous ACTION_ENDTURN is still in flight.
    # This prevents duplicate requests that cause turns to skip (e.g. 412 → 415).
    # After mid-turn diplomacy/deals, the game auto-continues AI processing
    # with the original request, so we only need to poll for advancement.
    lua = lq.build_end_turn()
    if gs._pending_end_turn:
        # Heal a stranded flag: a cancelled end_turn call can leave the
        # flag set with no live request behind it (the tool was killed
        # mid-poll).  If the turn has since advanced past the pending
        # request's baseline, that request completed — send a fresh one
        # instead of skipping and polling forever.
        turn_now = await _get_turn_number(gs)
        if (
            gs._pending_end_turn_from is not None
            and turn_now is not None
            and turn_now > gs._pending_end_turn_from
        ):
            log.info(
                "Pending end-turn request from turn %s already completed "
                "(now turn %s) — sending a fresh ACTION_ENDTURN",
                gs._pending_end_turn_from,
                turn_now,
            )
            gs._pending_end_turn = False
            gs._pending_end_turn_from = None
    if wc_resume:
        # Submitting the session also re-sends the end-turn request.
        submit_error = await _auto_resolve_congress(gs, turn_before)
        if submit_error is not None:
            return submit_error
        gs._pending_end_turn = True
        gs._pending_end_turn_from = turn_before
    elif gs._pending_end_turn:
        log.info(
            "Skipping ACTION_ENDTURN — previous request still in flight (from turn %s)",
            gs._pending_end_turn_from,
        )
        # Use the original turn number as baseline for advancement detection.
        # The current turn_before may already be advanced if the game auto-continued.
        if gs._pending_end_turn_from is not None:
            turn_before = gs._pending_end_turn_from
    else:
        # A World Congress session held at the end of this turn goes into the
        # seat's next change report.
        await _note_congress_due(gs, turn_before)
        await gs.conn.execute_write(lua)
        gs._pending_end_turn = True
        gs._pending_end_turn_from = turn_before

    # Poll for turn advancement using GameCore-only queries.
    # CRITICAL: Do NOT send InGame queries while AI civs are processing
    # their turns.  InGame queries (diplomacy sessions, UI.CanEndTurn,
    # popup dismissal) force context switches that can stall the AI
    # diplomacy subsystem, causing infinite hangs (seen in Games 1-5).
    turn_after = None
    advanced = False

    # The guard clears the pending-request flags if this coroutine is
    # cancelled mid-poll — see the except clause for why.
    try:
        # Phase 1: probe the request from InGame until it settles, and get it
        # going again when the engine holds it up or takes it back.
        watch = _RequestWatch(force=force)
        state, probe_turn, message = await _settle_request(
            gs, seat, turn_before, watch
        )
        if message is not None:
            return message

        if state == "ADVANCED":
            advanced = True
            turn_after = probe_turn
        else:
            if state == "UNKNOWN":
                log.warning(
                    "End-turn probe gave no answer — falling back to the "
                    "GameCore poll"
                )
            # The turn has ended (or the probe could not tell).  From here on
            # only GameCore is queried while the other civs are processing;
            # _poll_or_recover goes back to InGame only when GameCore shows
            # the seat's own turn active.
            for _ in range(8):
                await asyncio.sleep(0.25)
                turn_after, advanced, message = await _poll_or_recover(
                    gs, seat, turn_before, watch
                )
                if message is not None:
                    return message
                if advanced:
                    break

        # Phase 2: Slow polling (5 min) — AI can take 1-5 min on large maps,
        # especially during wars with many units. GameCore-only queries.
        if not advanced:
            # 10 min total: AI can take several minutes on large maps with wars.
            # Quick polls early (catch fast turns), then escalate to 30s intervals.
            diplomacy_probed = False
            cumulative_wait = 4.0  # Phase 1 + 1.5 already waited ~4s
            for delay in [
                2.0,
                2.0,
                3.0,
                3.0,
                5.0,
                5.0,  # 20s: catch fast turns
                10.0,
                10.0,
                10.0,
                10.0,
                10.0,
                10.0,  # 80s: mid wait
                15.0,
                15.0,
                15.0,
                15.0,  # 140s
                20.0,
                20.0,
                20.0,
                20.0,  # 220s
                30.0,
                30.0,
                30.0,
                30.0,
                30.0,
                30.0,
                30.0,  # 430s
                30.0,
                30.0,
                30.0,
                30.0,  # 550s (~9 min)
            ]:
                await asyncio.sleep(delay)
                cumulative_wait += delay
                turn_after, advanced, message = await _poll_or_recover(
                    gs, seat, turn_before, watch
                )
                if message is not None:
                    return message
                if advanced:
                    break
                # Check for game-over during longer polling intervals.
                # An opponent victory (Science, Culture, etc.) fires during
                # their turn — without this we'd wait the full 9-min timeout.
                if delay >= 10.0:
                    gameover = await gs.check_game_over()
                    if gameover is not None:
                        gs._pending_end_turn = False
                        gs._pending_end_turn_from = None
                        gs._last_game_over = gameover
                        vtype = (
                            gameover.victory_type.replace("VICTORY_", "")
                            .replace("_", " ")
                            .title()
                        )
                        if gameover.is_defeat:
                            return (
                                f"GAME OVER — DEFEAT. {gameover.winner_leader} "
                                f"of {gameover.winner_name} won a {vtype} victory. "
                                f"The game has ended. No further actions are possible."
                            )
                        else:
                            return (
                                f"GAME OVER — VICTORY! You won a {vtype} victory! "
                                f"The game has ended."
                            )
                # Early diplomacy probe — ONE InGame query after ~45s of silence.
                # The CRITICAL constraint (Games 1-5) was about REPEATED InGame
                # queries in a tight loop. A single probe after 45s is safe: if
                # the AI paused for a trade deal, the game is idle. If the AI is
                # still processing, the query may be slow/fail (caught below).
                if not diplomacy_probed and cumulative_wait >= 45:
                    diplomacy_probed = True
                    diplo_msg, diplo_advanced = await _check_mid_turn_diplomacy(
                        gs, lua, turn_before, seat
                    )
                    if diplo_msg is not None:
                        return diplo_msg
                    if diplo_advanced:
                        advanced = True
                        break

        # Phase 3: After ~5 min, now safe to check InGame state.
        # AI processing either completed (blocker is on our side) or is
        # truly hung.  Do ONE round of InGame checks, not a loop.
        if not advanced:
            # Check for AI diplomatic proposals (reuses the same helper
            # as the early Phase 2 probe — Phase 3 is the fallback if the
            # probe didn't fire or missed the diplomacy window).
            diplo_msg, diplo_advanced = await _check_mid_turn_diplomacy(
                gs, lua, turn_before, seat
            )
            if diplo_msg is not None:
                return diplo_msg
            if diplo_advanced:
                advanced = True

        if not advanced:
            # Single popup dismiss attempt (NOT a loop — looped dismissal
            # during AI processing was a primary cause of AI hangs).
            try:
                dismissed = await gs.dismiss_popup()
                if "Dismissed" in dismissed:
                    log.info("Post-timeout popup dismissed: %s", dismissed)
                    await gs.conn.execute_write(lua)
                    for _ in range(5):
                        await asyncio.sleep(2.0)
                        turn_after, advanced = await _poll_advanced(
                            gs, turn_before, seat
                        )
                        if advanced:
                            break
            except Exception:
                log.debug("Post-timeout dismiss failed", exc_info=True)

        if not advanced:
            # Final verification — turn may have slipped through
            await asyncio.sleep(2.0)
            turn_after, advanced = await _poll_advanced(gs, turn_before, seat)

        if not advanced:
            # Check if game ended during turn transition (victory/defeat)
            gameover = await gs.check_game_over()
            if gameover is not None:
                gs._pending_end_turn = False
                gs._pending_end_turn_from = None
                gs._last_game_over = gameover
                vtype = (
                    gameover.victory_type.replace("VICTORY_", "")
                    .replace("_", " ")
                    .title()
                )
                if gameover.is_defeat:
                    return (
                        f"GAME OVER — DEFEAT. {gameover.winner_leader} of {gameover.winner_name} won a {vtype} victory. "
                        f"The game has ended. No further actions are possible."
                    )
                else:
                    return (
                        f"GAME OVER — VICTORY! You won a {vtype} victory! "
                        f"The game has ended."
                    )

            # Provide specific blocker info instead of generic message.  (No
            # session listing anymore: sessions are auto-resolved by
            # _auto_clear_diplomacy before we ever get here, and telling the
            # agent about one would invite interaction that does not exist.  If
            # one still shows up in the blocker query below, that is actionable
            # on its own.)
            details: list[str] = []
            try:
                blocking_lines = await gs.conn.execute_write(
                    lq.build_end_turn_blocking_query()
                )
                blockers = lq.parse_end_turn_blocking(blocking_lines)
                for bt, bm in blockers:
                    display = (
                        bt.replace("ENDTURN_BLOCKING_", "").replace("_", " ").title()
                    )
                    details.append(f"Blocker: {display}" + (f" ({bm})" if bm else ""))
            except Exception:
                pass
            # Turn didn't advance — clear the pending flag so next call re-sends
            gs._pending_end_turn = False
            gs._pending_end_turn_from = None
            if details:
                # Before returning blocker, check if game actually ended —
                # victory can trigger during AI processing while blockers coexist
                gameover = await gs.check_game_over()
                if gameover is not None:
                    gs._pending_end_turn = False
                    gs._pending_end_turn_from = None
                    gs._last_game_over = gameover
                    vtype = (
                        gameover.victory_type.replace("VICTORY_", "")
                        .replace("_", " ")
                        .title()
                    )
                    if gameover.is_defeat:
                        return (
                            f"GAME OVER — DEFEAT. {gameover.winner_leader} of {gameover.winner_name} won a {vtype} victory. "
                            f"The game has ended. No further actions are possible."
                        )
                    else:
                        return f"GAME OVER — VICTORY! You won a {vtype} victory! The game has ended."
                return f"End turn blocked (turn {turn_after or turn_before}): {'; '.join(details)}"
            # No blockers, no diplomacy, no game over — true AI turn hang.
            # Return the structured HANG: prefix: server.py turns it into a
            # message for the agent.
            turn_num = turn_after or turn_before
            if turn_num is not None:
                return (
                    f"HANG:{turn_num}|"
                    f"End turn requested (turn is still {turn_num}). "
                    f"AI turn processing appears stuck."
                )
            return f"End turn requested but something went wrong, check in with the human."

        # Turn advanced — clear the pending flag
        gs._pending_end_turn = False
        gs._pending_end_turn_from = None
    except asyncio.CancelledError:
        # The tool call was cancelled mid-poll.  The pending-request
        # bookkeeping only helps while this coroutine lives to watch for
        # advancement; a stranded flag makes every later end_turn skip
        # sending ACTION_ENDTURN and re-hang even on a fixed game state
        # (seen live: cancelled hang → "Skipping ACTION_ENDTURN — previous
        # request still in flight" forever).  Clear it — a rare duplicate
        # ACTION_ENDTURN is a same-turn no-op for the engine, unlike a
        # stranded flag which never recovers on its own.
        gs._pending_end_turn = False
        gs._pending_end_turn_from = None
        raise

    # The agent has handed the human slot on, but the round is not over — the
    # human and the other agents still have to play, and the game turn has
    # not incremented.  What changes meanwhile is reported by the change
    # tracker on the seat's first read of its next turn (change_tracker.py).
    return (
        f"Turn {turn_before} ended for P{seat.player_id}. "
        "Play has passed to the next civ.\n"
        "You are off the clock: the tools that read or play the game are "
        "refused until your next turn. Plan from the state you already "
        "have; the Civilopedia is still available.\n"
        "Call wait_for_turn() to block until you are back on the clock. "
        "get_turn_status() checks without blocking."
    )
