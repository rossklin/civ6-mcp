"""Diplomacy sessions the server opens, and the leader screen they bring up.

Two ways to agree on friendship, a delegation or an embassy:

- :func:`execute_agreement` completes a proposal from the mailbox while its
  target is the local player (the live-verified recipe in
  DIPLO_EXECUTION_PLAN.md §3).
- :func:`await_ai_answer` waits for the built-in AI's answer to a session the
  proposer opened.

Engine state is stale in the script that changed it, and the
DiplomacyActionView takes sessions up asynchronously, so the steps need real
round-trips and delays between them. The timings are module-level so that
tests can zero them.
"""

from __future__ import annotations

import asyncio
import logging
import time

from civ_mcp import handoff
from civ_mcp.connection import GameConnection
from civ_mcp.lua import diplomacy as diplo_lua

log = logging.getLogger(__name__)

# How the three actions are called in texts.
ACTION_LABELS: dict[str, str] = {
    "DECLARE_FRIENDSHIP": "friendship",
    "DIPLOMATIC_DELEGATION": "delegation",
    "RESIDENT_EMBASSY": "embassy",
}

ADOPT_POLL_SECONDS = 0.3
ADOPT_TIMEOUT_SECONDS = 3.0
EFFECT_SETTLE_SECONDS = 0.5
# Between closing a session and closing the leader screen. Doing both at once
# leaves a stale ms_ActiveSessionID that swallows the next session's statement
# (live-observed).
TEARDOWN_SETTLE_SECONDS = 0.5
# How long the leader screen may take to come up for a session, and the pause
# between two looks.
SCREEN_TIMEOUT_SECONDS = 2.0
SCREEN_POLL_SECONDS = 0.2
# The built-in AI's answer. Once the view has taken the session up the AI has
# answered; the settle time lets a possibly stale effect read catch up before
# a missing effect counts as a rejection.
AI_ANSWER_POLL_SECONDS = 0.4
AI_ANSWER_TIMEOUT_SECONDS = 8.0
AI_REJECT_SETTLE_SECONDS = 1.5


def _line(lines: list[str], marker: str) -> str | None:
    """First reply line starting with ``marker``."""
    return next((l for l in lines if l.startswith(marker)), None)


def _err(lines: list[str]) -> str:
    """The ``ERR:`` payload of a failed step."""
    return next((l[4:] for l in lines if l.startswith("ERR:")), "no result")


# ---------------------------------------------------------------------------
# The leader screen
# ---------------------------------------------------------------------------


async def _wait_for_screen(conn: GameConnection) -> bool:
    """Wait until the leader screen is up. A session's events reach the view on
    later frames, and closing it before that has no effect."""
    deadline = time.monotonic() + SCREEN_TIMEOUT_SECONDS
    while True:
        lines = await conn.execute_in_named_state(
            handoff.DIPLO_SHIM_STATE, diplo_lua.build_leader_screen_up()
        )
        if "LEADER_SCREEN|up" in lines:
            return True
        if time.monotonic() >= deadline:
            return False
        await asyncio.sleep(SCREEN_POLL_SECONDS)


async def _dismiss_screen(conn: GameConnection) -> str:
    """Close the leader screen through the view's own ``Close()``; a note when
    that failed, else "".

    Never with raw hide events: they skip the view's teardown and froze the UI
    live. If ``Close()`` fails the screen is left for the human to close.
    """
    try:
        lines = await conn.execute_in_named_state(
            handoff.DIPLO_SHIM_STATE, handoff.build_dismiss_leader_screen_lua()
        )
    except Exception as e:
        log.warning("Leader screen dismiss failed", exc_info=True)
        return f"leader screen dismiss failed: {e}"
    if _line(lines, "DIPLO_VIEW_DISMISSED") is None:
        log.warning("Leader screen dismiss failed, left open: %s", lines)
        return f"leader screen dismiss failed: {_err(lines)}"
    return ""


