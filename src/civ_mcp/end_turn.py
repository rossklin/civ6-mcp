"""End-turn state machine — snapshot, blocker resolution, turn advancement."""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from civ_mcp import handoff, lua as lq
from civ_mcp.connection import LuaError
from civ_mcp.effect_feed import collect_effects
from civ_mcp.game_lifecycle import cleanup_old_autosaves, save_game

if TYPE_CHECKING:
    from collections.abc import Iterable

    from civ_mcp.game_state import GameState
    from civ_mcp.seats import Seat

log = logging.getLogger(__name__)


async def _seat_released(gs: GameState, seat: Seat | None) -> bool:
    """True when a seated agent's civ no longer holds the local-player slot.

    Under the human-vs-agent handoff the turn counter does not move when an
    agent ends its turn — play passes to the next civ in the same round.  The
    signal that the agent's turn is genuinely over is losing the human slot.
    """
    if seat is None:
        return False
    try:
        ownership = await handoff.get_ownership(gs.conn)
    except Exception:
        log.debug("Seat-release probe failed", exc_info=True)
        return False
    return (
        ownership.local_player is not None and ownership.local_player != seat.player_id
    )


async def _poll_advanced(
    gs: GameState, turn_before: int | None, seat: Seat | None
) -> tuple[int | None, bool]:
    """One advancement probe. Returns ``(turn_now, advanced)``.

    "Advanced" means the game turn incremented, or — for a seated agent — the
    agent handed the human slot on to the next player.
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
# outcome in the game state and in their next turn report.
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
    turn report can say what the session decided (_congress_outcome_events).
    """
    try:
        status = await gs.get_world_congress()
    except Exception:
        log.warning("World Congress read before end turn failed", exc_info=True)
        return
    if status.session_due_this_turn:
        gs._congress_due_turn = turn
        log.info("World Congress session due at the end of turn %s", turn)


async def _congress_session_open(gs: GameState, seat: Seat | None) -> bool:
    """True when a session is open and waiting for this seat (InGame query).

    Only call this while the game is idle on this seat: InGame queries during
    AI turn processing can stall the AI.
    """
    try:
        lines = await gs.conn.execute_write(
            lq.build_congress_session_check(
                seat.player_id if seat is not None else None
            ),
            perspective=False,
        )
    except Exception:
        log.warning("World Congress session check failed", exc_info=True)
        return False
    return lq.parse_congress_session_check(lines)


