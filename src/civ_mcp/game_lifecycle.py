"""Game lifecycle — popup dismissal and raw Lua execution."""

from __future__ import annotations

import logging

from civ_mcp import lua as lq
from civ_mcp.connection import GameConnection

log = logging.getLogger(__name__)


async def dismiss_popup(conn: GameConnection) -> str:
    """Dismiss any blocking popup or UI overlay in the game.

    Runs one dismissal pass (see :func:`_dismiss_pass`) repeatedly until a
    pass dismisses nothing.  Popups stack, and only the top-most layer is
    visible (``not IsHidden()``) — the exclusive popup manager hides the
    layers below and reveals each next popup only after the one above it
    closes.  A single pass therefore dismisses at most one layer, which is
    why partial runs left e.g. the Inspiration popup open after the Era
    popup closed — and why an ACTION_ENDTURN sent against a half-drained
    stack is silently swallowed by the engine.
    """
    import asyncio

    dismissed: list[str] = []
    pending_deal = False
    pending_diplomacy = False
    # Consecutive passes that closed nothing while an exclusive popup was
    # still visible at precheck — after a few we accept the stack as
    # drained (the popup's own Lua state can lag the reveal, or the
    # control is stuck visible) and let end_turn's retry/backstops cope.
    stuck_rounds = 0
    for _drain_round in range(10):
        (
            round_dismissed,
            round_deal,
            round_diplomacy,
            exclusive_visible,
        ) = await _dismiss_pass(conn)
        dismissed.extend(round_dismissed)
        pending_deal = pending_deal or round_deal
        pending_diplomacy = pending_diplomacy or round_diplomacy
        if round_dismissed:
            # The next stacked popup may only surface on a later UI frame,
            # or after the engine posts the next popup event following the
            # close — settle so the next pass's visibility checks see it
            # instead of declaring the stack drained one layer early.
            stuck_rounds = 0
            await asyncio.sleep(0.25)
            continue
        if not exclusive_visible:
            break  # full pass dismissed nothing — stack drained
        # An exclusive popup is still visible but this pass closed
        # nothing: its own state usually just hasn't caught up with the
        # reveal yet.  Settle longer and retry before giving up.
        stuck_rounds += 1
        if stuck_rounds >= 3:
            log.warning(
                "dismiss_popup: exclusive popup still visible after %d "
                "unproductive passes — leaving it (dismissed so far: %s)",
                stuck_rounds,
                dismissed,
            )
            break
        await asyncio.sleep(0.75)

    # NOTE: Windows-level crash dialogs (Firaxis Crash Reporter, Unhandled
    # Exception) are deliberately NOT dismissed here — they are the human's
    # to read and act on.  end_turn aborts with a warning when one is
    # detected (crash_dialogs.detect_crash_dialogs).

    if dismissed:
        msg = f"Dismissed: {', '.join(dismissed)}"
        if pending_diplomacy:
            msg += ". Also: diplomacy session active — it is resolved automatically at end_turn."
        if pending_deal:
            msg += " (incoming trade deal pending — it is declined automatically at end_turn)"
        return msg
    if pending_diplomacy:
        return "Diplomacy session active — it is resolved automatically at end_turn."
    if pending_deal:
        return "No popups to dismiss (incoming trade deal pending — it is declined automatically at end_turn)."
    return "No popups to dismiss."