async def close_leader_screen(conn: GameConnection) -> None:
    """Close the leader screen that an already closed session brings up. It may
    not come up at all. Failures are logged."""
    try:
        if not await _wait_for_screen(conn):
            log.info("No leader screen came up")
            return
    except Exception:
        log.warning("Leader screen check failed", exc_info=True)
        return
    await asyncio.sleep(TEARDOWN_SETTLE_SECONDS)
    await _dismiss_screen(conn)


async def teardown(conn: GameConnection, from_player: int, to_player: int) -> str:
    """Close the session of a pair of players and the leader screen.

    Best effort: returns a note for the result message when something failed,
    else "".
    """
    notes: list[str] = []
    try:
        await conn.execute_write(
            diplo_lua.build_diplo_close_step(from_player, to_player),
            perspective=False,
        )
    except Exception:
        log.warning("Closing a diplomacy session failed", exc_info=True)
        notes.append("session close failed")
    await asyncio.sleep(TEARDOWN_SETTLE_SECONDS)
    if note := await _dismiss_screen(conn):
        notes.append(note)
    return "" if not notes else f" (teardown issues: {', '.join(notes)})"


async def end_war_declaration(conn: GameConnection, me: int, target: int) -> None:
    """Close what a war declaration leaves open, as soon as it is up: the
    session and the leader screen."""
    try:
        await _wait_for_screen(conn)
    except Exception:
        log.warning("Leader screen check failed", exc_info=True)
    await teardown(conn, target, me)


# ---------------------------------------------------------------------------
# Friendship, delegation, embassy
# ---------------------------------------------------------------------------


async def action_refusal(
    conn: GameConnection, from_player: int, to_player: int, action_name: str
) -> str:
    """Why the game does not allow the action now, "" when it does.

    Read from the *proposer's* diplomacy object, which owns the action's
    validity, whoever is the local player.
    """
    try:
        lines = await conn.execute_write(
            diplo_lua.build_check_diplo_action_validity(
                to_player, action_name, acting_player_id=from_player
            ),
            perspective=False,
        )
    except Exception as e:
        log.warning("Diplomacy validity check failed", exc_info=True)
        return f"validity check failed: {e}"
    return "" if _line(lines, "OK|") is not None else _err(lines)


async def _read_effect(
    conn: GameConnection, from_player: int, to_player: int, action_name: str
) -> tuple[bool, str]:
    """Whether the action has taken effect, and the values that say so.

    It has when the action is no longer valid (it was before). A delegation
    must also be there in the direction the action creates.
    """
    lines = await conn.execute_write(
        diplo_lua.build_diplo_effect_check(from_player, to_player, action_name),
        perspective=False,
    )
    still_valid = _line(lines, "VALID|")
    applied = still_valid == "VALID|false"
    detail = f"still valid: {(still_valid or 'VALID|unknown')[6:]}"
    if action_name == "DIPLOMATIC_DELEGATION":
        applied = applied and "HAS_DELEGATION|true" in lines
        has = (_line(lines, "HAS_DELEGATION|") or "HAS_DELEGATION|unknown")[15:]
        detail += f", delegation there: {has}"
    if state := _line(lines, "STATE|"):
        detail += f", {state}"
    return applied, detail


async def effect_registered(
    conn: GameConnection, from_player: int, to_player: int, action_name: str
) -> bool:
    """:func:`_read_effect` without the detail; False when it cannot be read."""
    try:
        return (await _read_effect(conn, from_player, to_player, action_name))[0]
    except Exception:
        log.warning("Diplomacy effect check failed", exc_info=True)
        return False


async def _view_adopted(conn: GameConnection, sid: int) -> tuple[bool, str]:
    """Has the DiplomacyActionView taken the session up? With the view's
    session state as text for the log."""
    return diplo_lua.parse_diplo_adoption(
        await conn.execute_in_named_state(
            handoff.DIPLO_SHIM_STATE, diplo_lua.build_diplo_adoption_check(sid)
        )
    )


