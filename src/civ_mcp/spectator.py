"""PopupWatcher — dismisses non-critical popups at two scheduled points in an
agent's turn (shortly after a seat is claimed on its own turn, and shortly
after a command batch), never during the human's turn.

The popups of an ordinary turn start are closed by ``ui_sync.settle_ui``,
which ``wait_for_turn`` runs before it answers.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from civ_mcp.connection import GameConnection
    from civ_mcp.handoff import HandoffConfig

log = logging.getLogger(__name__)

SENTINEL = "---END---"

# Delay (seconds) after a seat is claimed on its own turn before popups are
# dismissed once.
POPUP_TURN_START_DELAY = 5.0

# Delay (seconds) after an execute_commands batch completes before popups
# are dismissed once. Never fires per command, only per batch.
POPUP_POST_BATCH_DELAY = 2.0

# Non-critical popups that will be auto-dismissed.
_NONCRITICAL_POPUPS = [
    "InGamePopup",
    "GenericPopup",
    "PopupDialog",
    "TechCivicCompletedPopup",
    "BoostUnlockedPopup",
    "GreatWorkShowcase",
    "NaturalWonderPopup",
    "WonderBuiltPopup",
    "EraCompletePopup",
    "HistoricMoments",
    "MomentPopup",
    "ProjectBuiltPopup",
    "RockBandPopup",
    "RockBandMoviePopup",
    "NaturalDisasterPopup",
]

# Critical screens — the popup watcher skips dismissal while one is visible.
_CRITICAL_SCREENS = [
    "DiplomacyActionView",
    "DiplomacyDealView",
]

# Lua snippet that returns CLEAR / POPUP / CRITICAL in one roundtrip.
_POPUP_POLL_LUA = (
    "local r='CLEAR' "
    + "".join(
        f"do local c=ContextPtr:LookUpControl('/InGame/{n}') "
        f"if c and not c:IsHidden() then r='CRITICAL' end end "
        for n in _CRITICAL_SCREENS
    )
    + "if r=='CLEAR' then "
    + "".join(
        f"do local c=ContextPtr:LookUpControl('/InGame/{n}') "
        f"if c and not c:IsHidden() then r='POPUP' end end "
        for n in _NONCRITICAL_POPUPS
    )
    + "end "
    + f"print(r) print('{SENTINEL}')"
)


class PopupWatcher:
    """Dismisses non-critical popups at two scheduled points in an agent's turn.

    These two dismissals are a visual nicety: the reads that need the popups
    gone run ``ui_sync.settle_ui`` first.  Every dismissal competes for the
    single FireTuner connection lock — a 2 Hz polling watcher was measured
    stalling command batches for roughly half their wall time.  So there is
    no polling: server.py schedules

    - ``schedule_turn_start_dismiss()`` — once, POPUP_TURN_START_DELAY
      seconds after claim_seat gives a seat that is already on turn.
    - ``schedule_post_batch_dismiss()`` — once, POPUP_POST_BATCH_DELAY
      seconds after an execute_commands batch completes.  A new batch
      cancels the pending dismissal, so back-to-back batches only ever
      queue one.

    Both re-verify at fire time that a managed agent still holds the
    local-player slot — never the human (their dialogs are theirs) and
    never a processing built-in AI (InGame queries can stall it) — and
    skip while a diplomacy screen is up.
    """

    def __init__(self, conn: GameConnection, handoff_config: HandoffConfig) -> None:
        self._conn = conn
        self._cfg = handoff_config
        self._turn_start_task: asyncio.Task | None = None
        self._post_batch_task: asyncio.Task | None = None

    async def stop(self) -> None:
        """Cancel any pending dismissal (call during shutdown)."""
        tasks = (self._turn_start_task, self._post_batch_task)
        for task in tasks:
            if task:
                task.cancel()
        for task in tasks:
            if task:
                try:
                    await task
                except asyncio.CancelledError:
                    pass
        self._turn_start_task = None
        self._post_batch_task = None

    # -- scheduling API (sync, fire-and-forget) --

    def schedule_turn_start_dismiss(self) -> None:
        """Dismiss popups once, POPUP_TURN_START_DELAY seconds from now."""
        self._turn_start_task = self._reschedule(
            self._turn_start_task, POPUP_TURN_START_DELAY, "turn-start"
        )

    def schedule_post_batch_dismiss(self) -> None:
        """Dismiss popups once, POPUP_POST_BATCH_DELAY seconds from now."""
        self._post_batch_task = self._reschedule(
            self._post_batch_task, POPUP_POST_BATCH_DELAY, "post-batch"
        )

    def _reschedule(
        self, old: asyncio.Task | None, delay: float, label: str
    ) -> asyncio.Task:
        if old and not old.done():
            old.cancel()
        return asyncio.create_task(
            self._dismiss_after(delay, label), name=f"popup-dismiss-{label}"
        )

    async def _dismiss_after(self, delay: float, label: str) -> None:
        await asyncio.sleep(delay)
        try:
            await self._dismiss_if_allowed(label)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.debug("Popup dismissal (%s) failed", label, exc_info=True)

    async def _dismiss_if_allowed(self, label: str) -> None:
        from civ_mcp.game_lifecycle import dismiss_popup

        # True mutual exclusion with end_turn, not a point-in-time check.
        # A bare locked() test races: the watcher task can pass it in the
        # gap before gs.end_turn() acquires the lock, then block on the
        # connection lock behind end_turn's queries and interleave its
        # dismissal with turn processing (seen live 2026-09-11).  Acquire
        # the end-turn lock for the whole dismissal; if end_turn already
        # holds it, skip — this is best-effort cleanup, never worth
        # waiting on.  While held here, an incoming end_turn waits out the
        # (bounded, seconds) dismissal instead of interleaving with it.
        try:
            await asyncio.wait_for(
                self._conn.end_turn_lock.acquire(), timeout=0.5
            )
        except asyncio.TimeoutError:
            return
        try:
            if not await self._agent_on_clock():
                return
            # Skip while a diplomacy screen is up (CRITICAL) — dismissal only
            # targets non-critical popups.
            if await self._poll() == "CRITICAL":
                return
            result = await dismiss_popup(self._conn)
            if "Dismissed" in result:
                log.info("PopupWatcher: %s dismiss: %s", label, result)
        finally:
            self._conn.end_turn_lock.release()

    async def _agent_on_clock(self) -> bool:
        """True only while a managed agent holds the local-player slot."""
        from civ_mcp import handoff

        try:
            own = await handoff.try_ownership(self._conn)
        except Exception:
            return False
        return own.local_player is not None and own.local_player in self._cfg.agent_ids

    async def _poll(self) -> str:
        """Returns 'POPUP', 'CRITICAL', or 'CLEAR'."""
        try:
            lines = await self._conn.execute_write(_POPUP_POLL_LUA, timeout=2.0)
            for line in lines:
                s = line.strip()
                if s in ("POPUP", "CRITICAL", "CLEAR"):
                    return s
        except Exception:
            pass
        return "CLEAR"