async def _dismiss_pass(conn: GameConnection) -> tuple[list[str], bool, bool, bool]:
    """One dismissal pass over popup/overlay state.

    Three phases (InGame batched dismiss, exclusive-popup state scan,
    probe fallback).  Returns ``(dismissed_names, pending_deal,
    pending_diplomacy, exclusive_visible)`` — the last flag reports
    whether an exclusive-popup control was still visible at precheck even
    if this pass closed nothing (the popup's own Lua state can lag the
    reveal, so callers retry rather than declaring the stack drained).
    See :func:`dismiss_popup`.
    """
    dismissed = []

    # Phase 1: Single batched InGame call — handles most cases in one roundtrip.
    # Covers: diplomacy screens, generic popups, world congress, boosts, etc.
    # NOTE: ExclusivePopupManager popups (NaturalDisaster, NaturalWonder,
    # WonderBuilt, EraComplete, RockBand, ProjectBuilt) are handled ONLY in
    # Phase 2 via Close() in their own Lua state.  Phase 1's SetHide() breaks
    # Phase 2's IsHidden check without releasing the PopupManager lock.
    popup_names = [
        "InGamePopup",
        "GenericPopup",
        "PopupDialog",
        "BoostUnlockedPopup",
        "GreatWorkShowcase",
        "WorldCongressPopup",
        "WorldCongressIntro",
    ]
    checks = []
    for name in popup_names:
        checks.append(
            f'do local c = ContextPtr:LookUpControl("/InGame/{name}") '
            f"if c and not c:IsHidden() then "
            f"  pcall(function() UIManager:DequeuePopup(c) end) "
            f"  pcall(function() Input.PopContext() end) "
            f"  c:SetHide(true) "
            f'  print("DISMISSED|{name}") '
            f"end end"
        )
    # LeaderScene 3D model: SetHide does NOT clear the C++ 3D viewport.
    # Must fire Events.HideLeaderScreen() to unload the 3D leader model.
    # Skipped while DiplomacyActionView is visible — the view owns the
    # leader-screen lifecycle there (its own Close() unloads the model),
    # and yanking the 3D scene out from under it is what unbalances the
    # bulk-hide bookkeeping.
    checks.append(
        'do local ls = ContextPtr:LookUpControl("/InGame/LeaderScene") '
        'local dav = ContextPtr:LookUpControl("/InGame/DiplomacyActionView") '
        "if ls and not ls:IsHidden() and (not dav or dav:IsHidden()) then "
        "  pcall(function() Events.HideLeaderScreen() end) "
        "  ls:SetHide(true) "
        '  print("DISMISSED|LeaderScene") '
        "end end"
    )
    # Diplomacy screens: report only, do NOT close sessions.
    # Force-closing sessions via DiplomacyManager.CloseSession() bypasses
    # the C++ engine's session lifecycle callbacks, leaving the AI diplomacy
    # subsystem in an inconsistent state that causes turn processing hangs
    # (confirmed across Games 1-5).  Use respond_to_diplomacy() instead.
    checks.append(
        'do local dv = ContextPtr:LookUpControl("/InGame/DiplomacyActionView") '
        "if dv and not dv:IsHidden() then "
        '  print("PENDING|DiplomacyActionView") '
        "end end"
    )
    # NOTE: DiplomacyDealView is NOT dismissed here — it represents an
    # incoming trade deal offer that the agent must accept/reject via
    # get_pending_trades + respond_to_trade.  Dismissing it silently kills
    # the offer (e.g. incoming delegations from other civs).
    checks.append(
        'do local ddv = ContextPtr:LookUpControl("/InGame/DiplomacyDealView") '
        "if ddv and not ddv:IsHidden() then "
        '  print("PENDING|DiplomacyDealView") '
        "end end"
    )
    # Camera reset for cinematic mode
    checks.append(
        "local mode = UI.GetInterfaceMode() "
        "if mode == InterfaceModeTypes.CINEMATIC then "
        '  pcall(function() UI.ClearTemporaryPlotVisibility("NaturalDisaster") end) '
        '  pcall(function() UI.ClearTemporaryPlotVisibility("NaturalWonder") end) '
        "  pcall(function() Events.StopAllCameraAnimations() end) "
        "  pcall(function() UILens.RestoreActiveLens() end) "
        "  UI.SetInterfaceMode(InterfaceModeTypes.SELECTION) "
        '  print("DISMISSED|cinematic_camera") '
        "end"
    )
    pending_deal = False
    pending_diplomacy = False
    try:
        lua = " ".join(checks) + f' print("{lq.SENTINEL}")'
        lines = await conn.execute_write(lua)
        for line in lines:
            if line.startswith("DISMISSED|"):
                dismissed.append(line.split("|", 1)[1])
            elif line.startswith("PENDING|"):
                if "DiplomacyDealView" in line:
                    pending_deal = True
                elif "DiplomacyActionView" in line:
                    pending_diplomacy = True
    except Exception as e:
        log.debug("Phase 1 dismiss failed: %s", e)

    # Pre-check: single InGame call to detect visible ExclusivePopupManager
    # popups.  Phase 2 scans ~30 Lua states individually (~450ms each = ~13.5s)
    # to find these.  This pre-check costs one round-trip (~500ms) and skips
    # Phase 2+3 entirely when no ExclusivePopups are active (>99% of calls).
    exclusive_popup_names = [
        "TechCivicCompletedPopup",
        "NaturalWonderPopup",
        "NaturalDisasterPopup",
        "WonderBuiltPopup",
        "EraCompletePopup",
        "HistoricMoments",
        "MomentPopup",
        "ProjectBuiltPopup",
        "RockBandPopup",
        "RockBandMoviePopup",
    ]
    any_exclusive_visible = False
    try:
        precheck_lua = (
            " ".join(
                f'do local c = ContextPtr:LookUpControl("/InGame/{n}") '
                f'if c and not c:IsHidden() then print("EXCL_VISIBLE") end end'
                for n in exclusive_popup_names
            )
            + f' print("{lq.SENTINEL}")'
        )
        precheck_lines = await conn.execute_write(precheck_lua)
        any_exclusive_visible = any("EXCL_VISIBLE" in l for l in precheck_lines)
    except Exception as e:
        log.debug("ExclusivePopup pre-check failed (will run Phase 2): %s", e)
        any_exclusive_visible = True  # fail-open: scan if pre-check errors

    if any_exclusive_visible:
        log.info("ExclusivePopup visible — running Phase 2 state scan")

        # Phase 2: Close ExclusivePopupManager popups in their own Lua states.
        # These need Close() in their OWN state to release the engine lock —
        # Phase 1's SetHide() does NOT release this lock.
        # Exact state names only: keyword matching ("Popup") also caught
        # non-game contexts such as the multiplayer InvitePopup, whose
        # Close() never hides it — the drain loop then hammered it 20
        # times per call and logged an entry for every hit.
        popup_states = {
            idx: n
            for idx, n in conn.lua_states.items()
            if n in exclusive_popup_names
        }
        log.debug("Phase 2 popup states: %s", popup_states)
        for state_idx, name in popup_states.items():
            # Loop to drain the ExclusivePopupManager's engine queue —
            # each Close() pops the next event, so we keep closing until
            # the popup stays hidden (max 20 to avoid infinite loops).
            closed = 0
            for _drain in range(20):
                try:
                    lines = await conn.execute_in_state(
                        state_idx,
                        "pcall(function() if m_kQueuedPopups then m_kQueuedPopups = {} end end); "
                        "if not ContextPtr:IsHidden() then "
                        "  local ok = pcall(Close); "
                        "  if not ok then pcall(OnClose) end; "
                        '  print("DISMISSED") '
                        "end; "
                        'print("---END---")',
                    )
                    if any("DISMISSED" in l for l in lines):
                        closed = closed + 1
                    else:
                        break  # popup stayed hidden, queue drained
                except Exception as e:
                    log.debug(
                        "Popup check failed for %s (state %d): %s",
                        name,
                        state_idx,
                        e,
                    )
                    break
            if closed:
                dismissed.append(name if closed == 1 else f"{name} x{closed}")

        # Phase 3: Fallback — if InGame still sees visible ExclusivePopups,
        # probe state indexes to find and close them.  Handles cases where
        # lua_states from the handshake is incomplete (truncated LSQ).
        try:
            check_lua = (
                " ".join(
                    f'do local c = ContextPtr:LookUpControl("/InGame/{n}") '
                    f'if c and not c:IsHidden() then print("STILL_VISIBLE|{n}") end end'
                    for n in exclusive_popup_names
                )
                + f' print("{lq.SENTINEL}")'
            )
            still_visible = await conn.execute_write(check_lua)
            remaining = [
                l.split("|", 1)[1]
                for l in still_visible
                if l.startswith("STILL_VISIBLE|")
            ]
            if remaining:
                log.info(
                    "Phase 3: ExclusivePopups still visible after Phase 2: %s "
                    "(probing state indexes...)",
                    remaining,
                )
                for probe_idx in range(50, 200):
                    if probe_idx in popup_states:
                        continue
                    if not remaining:
                        break
                    try:
                        probe_lines = await conn.execute_in_state(
                            probe_idx,
                            'print(ContextPtr:GetID()); print("---END---")',
                            timeout=1.0,
                        )
                        state_name = probe_lines[0] if probe_lines else ""
                        if state_name not in remaining:
                            continue
                        close_lines = await conn.execute_in_state(
                            probe_idx,
                            "pcall(function() if m_kQueuedPopups then m_kQueuedPopups = {} end end); "
                            "local ok = pcall(Close); "
                            "if not ok then pcall(OnClose) end; "
                            "ContextPtr:SetHide(true); "
                            'print("DISMISSED"); '
                            'print("---END---")',
                            timeout=2.0,
                        )
                        if any("DISMISSED" in l for l in close_lines):
                            dismissed.append(f"{state_name} (probed state {probe_idx})")
                            remaining.remove(state_name)
                            conn.lua_states[probe_idx] = state_name
                            log.info(
                                "Phase 3: Dismissed %s at state %d",
                                state_name,
                                probe_idx,
                            )
                    except Exception:
                        pass
        except Exception as e:
            log.debug("Phase 3 probe failed: %s", e)

    return dismissed, pending_deal, pending_diplomacy, any_exclusive_visible


async def execute_lua(
    conn: GameConnection, code: str, context: str = "gamecore"
) -> str:
    """Escape hatch: run arbitrary Lua code.

    ``context``: ``"ingame"`` (InGame state, command APIs), ``"gamecore"``
    (read-only GameCore state), a digit (raw state index), or any other
    string is treated as a **named Lua state** (e.g.
    ``"DiplomacyActionView"``) resolved via ``execute_in_named_state`` —
    empty output when the state does not exist.  Named states never get the
    seat-perspective rewrite, so the target context's own globals (UI view
    state like ``ms_ActiveSessionID``) are seen as-is.
    """
    if context == "ingame":
        lines = await conn.execute_write(code)
    elif context.isdigit():
        lines = await conn.execute_in_state(int(context), code)
    elif context == "gamecore":
        lines = await conn.execute_read(code)
    else:
        lines = await conn.execute_in_named_state(context, code)
    return "\n".join(lines) if lines else "(no output)"