async def prepare(
    conn: GameConnection, from_player: int, to_player: int, action_name: str
) -> tuple[bool, str, int]:
    """Recipe steps 2–6: clear any stale shim flag, stale-close + open the
    session, prime it, send the adoption nudge, then poll until the view has
    taken the session up.

    Must run while *to_player* is the local player.  Returns
    ``(ok, reason, sid)``; ``sid`` is the session id once the open step
    succeeded (also on later failures, so the caller can tear down), -1
    before that.
    """
    enum_key = diplo_lua.DIPLO_ACTION_TO_ENUM.get(action_name)
    if enum_key is None:
        return False, f"{action_name} has no recipe mapping", -1
    session_str = diplo_lua.DIPLO_SESSION_STRING_MAP.get(action_name, action_name)

    # A stale armed flag would make the shim report our own nudge (or any
    # unrelated AddResponse) as the human's answer to an old proposal —
    # always start clear.
    try:
        await conn.execute_in_named_state(
            handoff.DIPLO_SHIM_STATE, handoff.build_clear_diplo_flag_lua()
        )
    except Exception:
        log.warning("Diplo flag pre-clear failed", exc_info=True)

    # Steps 2+3: stale-close + open (InGame context).
    try:
        lines = await conn.execute_write(
            diplo_lua.build_diplo_open_step(from_player, to_player, session_str),
            perspective=False,
        )
    except Exception as e:
        return False, f"session open failed: {e}", -1
    opened = _line(lines, "OK|OPENED|")
    if opened is None:
        return False, f"session open failed: {_err(lines)}", -1
    sid = int(float(opened.split("|", 2)[2]))

    # Step 4: prime via SendAction (applies nothing by itself — it lets the
    # DiplomacyActionView adopt the session once nudged).
    try:
        lines = await conn.execute_write(
            diplo_lua.build_diplo_prime_step(from_player, to_player, enum_key),
            perspective=False,
        )
    except Exception as e:
        return False, f"prime failed: {e}", sid
    if _line(lines, "OK|PRIMED") is None:
        return False, f"prime failed: {_err(lines)}", sid

    # Step 5: adoption nudge (DiplomacyActionView context). Does NOT complete
    # the orphan session — it triggers the statement delivery the view
    # adopts. The shim flag is clear, so this passes through unreported.
    if error := await _respond(conn, sid, to_player):
        return False, f"adoption nudge failed: {error}", sid

    # Step 6: poll ms_ActiveSessionID (DAV context) until the view adopts.
    deadline = time.monotonic() + ADOPT_TIMEOUT_SECONDS
    while True:
        try:
            adopted, state = await _view_adopted(conn, sid)
        except Exception as e:
            return False, f"adoption poll failed: {e}", sid
        if adopted:
            return True, "", sid
        if time.monotonic() >= deadline:
            log.warning(
                "Diplomacy view did not adopt session %s (P%d to P%d, %s) "
                "within %.0fs; last state: %s",
                sid,
                from_player,
                to_player,
                action_name,
                ADOPT_TIMEOUT_SECONDS,
                state or "not reported",
            )
            return False, "diplomacy view did not adopt the session in time", sid
        await asyncio.sleep(ADOPT_POLL_SECONDS)


async def _respond(conn: GameConnection, sid: int, to_player: int) -> str:
    """Send the target's POSITIVE response; what went wrong, or ""."""
    try:
        lines = await conn.execute_in_named_state(
            handoff.DIPLO_SHIM_STATE,
            diplo_lua.build_diplo_response_step(sid, to_player),
        )
    except Exception as e:
        return str(e) or type(e).__name__
    return "" if _line(lines, "OK|RESPONSE_SENT") is not None else _err(lines)