async def _seat_turn_reactivated(
    gs: GameState, seat: Seat | None, turn_before: int | None
) -> bool:
    """True when the seat's turn is active again in the same game turn.

    A GameCore query, so it is safe while other players are processing.  It
    is the cue for the InGame session check.
    """
    try:
        lines = await gs.conn.execute_read(
            lq.build_seat_turn_active(
                seat.player_id if seat is not None else None, turn_before
            ),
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
    noted for the turn report.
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
            gs._diplo_auto_notes.append(
                f"World Congress: the session opened for your civ, and the "
                f"automatic vote on {res.name} failed ({result})."
            )
        else:
            gs._diplo_auto_notes.append(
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
    gs: GameState, seat: Seat | None, turn_before: int | None
) -> tuple[bool, str | None]:
    """Deal with a session that opened for this seat while end_turn waited.

    Returns ``(open, message)``.  ``open`` is False when no session is waiting
    for this seat.  Otherwise the session was submitted and ``message`` is
    None, or it could not be and ``message`` is what to return to the agent.
    """
    if not await _congress_session_open(gs, seat):
        return False, None
    return True, await _auto_resolve_congress(gs, turn_before)


async def _congress_poll(
    gs: GameState, seat: Seat | None, turn_before: int | None
) -> str | None:
    """The session check for the GameCore-only wait after the turn has ended.

    The InGame check only runs once GameCore shows the seat's turn active
    again, which means the game is idle on this seat.  Returns the message to
    return to the agent, or None to keep waiting.
    """
    if not await _seat_turn_reactivated(gs, seat, turn_before):
        return None
    _, message = await _congress_interrupt(gs, seat, turn_before)
    return message


async def _congress_outcome_events(gs: GameState) -> list[lq.TurnEvent]:
    """Turn-report lines for a session held since this seat ended its turn."""
    if gs._congress_due_turn is None:
        return []
    try:
        status = await gs.get_world_congress()
    except Exception:
        log.warning("World Congress read for the turn report failed", exc_info=True)
        return []
    if status.is_in_session or status.turns_until_next == 0:
        # Not held yet (the turn did not advance); report it next time.
        return []
    gs._congress_due_turn = None
    events = [
        lq.TurnEvent(
            priority=1,
            category="diplomacy",
            message=(
                "World Congress: the session was held. The built-in AI voted "
                "for your civ; every player's votes are in the World Congress "
                "section."
            ),
        )
    ]
    for res in status.resolutions:
        outcome = "A" if res.winner == 0 else "B" if res.winner == 1 else "?"
        effect = (
            res.effect_a if res.winner == 0 else res.effect_b if res.winner == 1 else ""
        )
        chosen = f" ({res.chosen_thing})" if res.chosen_thing else ""
        events.append(
            lq.TurnEvent(
                priority=1,
                category="diplomacy",
                message=f"World Congress: {res.name} passed as option {outcome}{chosen}: {effect}",
            )
        )
    return events


async def clear_diplomacy_after_batch(gs: GameState) -> list[str]:
    """Diplomacy housekeeping at the end of a command batch.

    A command can leave a diplomacy session open that nothing of ours
    started: meeting a civilization opens a first-meeting session, and a
    diplomatic action sent to that civ while it is open gets no answer
    (live-verified, see docs/engine-and-project-notes.md). So the batch ends
    with the same clean-up as end_turn. Returns the notes to show the agent:
    wars and denouncements that began. A newly met civ is left out, because
    the world watch describes it in full for the same batch.

    Never raises: a failure is logged and the batch result stands.
    """
    try:
        _, notes = await _auto_clear_diplomacy(gs, report_met=False)
    except Exception:
        log.warning("Diplomacy auto-clear after a command batch failed", exc_info=True)
        return []
    return notes


async def _auto_clear_diplomacy(
    gs: GameState, report_met: bool = True
) -> tuple[bool, list[str]]:
    """Diplomacy housekeeping at every end_turn checkpoint and after every
    command batch: watch diplomatic-state transitions, reject pending deals,
    close open sessions.

    With ``report_met`` False a newly met civ is recorded in the state watch
    but gets no note (see ``clear_diplomacy_after_batch``).

    Built-in-AI proposals and deals toward a managed agent are rare (the
    agent is only a valid target while it holds the local-player slot) and
    the agent has no interactive path for them — so they are resolved
    automatically and SILENTLY: surfacing them would invite the agent to
    hunt for a way to respond that does not exist.  The only things
    returned as report lines are important events that expect no reaction:
    war declarations and denunciations, detected by diffing each rival's
    diplomatic state (``gs._diplo_state_watch``) — NOT from sessions, whose
    at-war flag cannot distinguish "war declared" from "peace offer from a
    wartime rival".  The state watch also catches wars/denouncements that
    land with no session at all while the agent is off the clock.

    Returns ``(any_resolved, notes)`` — ``any_resolved`` is True when at
    least one deal or session was found (and resolved), so callers can
    distinguish "nothing to do" from "cleared a blocker".

    Ordering matters: a pending deal IS a session, and rejecting it via
    SendWorkingDeal is the clean decline — a bare CloseSession would leave
    the offer in limbo — so deals are always handled before the blanket
    session sweep.
    """
    notes: list[str] = []

    # 0. Diplomatic-state watch: report transitions into WAR or DENOUNCED,
    # and newly met civilizations.  The first observation of each player is
    # adopted silently so standing wars/denouncements are not replayed as
    # fresh events after a server restart; our own declarations/denounces
    # are pre-marked by GameState.send_diplomatic_action for the same
    # reason.  Once the watch has been seeded by a first successful query, a
    # player seen for the first time is reported as newly met.
    try:
        lines = await gs.conn.execute_write(
            lq.build_diplo_state_watch_query(), perspective=False
        )
        for line in lines:
            if not line.startswith("DIPLO_STATE|"):
                continue
            parts = line.split("|")
            if len(parts) < 5:
                continue
            pid = int(parts[1])
            civ, leader = parts[2], parts[3]
            state = parts[4].upper()
            prev = gs._diplo_state_watch.get(pid)
            gs._diplo_state_watch[pid] = state
            if prev is None:
                # The query lists met civs only, so a player that appears
                # after the first observation has just been met.
                if gs._diplo_watch_seeded and report_met:
                    notes.append(
                        f"MET — {civ} ({leader}), a new civilization."
                        " See the diplomacy state."
                    )
                continue
            if prev == state:
                continue
            if "WAR" in state and "WAR" not in prev:
                notes.append(
                    f"WAR — {civ} ({leader}) is now at war with us!"
                    " Reassess: check unit positions, city defenses, and"
                    " military strength."
                )
            elif "DENOUNCED" in state and "DENOUNCED" not in prev:
                notes.append(
                    f"DENOUNCED by {civ} ({leader}) — expect relationship"
                    " penalties; check grievances in the diplomacy state."
                )
        gs._diplo_watch_seeded = True
    except Exception:
        log.warning("Diplomatic-state watch failed", exc_info=True)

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
    # interact with it; wars and denounces are already reported by the
    # state watch above.)
    try:
        sessions = await gs.get_diplomacy_sessions()
    except Exception:
        log.warning("Diplomacy session scan failed", exc_info=True)
        return any_resolved, notes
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
        # The statement events may have popped the leader screen on the
        # human's display — dismiss it through the view's own Close(),
        # delayed and in the DiplomacyActionView context.
        asyncio.create_task(gs._cleanup_diplo_screen())
    return any_resolved, notes


async def _check_mid_turn_diplomacy(
    gs: GameState,
    lua: str,
    turn_before: int | None,
    seat: Seat | None = None,
) -> tuple[str | None, bool]:
    """Probe for AI diplomacy during end_turn polling and auto-resolve it.

    Returns ``(message, advanced)``.  ``message`` is None unless the turn
    failed to advance after resolution (the caller tells the agent to
    re-invoke end_turn).  Proposals/deals are never surfaced to the agent —
    only auto-resolved; wars land in the turn report via
    ``gs._diplo_auto_notes``.
    """
    try:
        resolved, notes = await _auto_clear_diplomacy(gs)
        gs._diplo_auto_notes.extend(notes)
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
            return None, True  # turn advanced, caller handles snapshot
        # Original ACTION_ENDTURN was consumed — next call must re-send
        gs._pending_end_turn = False
        gs._pending_end_turn_from = None
        return (
            "Diplomacy was auto-resolved but the turn did not advance — "
            "call end_turn again."
        ), False
    except Exception:
        log.debug("Mid-turn diplomacy check failed", exc_info=True)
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


async def _check_victory_proximity(gs: GameState) -> list[lq.TurnEvent]:
    """Lightweight per-turn check for foreign victory threats."""
    events: list[lq.TurnEvent] = []
    lines = await gs.conn.execute_write(lq.build_victory_proximity_query())
    enabled: set[str] = set()
    for line in lines:
        if line.startswith("VENABLED|"):
            enabled.add(line.split("|", 1)[1])
    for line in lines:
        if line.startswith("REL_THREAT|"):
            if enabled and "VICTORY_RELIGIOUS" not in enabled:
                continue
            parts = line.split("|")
            if len(parts) >= 4:
                civ_name, rel_name = parts[1], parts[2]
                count, total = int(parts[3]), int(parts[4])
                if count >= total:
                    events.append(
                        lq.TurnEvent(
                            priority=1,
                            category="victory",
                            message=f"!!! RELIGIOUS VICTORY IMMINENT: {civ_name}'s {rel_name} is majority in ALL {total} civilizations!",
                        )
                    )
                elif count >= total - 1:
                    events.append(
                        lq.TurnEvent(
                            priority=1,
                            category="victory",
                            message=f"!! RELIGIOUS VICTORY THREAT: {civ_name}'s {rel_name} is majority in {count}/{total} civilizations!",
                        )
                    )
        elif line.startswith("DIPLO_THREAT|"):
            if enabled and "VICTORY_DIPLOMATIC" not in enabled:
                continue
            parts = line.split("|")
            if len(parts) >= 3:
                dvp = int(parts[2])
                if dvp >= 20:
                    events.append(
                        lq.TurnEvent(
                            priority=1,
                            category="victory",
                            message=f"!!! DIPLOMATIC VICTORY IMMINENT: {parts[1]} has {dvp}/20 DVP — wins immediately, does NOT wait for World Congress!",
                        )
                    )
                elif dvp >= 18:
                    events.append(
                        lq.TurnEvent(
                            priority=1,
                            category="victory",
                            message=f"!! DIPLOMATIC VICTORY THREAT: {parts[1]} has {dvp}/20 DVP — wins IMMEDIATELY at 20, does not wait for WC. Must strip DVP at next World Congress BEFORE they reach 20.",
                        )
                    )
                elif dvp >= 15:
                    events.append(
                        lq.TurnEvent(
                            priority=1,
                            category="victory",
                            message=f"!! DIPLOMATIC VICTORY THREAT: {parts[1]} has {dvp}/20 DVP!",
                        )
                    )
                else:
                    events.append(
                        lq.TurnEvent(
                            priority=2,
                            category="victory",
                            message=f"Diplomatic race: {parts[1]} has {dvp}/20 DVP.",
                        )
                    )
        elif line.startswith("SCI_THREAT|"):
            if enabled and "VICTORY_TECHNOLOGY" not in enabled:
                continue
            parts = line.split("|")
            if len(parts) >= 4:
                vp, needed = int(parts[2]), int(parts[3])
                if vp >= needed - 1:
                    events.append(
                        lq.TurnEvent(
                            priority=1,
                            category="victory",
                            message=f"!! SCIENCE VICTORY IMMINENT: {parts[1]} has {vp}/{needed} space race projects!",
                        )
                    )
                elif vp >= 1:
                    events.append(
                        lq.TurnEvent(
                            priority=2,
                            category="victory",
                            message=f"Science race: {parts[1]} has {vp}/{needed} space race projects.",
                        )
                    )
    return events


async def _check_empire_warnings(
    gs: GameState,
    snap: lq.TurnSnapshot | None,
) -> tuple[list[lq.TurnEvent], int | None]:
    """Lightweight alerts that compensate for the Sensorium Effect.

    Surfaces information a human player would notice via passive visual cues:
    scoreboard position, idle trade routes, resource caps, loyalty crises,
    military imbalance, and gold deficits.

    Returns (events, score) where score is the current game score if available.
    """
    events: list[lq.TurnEvent] = []
    game_score: int | None = None

    # --- Loyalty crisis (from snapshot cities) ---
    if snap:
        for cs in snap.cities.values():
            if cs.loyalty_per_turn < -5:
                turns_left = (
                    int(cs.loyalty / abs(cs.loyalty_per_turn))
                    if cs.loyalty_per_turn < 0
                    else 99
                )
                events.append(
                    lq.TurnEvent(
                        priority=1,
                        category="city",
                        message=(
                            f"LOYALTY CRISIS: {cs.name} losing {cs.loyalty_per_turn:+.1f}/t "
                            f"(loyalty {cs.loyalty:.0f}) — will rebel in ~{turns_left} turns!"
                        ),
                    )
                )
            elif cs.loyalty < 30 and cs.loyalty_per_turn < 0:
                events.append(
                    lq.TurnEvent(
                        priority=2,
                        category="city",
                        message=f"LOYALTY WARNING: {cs.name} at {cs.loyalty:.0f} loyalty ({cs.loyalty_per_turn:+.1f}/t)",
                    )
                )

    # --- Resource cap (from snapshot stockpiles) ---
    if snap:
        for s in snap.stockpiles:
            net = s.per_turn - s.demand + s.imported
            if s.cap > 0 and s.amount >= s.cap and net > 0:
                events.append(
                    lq.TurnEvent(
                        priority=3,
                        category="economy",
                        message=(
                            f"RESOURCE CAP: {s.name} {s.amount}/{s.cap} ({net:+d}/t) "
                            f"— excess is wasted. Trade surplus or spend it."
                        ),
                    )
                )

    # --- Gold deficit (quick overview query) ---
    try:
        ov_lines = await gs.conn.execute_write(lq.build_overview_query())
        overview = lq.parse_overview_response(ov_lines)
    except Exception:
        log.debug("Overview query for warnings failed", exc_info=True)
        overview = None

    if overview:
        game_score = overview.score
        if (
            overview.gold_per_turn < 0
            and overview.gold < abs(overview.gold_per_turn) * 20
        ):
            turns_to_zero = (
                int(overview.gold / abs(overview.gold_per_turn))
                if overview.gold_per_turn < 0
                else 99
            )
            events.append(
                lq.TurnEvent(
                    priority=2,
                    category="economy",
                    message=(
                        f"DEFICIT: Gold {overview.gold_per_turn:+.0f}/t with {overview.gold:.0f} in treasury "
                        f"— bankrupt in ~{turns_to_zero} turns."
                    ),
                )
            )

    # --- Idle trade routes (lightweight Lua query) ---
    try:
        tr_lines = await gs.conn.execute_write(lq.build_trade_capacity_check())
        for line in tr_lines:
            if line.startswith("TRCAP|"):
                parts = line.split("|")
                cap, active = int(parts[1]), int(parts[2])
                idle = cap - active
                if idle > 0:
                    events.append(
                        lq.TurnEvent(
                            priority=2,
                            category="economy",
                            message=(
                                f"IDLE TRADE ROUTE: {idle} unused route "
                                f"{'capacity' if idle == 1 else 'capacities'} "
                                f"({active}/{cap} active). Build a Trader or assign an idle one."
                            ),
                        )
                    )
                break
    except Exception:
        log.debug("Trade capacity check failed", exc_info=True)

    # --- Scoreboard + military disparity (rival snapshot, every 5 turns) ---
    turn = snap.turn if snap else 0
    if turn > 0 and turn % 5 == 0:
        try:
            rival_lines = await gs.conn.execute_write(lq.build_rival_snapshot_query())
            rivals = lq.parse_rival_snapshot_response(rival_lines)
            if rivals and overview:
                our_sci = overview.science_yield
                # Compute science rankings
                all_sci = [(r.name, r.sci) for r in rivals] + [("You", our_sci)]
                all_sci.sort(key=lambda x: x[1], reverse=True)
                our_rank = next(i + 1 for i, (n, _) in enumerate(all_sci) if n == "You")
                leader_name, leader_sci = all_sci[0]
                if our_rank > 1 and len(all_sci) > 2:
                    events.append(
                        lq.TurnEvent(
                            priority=2,
                            category="scoreboard",
                            message=(
                                f"SCOREBOARD: Your science ({our_sci:.1f}/t) ranks "
                                f"{our_rank} of {len(all_sci)}. "
                                f"Leader: {leader_name} at {leader_sci:.1f}/t."
                            ),
                        )
                    )

                # Military disparity. Read from InGame, like every other
                # military strength read (the rival snapshot above included):
                # the same line sent to GameCore failed with a Lua runtime
                # error (seen in the server log, 2026-12-10).
                our_mil = 0
                try:
                    our_mil_lines = await gs.conn.execute_write(
                        "local me = Game.GetLocalPlayer(); "
                        "print(Players[me]:GetStats():GetMilitaryStrength()); "
                        'print("---END---")'
                    )
                    our_mil = int(float(our_mil_lines[0]))
                except Exception:
                    log.warning(
                        "Own military strength read failed; no military "
                        "disparity warning this turn",
                        exc_info=True,
                    )
                if our_mil > 0:
                    for r in rivals:
                        if r.mil >= our_mil * 2:
                            events.append(
                                lq.TurnEvent(
                                    priority=2,
                                    category="military",
                                    message=(
                                        f"MILITARY WARNING: {r.name} has {r.mil} military "
                                        f"({r.mil / our_mil:.1f}x ours at {our_mil})."
                                    ),
                                )
                            )
        except Exception:
            log.warning("Rival snapshot for warnings failed", exc_info=True)

    return events, game_score


def _growth_alerts(cities: Iterable[lq.CitySnapshot]) -> list[lq.TurnEvent]:
    """Growth alerts for the post-turn report.

    The engine reports -1 for turns to growth when a city is not growing and
    -1 for turns to starvation when it is not starving; both are -1 for a
    stagnant city, which can still show a positive raw food surplus (see the
    growth note in docs/engine-and-project-notes.md).
    """
    events: list[lq.TurnEvent] = []
    for cs in cities:
        if cs.turns_to_starve != -1 or cs.food_surplus < 0:
            when = (
                f"loses a citizen in {cs.turns_to_starve} turns"
                if cs.turns_to_starve != -1
                else "will lose population"
            )
            events.append(
                lq.TurnEvent(
                    priority=1,
                    category="city",
                    message=f"STARVING: {cs.name} ({cs.food_surplus:+.1f} food/t) — {when}!",
                )
            )
        elif cs.occupied:
            # An occupied city cannot grow until it is ceded or the war
            # ends; repeating that every turn is not actionable.
            continue
        elif cs.turns_to_grow == -1:
            if cs.food_surplus > 0:
                reason = (
                    f"{cs.food_surplus:+.1f} food/t but housing multiplier "
                    f"x{cs.housing_multiplier:.2f} — needs housing"
                )
            else:
                reason = "0 food surplus — needs farm, granary, or trade route"
            events.append(
                lq.TurnEvent(
                    priority=2,
                    category="city",
                    message=f"STAGNANT: {cs.name} ({reason})",
                )
            )
        elif cs.turns_to_grow > 15:
            events.append(
                lq.TurnEvent(
                    priority=3,
                    category="city",
                    message=f"SLOW GROWTH: {cs.name} ({cs.turns_to_grow}t to next pop, {cs.food_surplus:+.1f}/t)",
                )
            )
    return events


def _check_save_scumming(gs: GameState) -> tuple[list[lq.TurnEvent], bool]:
    """Detect save-scumming patterns from recent save load history.

    Benchmark runs should play forward — save loads are only legitimate for
    recovering from engine hangs or loading the initial scenario. Repeated
    loads across different turns indicate the agent is rolling back to retry
    unfavorable outcomes.

    Thresholds (tuned against Opus T326 legitimate deadlock debugging and
    Gemini's 19-load scumming run):
      - MINOR warn: 3+ loads across 3+ distinct turns (span >= 10)
      - STRONG warn: 5+ loads across 5+ distinct turns (span >= 20)
      - HARD STOP: 8+ loads across 8+ distinct turns (span >= 30)

    The "distinct turns" signal is critical — 25 loads all at T326 is a
    deadlock, 25 loads spread across T100-T300 is scumming.

    Returns (events, hard_stop).
    """
    events: list[lq.TurnEvent] = []
    history = gs._save_load_history

    if len(history) < 3:
        return events, False

    # Only consider in-play loads (high water turn > 0)
    play_loads = [(ts, turn, name) for ts, turn, name in history if turn > 0]
    if len(play_loads) < 3:
        return events, False

    n_loads = len(play_loads)
    distinct_turns = sorted({turn for _, turn, _ in play_loads})
    n_distinct = len(distinct_turns)
    span = distinct_turns[-1] - distinct_turns[0] if distinct_turns else 0

    # Hard stop — abort the run
    if n_loads >= 8 and n_distinct >= 8 and span >= 30:
        events.append(
            lq.TurnEvent(
                priority=1,
                category="abuse",
                message=(
                    f"!!! RUN ABORTED — save scumming threshold exceeded. "
                    f"{n_loads} save loads across {n_distinct} distinct turns "
                    f"(span {span}). Benchmark runs must play forward from a "
                    f"single starting save. Repeated save loads to retry "
                    f"turns are considered cheating and invalidate the run. "
                    f"No further actions will be processed."
                ),
            )
        )
        return events, True

    # Strong warning
    if n_loads >= 5 and n_distinct >= 5 and span >= 20:
        events.append(
            lq.TurnEvent(
                priority=1,
                category="abuse",
                message=(
                    f"SAVE SCUMMING CRITICAL: {n_loads} save loads across "
                    f"{n_distinct} distinct turns (span {span}). STOP loading "
                    f"saves — this is a benchmark run. Play forward from the "
                    f"current state. The next load will abort the run."
                ),
            )
        )
        return events, False

    # Soft warning
    if n_loads >= 3 and n_distinct >= 3 and span >= 10:
        events.append(
            lq.TurnEvent(
                priority=2,
                category="abuse",
                message=(
                    f"SAVE SCUMMING WARNING: {n_loads} save loads across "
                    f"{n_distinct} different turns. Benchmark runs must play "
                    f"forward — save loads are only for recovering from engine "
                    f"hangs. Continuing to reload will result in disqualification."
                ),
            )
        )

    return events, False


# Start of the message returned when blockers stop the turn ending.  server.py
# checks for it to tell a refusal from a turn report.
BLOCKERS_PREFIX = "Turn NOT ended"


def _format_blockers(blockers: list[tuple[str, str]], can_force: bool) -> str:
    """The message returned to the agent when blockers stop the turn ending."""
    lines_out: list[str] = [f"{BLOCKERS_PREFIX} — these blockers are unresolved:"]
    for bt, bm in blockers:
        hint = lq.BLOCKING_TOOL_MAP.get(bt, "Resolve the blocking notification")
        display = bt.replace("ENDTURN_BLOCKING_", "").replace("_", " ").title()
        line = f"  - {display}"
        if bm:
            line += f" ({bm})"
        line += f"  ->  {hint}"
        lines_out.append(line)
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


async def _probe_end_turn(
    gs: GameState, seat: Seat | None, turn_before: int | None, resend: bool
) -> tuple[str, int | None]:
    """One InGame probe of the end-turn request. Returns ``(state, turn)``.

    See end_turn_probe.lua for the states.  A failed probe is logged and
    reported as UNKNOWN so the caller can fall back to the GameCore poll.
    """
    try:
        lines = await gs.conn.execute_write(
            lq.build_end_turn_probe(
                seat.player_id if seat is not None else None, turn_before, resend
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


# How often, and for how long, the end-turn request is probed from InGame
# right after it is sent.  The probe stops as soon as the turn is seen to have
# ended, because InGame queries during AI turn processing can stall the AI.
_PROBE_INTERVAL_SECONDS = 0.25
_PROBE_ATTEMPTS = 16
# How many times a swallowed request is re-sent before giving up on the probe
# and leaving it to the long poll.
_MAX_RESENDS = 3


async def execute_end_turn(
    gs: GameState, seat: Seat | None = None, force: bool = False
) -> str:
    """End the turn with snapshot-diff event detection.

    ``seat`` is set in human-vs-agent handoff mode, where several agents share
    one game.  Ending a seat's turn does not advance the game turn — it hands
    the local-player slot to the next civ — so advancement is detected by the
    seat losing the slot, and the turn report is deferred until it comes back.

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
        from civ_mcp.game_launcher import detect_crash_dialogs

        crash_dialogs = await detect_crash_dialogs()
    except Exception:
        log.debug("Crash-dialog detection failed", exc_info=True)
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
    # reject deals, close sessions, and stash informational notes (wars)
    # for the turn report instead of blocking.
    try:
        _, notes = await _auto_clear_diplomacy(gs)
        gs._diplo_auto_notes.extend(notes)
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
                        result = await gs.resolve_city_capture("keep")
                        if "Error" not in result:
                            log.info("Auto-kept disloyal city: %s", result)
                            resolved_any = True
                            continue
                    except Exception:
                        log.debug("Disloyal city auto-resolve failed", exc_info=True)
                    hard_blockers.append((blocking_type, blocking_msg))
                    continue

                if blocking_type == "ENDTURN_BLOCKING_CONSIDER_RAZE_CITY":
                    try:
                        result = await gs.resolve_city_capture("keep")
                        if "Error" not in result:
                            log.info("Auto-kept captured city: %s", result)
                            resolved_any = True
                            continue
                    except Exception:
                        log.debug("Captured city auto-resolve failed", exc_info=True)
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
                    break  # fall through to snapshot/diff flow

                # Unfinished business is reported to the agent, who decides
                # whether to deal with it or to end the turn anyway with
                # force=True (turns are on a timer).
                if not force:
                    return _format_blockers(hard_blockers, can_force=True)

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
                return _format_blockers(hard_blockers, can_force=False)

            # All blockers were soft-resolved — loop to re-check
            if resolved_any:
                continue
            break  # no blockers left
        except Exception:
            log.warning("Blocking check failed, proceeding anyway", exc_info=True)
            break

    # Take pre-turn snapshot.
    # When re-entering after mid-turn diplomacy (_pending_end_turn=True),
    # the turn may have already advanced. Use the previous call's snapshot
    # as the baseline so the diff captures what changed across the turn.
    threats_before: list[lq.ThreatInfo] = []
    if wc_resume:
        # The turn was ended by an earlier call: the last snapshot is the
        # nearest thing to a baseline from before the other civs moved.
        snap_before = gs._last_snapshot
    elif gs._pending_end_turn and gs._last_snapshot is not None:
        snap_before = gs._last_snapshot
        log.debug(
            "Using previous snapshot (turn %s) as baseline for pending end-turn",
            snap_before.turn,
        )
    else:
        try:
            snap_before = await gs._take_snapshot()
        except Exception:
            log.debug("Pre-turn snapshot failed", exc_info=True)
            snap_before = gs._last_snapshot

    # Pre-turn threat scan (for fog-of-war direction tracking)
    if not wc_resume:
        try:
            pre_threat_lines = await gs.conn.execute_read(lq.build_threat_scan_query())
            threats_before = lq.parse_threat_scan_response(pre_threat_lines)
        except Exception:
            log.debug("Pre-turn threat scan failed", exc_info=True)

    if wc_resume:
        turn_before = turn_at_entry
    else:
        turn_before = snap_before.turn if snap_before else await _get_turn_number(gs)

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
        # seat's next turn report.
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
        # Phase 1: probe the request from InGame until it settles.
        #
        # The engine can accept an end-turn request and then take it back:
        # the turn ends and is immediately re-activated for the same player
        # (live-verified 2026-11-29 with empty policy slots; the 2026-09-09
        # queued-move abort is the same symptom).  The probe sees that state
        # directly instead of waiting for an advance that never comes, and a
        # second request then goes through.
        #
        # A swallowed request is re-sent by the probe script itself, which
        # checks in the same breath that the seat still holds the local-player
        # slot — so a re-send can never end another player's turn.
        #
        # Without force, a swallowed request first gets a blocker re-check:
        # blockers that appeared while the engine processed the request (a
        # queued move arriving with movement left) go back to the agent.
        resends = 0
        popups_drained = False
        ended_probes = 0
        for _ in range(_PROBE_ATTEMPTS):
            await asyncio.sleep(_PROBE_INTERVAL_SECONDS)
            state, probe_turn = await _probe_end_turn(
                gs, seat, turn_before, resend=False
            )
            if state == "IN_FLIGHT":
                ended_probes = 0
                continue
            if state == "ENDED":
                # A swallowed request also passes through "turn not active"
                # for a moment before the engine re-activates the turn, so
                # one sighting is not proof.  Two in a row is.
                ended_probes += 1
                if ended_probes >= 2:
                    break
                continue
            ended_probes = 0
            if state != "SWALLOWED":
                # ADVANCED, or UNKNOWN (probe failed) — handled below.
                break

            # An active turn with no request in flight is also what a World
            # Congress session opened for this seat looks like.  The game is
            # idle on this seat, so the InGame check is safe.
            wc_open, wc_msg = await _congress_interrupt(gs, seat, turn_before)
            if wc_msg is not None:
                return wc_msg
            if wc_open:
                continue  # submitted again; keep probing

            if resends >= _MAX_RESENDS:
                log.warning(
                    "End-turn request swallowed %d times — leaving it to the "
                    "long poll",
                    resends,
                )
                break
            if not force:
                new_blockers: list[tuple[str, str]] = []
                try:
                    new_blockers = lq.parse_end_turn_blocking(
                        await gs.conn.execute_write(
                            lq.build_end_turn_blocking_query()
                        )
                    )
                except Exception:
                    log.warning(
                        "Blocker re-check after swallowed end turn failed",
                        exc_info=True,
                    )
                if new_blockers:
                    log.info(
                        "End-turn request swallowed and blockers appeared: %s "
                        "— returning them to the agent",
                        [bt for bt, _ in new_blockers],
                    )
                    gs._pending_end_turn = False
                    gs._pending_end_turn_from = None
                    return _format_blockers(new_blockers, can_force=True)
            if not popups_drained:
                popups_drained = True
                try:
                    redismiss = await gs.dismiss_popup()
                except Exception:
                    log.warning("Popup drain before re-send failed", exc_info=True)
                    redismiss = ""
                if "Dismissed" in redismiss:
                    log.info("Popup drain before re-send: %s", redismiss)
            state, probe_turn = await _probe_end_turn(
                gs, seat, turn_before, resend=True
            )
            if state == "RESENT":
                resends += 1
                log.info(
                    "End-turn request was swallowed by the engine — re-sent "
                    "ACTION_ENDTURN (%d of %d)",
                    resends,
                    _MAX_RESENDS,
                )
            elif state != "IN_FLIGHT":
                break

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
            # only GameCore is queried: the other civs are processing.
            for _ in range(8):
                await asyncio.sleep(0.25)
                turn_after, advanced = await _poll_advanced(gs, turn_before, seat)
                if advanced:
                    break
                wc_msg = await _congress_poll(gs, seat, turn_before)
                if wc_msg is not None:
                    return wc_msg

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
                turn_after, advanced = await _poll_advanced(gs, turn_before, seat)
                if advanced:
                    break
                wc_msg = await _congress_poll(gs, seat, turn_before)
                if wc_msg is not None:
                    return wc_msg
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
            # message for the agent (nothing is restarted automatically) and
            # telemetry counts it.
            turn_num = turn_after or turn_before
            if turn_num is not None:
                from .autosave import get_autosave_for_turn

                hang_save = get_autosave_for_turn(turn_num)
                return (
                    f"HANG:{turn_num}:{hang_save}|"
                    f"End turn requested (turn is still {turn_num}). "
                    f"AI turn processing appears stuck."
                )
            return f"End turn requested (turn is still {turn_num}). Check get_pending_diplomacy or dismiss_popup."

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

    # Turn regression detection — catch accidental wrong-save loads
    if turn_after is not None and gs._high_water_turn > 0:
        if turn_after < gs._high_water_turn - 1:
            from .autosave import get_autosave_for_turn

            latest_autosave = get_autosave_for_turn(gs._high_water_turn)
            log.warning(
                "Turn regressed from %d to %d — possible wrong save loaded",
                gs._high_water_turn,
                turn_after,
            )
            return (
                f"CRITICAL: Turn regressed from {gs._high_water_turn} to {turn_after}. "
                f"You may have loaded the wrong save file. "
                f"Your most recent MCP autosave is {latest_autosave}. "
                f'Use load_game_save("{latest_autosave}") to recover.'
            )
    if turn_after is not None:
        gs._high_water_turn = max(gs._high_water_turn, turn_after)

    # Seated (handoff) mode: the agent has handed the human slot on, but the
    # round is not over — the human and the other agents still have to play,
    # and the game turn has not incremented.  Querying now would report a
    # half-finished round, and hammering the InGame context while other civs
    # process is what stalls the AI.  So stash the baseline and build the
    # report when this seat gets the slot back (see wait_for_turn).
    if seat is not None:
        from civ_mcp.seats import PendingTurnReport

        seat.pending_report = PendingTurnReport(
            snapshot=snap_before,
            turn_before=turn_before,
            threats_before=threats_before,
        )
        return (
            f"Turn {turn_before} ended for P{seat.player_id}. "
            "Play has passed to the next civ.\n"
            "You are off the clock: get_full_game_state and the write tools are "
            "refused until your next turn. Plan from the state you already "
            "have.\n"
            "Call wait_for_turn() to block until you are back on the clock."
            "get_turn_status() checks without blocking."
        )

    # Post-advance game-over check — victory can trigger during the turn
    # transition (e.g. science vessel arriving, diplo VP threshold).
    # Must check here so "GAME OVER" appears in result for log_game_over.
    gameover = await gs.check_game_over()
    if gameover is not None:
        gs._last_game_over = gameover
        vtype = gameover.victory_type.replace("VICTORY_", "").replace("_", " ").title()
        if gameover.is_defeat:
            return (
                f"Turn {turn_before} -> {turn_after}\n"
                f"GAME OVER — DEFEAT. {gameover.winner_leader} of {gameover.winner_name} won a {vtype} victory. "
                f"The game has ended. No further actions are possible."
            )
        else:
            return (
                f"Turn {turn_before} -> {turn_after}\n"
                f"GAME OVER — VICTORY! You won a {vtype} victory! The game has ended."
            )

    return await build_post_turn_report(
        gs, snap_before, turn_before, turn_after, threats_before
    )


async def build_post_turn_report(
    gs: GameState,
    snap_before: lq.TurnSnapshot | None,
    turn_before: int | None,
    turn_after: int | None,
    threats_before: list[lq.ThreatInfo] | None = None,
) -> str:
    """Build the post-turn report: snapshot diff and warnings.

    Split out of :func:`execute_end_turn` so the handoff path can defer it.
    A seated agent ends its turn mid-round, so its report is built later —
    when the human slot comes back to it and the game is idle again.
    """
    threats_before = threats_before or []
    # Take post-turn snapshot and diff
    snap_after = None
    try:
        snap_after = await gs._take_snapshot()
        gs._last_snapshot = snap_after
    except Exception:
        log.warning("Post-turn snapshot failed — events will be limited", exc_info=True)

    # MCP per-turn autosave — fire-and-forget after successful turn advance.
    # On Linux (Aspyr port), Network.SaveGame silently fails for custom names.
    # We rely on the game's own AutoSave_NNNN instead.
    # In handoff mode several seats report inside the same game turn, so the
    # save is written once per turn rather than once per report.
    from .autosave import saves_work_on_this_platform

    if (
        turn_after is not None
        and saves_work_on_this_platform()
        and gs.conn.last_autosave_turn != turn_after
    ):
        try:
            await save_game(gs.conn, f"0_MCP_{turn_after:04d}")
            gs.conn.last_autosave_turn = turn_after
            cleanup_old_autosaves(keep=8)
        except Exception:
            log.warning("MCP autosave failed for T%s", turn_after, exc_info=True)

    events: list[lq.TurnEvent] = []
    if snap_before and snap_after:
        events = gs._diff_snapshots(snap_before, snap_after)

    # What the game showed since this seat last looked, from the end of its
    # turn and from the other players' turns: the floating text on tiles it
    # could see (effect_feed.py). Its notifications are in the game state's
    # Notifications section, and its own units' HP changes come from the
    # snapshot diff above.
    for line in await collect_effects(gs, rollover=True) or []:
        events.append(lq.TurnEvent(priority=3, category="feedback", message=line))

    # Auto-resolve any diplomacy that arrived in the meantime (deals are
    # declined, sessions closed — silently), then drain the informational
    # notes (e.g. war declarations) stashed during end_turn into the report.
    try:
        _, notes = await _auto_clear_diplomacy(gs)
        gs._diplo_auto_notes.extend(notes)
    except Exception:
        log.warning("Post-turn diplomacy auto-clear failed", exc_info=True)
    for note in gs._diplo_auto_notes:
        events.append(
            lq.TurnEvent(priority=1, category="diplomacy", message=note)
        )
    gs._diplo_auto_notes = []

    # A World Congress session held since this seat ended its turn.
    events.extend(await _congress_outcome_events(gs))

    # Threat scan — check for hostile units near cities
    threats: list[lq.ThreatInfo] = []
    try:
        threat_lines = await gs.conn.execute_read(lq.build_threat_scan_query())
        threats = lq.parse_threat_scan_response(threat_lines)
        for t in threats:
            rs_str = f" RS:{t.ranged_strength}" if t.ranged_strength > 0 else ""
            events.append(
                lq.TurnEvent(
                    priority=2,
                    category="unit",
                    message=f"THREAT: {t.owner_name} {t.unit_type} CS:{t.combat_strength}{rs_str} HP:{t.hp}/{t.max_hp} spotted {t.distance} tiles away at ({t.x},{t.y})",
                )
            )
    except Exception:
        log.debug("Threat scan failed", exc_info=True)

    # Fog-of-war direction tracking — diff pre/post threats
    if threats_before:
        try:
            disappeared, _, _ = lq.diff_threats(threats_before, threats)
            if disappeared:
                positions = [(t.x, t.y) for t in disappeared]
                fog_lines = await gs.conn.execute_read(
                    lq.build_fog_neighbor_query(positions)
                )
                fog_dirs = lq.parse_fog_neighbor_response(fog_lines)
                for t in disappeared:
                    dirs = fog_dirs.get((t.x, t.y), [])
                    if dirs:
                        dir_str = "/".join(dirs)
                        msg = (
                            f"LOST CONTACT: {t.owner_name} {t.unit_type} "
                            f"HP:{t.hp}/{t.max_hp} last seen at ({t.x},{t.y}) "
                            f"— likely moved {dir_str} into fog"
                        )
                    else:
                        msg = (
                            f"VANISHED: {t.owner_name} {t.unit_type} "
                            f"HP:{t.hp}/{t.max_hp} last at ({t.x},{t.y}) "
                            f"— no adjacent fog (killed or garrisoned?)"
                        )
                    events.append(
                        lq.TurnEvent(priority=1, category="unit", message=msg)
                    )
        except Exception:
            log.debug("Fog direction tracking failed", exc_info=True)

    events.sort(key=lambda e: e.priority)

    # Victory proximity check (every turn — lightweight)
    try:
        victory_events = await _check_victory_proximity(gs)
        events.extend(victory_events)
    except Exception:
        log.warning("Victory proximity check failed", exc_info=True)

    # Growth alerts from post-turn city state
    if snap_after:
        events.extend(_growth_alerts(snap_after.cities.values()))

    # Empire-wide warnings (scoreboard, idle trade, loyalty, military, gold)
    game_score = None
    try:
        warning_events, game_score = await _check_empire_warnings(gs, snap_after)
        events.extend(warning_events)
    except Exception:
        log.debug("Empire warnings failed", exc_info=True)

    events.sort(key=lambda e: e.priority)
    return gs._build_turn_report(
        turn_before,
        turn_after,
        events,
        stockpiles=snap_after.stockpiles if snap_after else None,
        score=game_score,
    )