async def execute_agreement(
    conn: GameConnection, from_player: int, to_player: int, action_name: str
) -> tuple[bool, str]:
    """Execute an accepted diplo proposal target-local (recipe steps 1–9).

    Must run while *to_player* is the local player — i.e. at accept time on
    the target's turn, the only moment the engine accepts the completing
    response.  Returns ``(ok, message)`` where ok is decided ONLY by the
    step-8 read of the effect — never by an OK print, which is what masked the
    old proposer-side flow's silent failure.
    """
    if action_name not in diplo_lua.RESPONSEABLE_DIPLO_ACTIONS:
        return False, f"{action_name} is not a response-able action"
    # Step 1: pre-validate.
    refusal = await action_refusal(conn, from_player, to_player, action_name)
    if refusal:
        return False, f"action not valid: {refusal}"
    # Steps 2–6: open, prime, nudge, adoption poll.
    ok, reason, sid = await prepare(conn, from_player, to_player, action_name)
    if not ok:
        if sid >= 0:
            reason += await teardown(conn, from_player, to_player)
        return False, reason

    applied = False
    # Step 7: the completing response (DAV context, from the target).
    if error := await _respond(conn, sid, to_player):
        message = f"completing response failed: {error}"
    else:
        # Step 8: verify in a separate round-trip after the engine settles.
        await asyncio.sleep(EFFECT_SETTLE_SECONDS)
        try:
            applied, detail = await _read_effect(
                conn, from_player, to_player, action_name
            )
            message = (
                "effect verified as applied"
                if applied
                else f"effect did not register ({detail})"
            )
        except Exception as e:
            log.warning("Diplomacy effect check failed", exc_info=True)
            message = f"effect check failed: {e}"
    # Step 9: teardown regardless of outcome (the human's screen shows the
    # leader dialogue during agent turns and must return to the game).
    return applied, message + await teardown(conn, from_player, to_player)


async def await_ai_answer(
    conn: GameConnection, other_player_id: int, action: str, open_result: str
) -> str:
    """Wait for the built-in AI's answer to the session that
    ``build_send_diplo_proposal.lua`` opened, then close it and the leader
    screen. ``open_result`` is that script's result.

    The engine computes the answer on later frames, and there is no Lua-side
    moment to read it, so two things are polled: the effect, and whether the
    DiplomacyActionView has taken the session up. Once it has, the AI's answer
    has been delivered, and a missing effect means that it was negative.
    """
    if not open_result.startswith("SESSION_OPENED"):
        # Validation or session-open failure — already an honest error.
        return open_result
    parts = open_result.split("|")
    try:
        sid, me = int(parts[1]), int(parts[2])
    except (IndexError, ValueError):
        return f"Error: malformed session-open result: {open_result}"
    name = parts[3] if len(parts) > 3 else f"P{other_player_id}"
    what = f"{ACTION_LABELS[action]} proposal"

    applied = adopted = False
    view_state = ""
    deadline = time.monotonic() + AI_ANSWER_TIMEOUT_SECONDS
    while True:
        applied = await effect_registered(conn, me, other_player_id, action)
        if applied:
            break
        if not adopted:
            try:
                adopted, view_state = await _view_adopted(conn, sid)
            except Exception as e:
                log.warning("Diplomacy view check failed", exc_info=True)
                view_state = f"check failed: {e}"
            if adopted:
                deadline = min(deadline, time.monotonic() + AI_REJECT_SETTLE_SECONDS)
        if time.monotonic() >= deadline:
            break
        await asyncio.sleep(AI_ANSWER_POLL_SECONDS)

    note = await teardown(conn, me, other_player_id)
    if applied:
        return f"ACCEPTED|{name} accepted your {what}{note}"
    if adopted:
        return f"REJECTED|{name} declined your {what} (no effect registered){note}"
    # One line for the whole attempt; the polls themselves are silent.
    log.warning(
        "%s to P%d (session %s) got no answer within %.0fs; diplomacy view "
        "state at the last poll: %s",
        action,
        other_player_id,
        sid,
        AI_ANSWER_TIMEOUT_SECONDS,
        view_state or "not reported",
    )
    return (
        f"NO_ANSWER|{name} did not answer within {AI_ANSWER_TIMEOUT_SECONDS:.0f}s — "
        f"the session was closed and no effect registered{note}"
    )
