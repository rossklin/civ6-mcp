"""MCP server for Civilization VI — lets LLM agents read game state and play.

Uses FastMCP with the lifespan pattern to maintain a persistent TCP connection
to the running game via FireTuner protocol.
"""

import asyncio
import functools
import inspect
import itertools
import json
import logging
import os
import re
import sys
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any, AsyncIterator, Awaitable, Callable, Optional

import uvicorn
from pydantic import Field
import mcp.types as mcp_types
from mcp.server.fastmcp import Context, FastMCP

from civ_mcp import game_launcher, handoff, heartbeat, seats as seats_mod
from civ_mcp.diary import record_entry
from civ_mcp.game_store import (
    drop_turns_after,
    drop_turns_from,
    load_store,
    save_store,
)
from civ_mcp.game_over_watchdog import GameOverWatchdog
from civ_mcp import narrate as nr
from civ_mcp.connection import GameConnection, LuaError
from civ_mcp.game_state import GameState
from civ_mcp.handoff import HandoffConfig, HandoffKeeper, TurnOwnership
from civ_mcp.logger import GameLogger
from civ_mcp.lua._helpers import FreeText
from civ_mcp.lua.units import (
    build_combat_estimate_query,
    build_pathing_estimate_query,
    parse_combat_estimate,
)
from civ_mcp.map_capture import MapCapture
from civ_mcp.command_executor import (
    ParamError as _ParamError,
    execute_commands as _execute_commands,
    sanitize_params as _sanitize_params,
)
from civ_mcp.seats import Seat, SeatRegistry
from civ_mcp.spatial import SpatialTracker
from civ_mcp.spectator import CameraController, PopupWatcher
from civ_mcp.telemetry import (
    AlertSink,
    CloudSink,
    LocalSink,
    TelemetryEmitter,
)
from civ_mcp.deal_mailbox import DealMailbox, PendingProposal, SerializedDealItem
from civ_mcp.diplo_mailbox import DiploMailbox, PendingDiploProposal
from civ_mcp.message_mailbox import Message, MessageMailbox
from civ_mcp.lua.diplomacy import (
    DIPLO_SESSION_STRING_MAP,
    MULTI_TURN_DEAL_DURATION,
    RESPONSEABLE_DIPLO_ACTIONS,
    SESSION_STRING_TO_ACTION,
    log_deal_duration_warnings,
)
from civ_mcp.web_api import create_app

log = logging.getLogger(__name__)

# Read once at import: the seat layout is fixed for the life of the process,
# and tool registration depends on whether handoff mode is on.
HANDOFF_CONFIG = HandoffConfig.from_env()


@dataclass
class AppContext:
    game: GameState
    logger: GameLogger
    camera: CameraController
    popup_watcher: PopupWatcher
    spatial: SpatialTracker
    map_capture: MapCapture
    watchdog: GameOverWatchdog
    # Human-vs-agent handoff. In classic single-agent mode `seats` is an empty
    # registry whose default seat wraps the fields above, so every accessor
    # resolves exactly as before.
    seats: SeatRegistry
    handoff_config: HandoffConfig
    keeper: HandoffKeeper | None = None
    # Deal mailbox — intercepts trades with managed civs so the built-in AI
    # doesn't auto-answer them.
    mailbox: DealMailbox | None = None
    # Diplomacy mailbox — same idea for response-able diplo actions
    # (friendship/delegation/embassy) to managed civs. See diplo_mailbox.py.
    diplo_mailbox: DiploMailbox | None = None
    # Message mailbox — free-text chat between managed players and the human.
    # See message_mailbox.py and docs/managed-player-messaging.md.
    message_mailbox: MessageMailbox | None = None


async def _auto_boot(conn: GameConnection, save_name: str) -> None:
    """Launch game and load a save before MCP tools become available.

    Called during lifespan when CIV_MCP_SAVE_FILE is set (eval mode).
    Blocks until the game is loaded and ready for play.
    """
    import glob

    from civ_mcp.game_lifecycle import load_game_save

    # 0. Clear stale MCP autosaves. These are the saves that the main
    # menu's "Continue Game" button would load. If a previous run
    # crashed at T197, "Continue Game" resumes T197 instead of loading
    # the scenario save. Clearing them makes "Continue Game" harmless
    # (it would load the scenario save or nothing).
    # This does NOT break --resume-save which loads by name via Lua.
    stale = glob.glob(os.path.join(game_launcher.SINGLE_SAVE_DIR, "0_MCP_*.Civ6Save"))
    if stale:
        for f in stale:
            try:
                os.remove(f)
            except OSError:
                pass
        log.info("Auto-boot: cleared %d stale MCP autosave(s)", len(stale))

    # 1. Launch game (or reuse if already running).
    # The eval runner's ensure_game_ready() typically launches the game
    # before the MCP server starts. _launch_game_sync() detects an
    # already-running game and returns immediately, avoiding a wasteful
    # kill + relaunch cycle through the Aspyr launcher.
    # The step-5 verification below catches wrong-save scenarios as a
    # safety net (the Lua load path fails when mid-session, not from
    # main menu).
    heartbeat.write("launching")
    log.info("Auto-boot: launching game...")
    result = await asyncio.to_thread(game_launcher._launch_game_sync)
    log.info("Auto-boot: launch result: %s", result)

    # 2. Connect to FireTuner (retry — game takes time to start)
    for attempt in range(90):
        try:
            await conn.connect()
            log.info("Auto-boot: connected to FireTuner")
            heartbeat.write("connecting")
            break
        except ConnectionError:
            if attempt % 10 == 0:
                log.info("Auto-boot: waiting for FireTuner... (%ds)", attempt)
            await asyncio.sleep(1)
    else:
        log.error("Auto-boot: could not connect to FireTuner after 90s")
        heartbeat.write("error")
        return

    # 2b. Verify Lua states exist (port can open before game initialises).
    # A hung splash screen ("Loading, Please Wait...") has port open but
    # GameCore never appears. Skip this check — the main menu legitimately
    # has no GameCore on any platform; it only appears after a save is
    # loaded (step 3). The splash hang detection was causing false kills
    # when autosaves were cleaned (game stays at main menu, no GameCore).
    if conn.gamecore_index is None and False:  # disabled — see comment above
        log.warning(
            "Auto-boot: FireTuner connected but GameCore not found "
            "— game may be hung at splash screen"
        )
        for retry in range(30):
            await asyncio.sleep(2)
            try:
                await conn.reconnect()
                if conn.gamecore_index is not None:
                    log.info("Auto-boot: GameCore found after %ds", (retry + 1) * 2)
                    break
            except ConnectionError:
                pass
        else:
            log.error("Auto-boot: GameCore never appeared — killing hung game")
            heartbeat.write("error")
            await asyncio.to_thread(game_launcher._kill_game_sync)
            await asyncio.sleep(5)
            result = await asyncio.to_thread(game_launcher._launch_game_sync)
            log.info("Auto-boot: relaunched after hung splash: %s", result)
            for attempt in range(90):
                try:
                    await conn.connect()
                    if conn.gamecore_index is not None:
                        log.info("Auto-boot: GameCore found on relaunch")
                        break
                except ConnectionError:
                    pass
                await asyncio.sleep(1)
            if conn.gamecore_index is None:
                log.error("Auto-boot: relaunch also failed — giving up")
                heartbeat.write("error")
                return

    # 3. Load save (Lua on Windows/macOS, OCR menu nav on Linux)
    log.info("Auto-boot: loading save '%s'...", save_name)
    result = await load_game_save(conn, save_name)
    log.info("Auto-boot: load result: %s", result)
    heartbeat.write("loading")

    # 4. Wait for save to load, click through leader intro, then reconnect.
    # The CONTINUE GAME button on the leader screen has low-contrast
    # teal-on-teal text that OCR often misses — fall back to positional
    # click grid if OCR fails. Verify the click actually worked by
    # checking for Lua states (only available once in-game, not on leader
    # screen).
    log.info("Auto-boot: waiting 15s for save to load...")
    await asyncio.sleep(15)
    clicked = await asyncio.to_thread(
        lambda: game_launcher._click_text("CONTINUE", timeout=105, post_delay=1),
    )
    if clicked:
        log.info("Auto-boot: clicked CONTINUE GAME via OCR")
    else:
        log.warning("Auto-boot: OCR missed CONTINUE — using positional click grid")
        await asyncio.to_thread(game_launcher._click_continue_positional)

    # Verify the click worked — Lua states only appear once past the
    # leader screen into gameplay. Retry positional click if needed.
    await asyncio.sleep(3)
    game_ready = False
    for attempt in range(45):
        try:
            await conn.reconnect()
            if conn.gamecore_index is not None:
                log.info("Auto-boot: game ready (GameCore=%s)", conn.gamecore_index)
                heartbeat.write("playing")  # turn unknown until first end_turn
                game_ready = True
                break
        except ConnectionError:
            pass
        # Retry positional click every 10s in case the first click missed
        if attempt > 0 and attempt % 10 == 0:
            heartbeat.write("loading")  # keep heartbeat fresh during retry
            if not clicked:
                log.info("Auto-boot: retrying positional click (attempt %d)", attempt)
                await asyncio.to_thread(game_launcher._click_continue_positional)
        await asyncio.sleep(1)
    if not game_ready:
        log.warning("Auto-boot: save may not have loaded — GameCore not found")
        heartbeat.write("error")
        return

    # 5. Verify correct save loaded. If the wrong save loaded (e.g.
    # main-menu "Continue Game" loaded a stale autosave instead of the
    # scenario save), reload the correct one via Lua — no OCR needed.
    try:
        verify = await conn.execute_read(
            "local t = Game.GetCurrentGameTurn(); "
            'print("VERIFY|" .. t); '
            'print("---END---")'
        )
        for line in verify:
            if line.startswith("VERIFY|"):
                turn = int(line.split("|")[1])
                if turn > 5:
                    log.error(
                        "Auto-boot: loaded T%d but expected T1 — wrong save! "
                        "Reloading '%s' via Lua",
                        turn,
                        save_name,
                    )
                    # Retry via Lua (Network.LoadGame) — bypasses OCR entirely
                    result = await load_game_save(conn, save_name)
                    log.info("Auto-boot: Lua reload result: %s", result)
                    await asyncio.sleep(15)
                    # Click CONTINUE again for the leader screen
                    await asyncio.to_thread(game_launcher._click_continue_positional)
                    await asyncio.sleep(5)
                    for retry in range(30):
                        try:
                            await conn.reconnect()
                            if conn.gamecore_index is not None:
                                break
                        except ConnectionError:
                            pass
                        await asyncio.sleep(1)
                    # Verify again
                    try:
                        verify2 = await conn.execute_read(
                            "local t = Game.GetCurrentGameTurn(); "
                            'print("VERIFY|" .. t); '
                            'print("---END---")'
                        )
                        for line2 in verify2:
                            if line2.startswith("VERIFY|"):
                                t2 = int(line2.split("|")[1])
                                if t2 > 5:
                                    log.error(
                                        "Auto-boot: Lua reload also loaded T%d "
                                        "— falling back to kill + OCR",
                                        t2,
                                    )
                                    await game_launcher.kill_game()
                                    r = await asyncio.to_thread(
                                        game_launcher._launch_game_sync
                                    )
                                    log.info("Auto-boot: relaunch: %s", r)
                                    r = await asyncio.to_thread(
                                        game_launcher._navigate_to_save_sync,
                                        save_name,
                                        None,
                                    )
                                    log.info("Auto-boot: OCR nav: %s", r)
                                    for a in range(30):
                                        try:
                                            await conn.reconnect()
                                            if conn.gamecore_index is not None:
                                                return
                                        except ConnectionError:
                                            pass
                                        await asyncio.sleep(1)
                                    log.warning("Auto-boot: all fallbacks failed")
                                    return
                                log.info("Auto-boot: Lua reload verified at T%d", t2)
                                heartbeat.write("playing", turn=t2)
                    except Exception:
                        log.debug("Auto-boot: post-reload verify failed", exc_info=True)
                    return
                log.info("Auto-boot: verified save at T%d", turn)
                heartbeat.write("playing", turn=turn)
    except Exception:
        log.debug("Auto-boot: save verification failed", exc_info=True)


def _build_emitter(run_id: str | None = None) -> TelemetryEmitter:
    """Emitter wired to the configured sinks.

    Each agent seat gets its own emitter (and therefore its own run id and its
    own set of JSONL files), so two agents in the same game do not interleave
    diary rows or fight over the sink's game binding.
    """
    emitter = TelemetryEmitter()
    emitter.add_sink(LocalSink())
    cloud_bucket = os.environ.get("CIV_MCP_TELEMETRY_BUCKET")
    if cloud_bucket:
        emitter.add_sink(CloudSink(cloud_bucket))
    alert_webhook = os.environ.get("CIV_MCP_ALERT_WEBHOOK")
    if alert_webhook:
        emitter.add_sink(AlertSink(alert_webhook))
    emitter.start(run_id=run_id)
    return emitter


async def _serve_web_api(uvi_server: uvicorn.Server, port: int) -> None:
    """Run the web dashboard, treating a failure to start as non-fatal.

    The dashboard is a convenience, not part of playing the game. uvicorn calls
    ``sys.exit(1)`` when it cannot bind, and ``SystemExit`` is a BaseException —
    left uncaught in a background task it tears down the whole ASGI app, taking
    the MCP server with it. A port clash (another civ-mcp process, or anything
    else on 8000) must not do that.
    """
    try:
        await uvi_server.serve()
    except SystemExit:
        log.warning(
            "Web dashboard could not bind port %d — something else is using it. "
            "Continuing without the dashboard; set CIV_MCP_WEB_PORT to change it.",
            port,
        )
    except asyncio.CancelledError:
        raise
    except Exception:
        log.warning("Web dashboard stopped unexpectedly", exc_info=True)


@asynccontextmanager
async def _open_app_context() -> AsyncIterator[AppContext]:
    """Build the process-wide server context: connection, seats, background services.

    Entered once per process — see :func:`lifespan`.
    """
    conn = GameConnection()

    # Telemetry emitter — routes events to local JSONL + optional cloud sink
    emitter = _build_emitter()
    heartbeat.init(emitter.run_id)
    # Bind eval identity so the orchestrator can match running games to jobs
    eval_model = os.environ.get("CIV_MCP_AGENT_MODEL", "")
    eval_metadata = os.environ.get("CIV_MCP_METADATA", "")
    eval_scenario = ""
    if eval_metadata:
        try:
            eval_scenario = json.loads(eval_metadata).get("scenario_id", "")
        except Exception:
            pass
    heartbeat.bind_eval(eval_model, eval_scenario)
    heartbeat.write("starting")

    logger = GameLogger(emitter)
    spatial = SpatialTracker(emitter)
    map_capture = MapCapture(emitter)
    gs = GameState(conn)
    gs.spatial = spatial
    log.info("Game logger session: %s", logger.session_id)

    # Human-vs-agent handoff: one server, one connection, several agent seats
    # alongside a human playing in the game UI.
    cfg = HANDOFF_CONFIG
    gs.managed_ids = cfg.managed_ids
    seat_emitters: list[TelemetryEmitter] = []

    def _seat_factory(player_id: int) -> Seat:
        seat_emitter = _build_emitter(f"{emitter.run_id}_p{player_id}")
        seat_emitters.append(seat_emitter)
        seat = seats_mod.build_seat(player_id, conn, seat_emitter)
        seat.game.managed_ids = cfg.managed_ids
        return seat

    registry = SeatRegistry(
        default=Seat(
            player_id=cfg.human_id,
            game=gs,
            logger=logger,
            spatial=spatial,
            map_capture=map_capture,
            label="default",
        ),
        agent_ids=cfg.agent_ids,
        human_id=cfg.human_id,
        factory=_seat_factory if cfg.agent_ids else None,
    )
    if cfg.enabled:
        log.info(
            "Handoff mode: human=P%d, agent seats=%s",
            cfg.human_id,
            ", ".join(f"P{p}" for p in cfg.agent_ids),
        )

    # Auto-boot: launch game + load save when running as eval
    save_file = os.environ.get("CIV_MCP_SAVE_FILE")
    if save_file:
        await _auto_boot(conn, save_file)

    # Spectator-mode background services (camera tracking + popup auto-dismiss).
    # In handoff mode the human owns the camera — hopping it to whatever an
    # agent is looking at would make their game unplayable.
    camera = CameraController(conn)
    # PopupWatcher has no background task — it only schedules dismissals
    # on demand (see spectator.PopupWatcher); stop() cancels pending ones.
    popup_watcher = PopupWatcher(conn, HANDOFF_CONFIG)
    watchdog = GameOverWatchdog(gs, logger)
    if not cfg.enabled:
        camera.start()
    watchdog.start()

    keeper: HandoffKeeper | None = None
    # Whether the game was reachable at start. If not, the keeper's first
    # install once it is reports a created hook and runs the reload
    # callbacks, which attach the game store.
    armed_at_start = False
    if cfg.enabled:
        keeper = HandoffKeeper(conn, cfg)
        try:
            own = await keeper.ensure_installed(force=True)
            armed_at_start = True
            log.info(
                "Handoff armed (hook=%s, local=P%s, turn=%s)",
                own.handler_installed,
                own.local_player,
                own.turn,
            )
        except Exception:
            log.warning(
                "Could not arm the handoff hook yet — the keeper will retry "
                "once the game is reachable",
                exc_info=True,
            )

    # Deal mailbox — intercepts trades with managed civs.
    mailbox = DealMailbox()
    # Diplomacy mailbox — intercepts response-able diplo actions to managed civs.
    diplo_mailbox = DiploMailbox()
    # Message mailbox — free-text chat between managed players and the human.
    message_mailbox = MessageMailbox()
    if armed_at_start:
        await _attach_game_store(gs, message_mailbox, after_load=False)
    _deal_notify_task: asyncio.Task | None = None
    _diplo_notify_task: asyncio.Task | None = None
    _chat_notify_task: asyncio.Task | None = None
    if cfg.enabled:
        # Install the DiplomacyDealView shim (idempotent).
        try:
            shim_status = await handoff.install_deal_shim(conn, cfg.managed_ids)
            log.info("Deal shim: %s", shim_status)
        except Exception:
            log.warning("Deal shim install failed", exc_info=True)

        # Install the DiplomacyActionView diplo shim (idempotent) —
        # intercepts the human's friendship/delegation/embassy proposals to
        # managed civs and reports the human's answers to presented ones.
        try:
            diplo_shim_status = await handoff.install_diplo_shim(
                conn, cfg.managed_ids
            )
            log.info("Diplo shim: %s", diplo_shim_status)
        except Exception:
            log.warning("Diplo shim install failed", exc_info=True)

        # Install the chat shim (ChatPanel state) and unhide the chat panel
        # (WorldTracker state). Both are idempotent. The shim reroutes the
        # human's typed messages to the message mailbox; the unhide force-shows
        # the native chat panel in single-player.
        try:
            chat_status = await handoff.install_chat_shim(conn)
            log.info("Chat shim: %s", chat_status)
        except Exception:
            log.warning("Chat shim install failed", exc_info=True)
        try:
            await conn.execute_in_named_state(
                handoff.WORLDTRACKER_STATE,
                handoff.build_unhide_chat_lua(),
            )
        except Exception:
            log.warning("Chat panel unhide failed", exc_info=True)

        # Install the unit operation bridge (GameCore): lets the units query
        # in InGame read each unit's standing operation.
        try:
            await handoff.install_unit_operation_bridge(conn)
        except Exception:
            log.warning("Unit operation bridge install failed", exc_info=True)

        # Register the notification click handler in InGame.
        try:
            note_lines = await conn.execute_write(
                handoff.build_notification_handler_lua(cfg.managed_ids),
                perspective=False,
            )
            note_status = next(
                (l for l in note_lines if l.startswith("NOTE_HANDLER|")), "unknown"
            )
            log.info("Notification handler: %s", note_status)
        except Exception:
            log.warning("Notification handler install failed", exc_info=True)

        # Register the deal event callback.
        _notified_proposals: set[str] = set()

        def _on_deal_event(event_type: str, data: dict) -> None:
            if event_type == "proposed":
                # Human proposed a deal to a managed civ via the native UI.
                _handle_human_deal_proposed(mailbox, data, cfg)
                # The trade screen closed without an answer, so the click
                # needs a visible outcome.
                asyncio.ensure_future(
                    _confirm_human_deal_proposed(conn, data, cfg)
                )
            elif event_type == "click":
                # Human clicked a deal notification.
                asyncio.ensure_future(
                    _handle_deal_notification_click(
                        conn, mailbox, data, cfg, gs
                    )
                )
            elif event_type == "deal_responded":
                # Human accepted or declined a mailbox deal on the native
                # trade screen.
                _handle_deal_response(mailbox, data)
            elif event_type == "diplo_proposed":
                # Human proposed friendship/delegation/embassy to a managed
                # civ from the native leader screen.
                _handle_human_diplo_proposed(conn, diplo_mailbox, data, cfg)
            elif event_type == "diplo_click":
                # Human clicked a diplo notification.
                asyncio.ensure_future(
                    _handle_diplo_notification_click(
                        conn, diplo_mailbox, data, cfg, gs
                    )
                )
            elif event_type == "diplo_responded":
                # Human answered a presented diplo proposal on the leader
                # screen (the engine applied the effect on POSITIVE).
                _handle_diplo_response(diplo_mailbox, data)
            elif event_type == "trace":
                log.info("DEAL TRACE: %s", data.get("msg", ""))
            elif event_type == "health":
                if not data.get("ok"):
                    log.warning("Deal shim health check failed — may be missing")
            elif event_type == "diplo_health":
                if not data.get("ok"):
                    log.warning("Diplo shim health check failed — may be missing")

        conn.add_deal_callback(_on_deal_event)

        # Register the chat event callback (same drain channel as deal events).
        def _on_chat_event(event_type: str, data: dict) -> None:
            if event_type == "chat_send":
                # Human typed a message in the native chat panel.
                asyncio.ensure_future(
                    _handle_human_chat(conn, message_mailbox, data, cfg, gs)
                )
            elif event_type == "chat_click":
                # Human clicked a chat notification: show that civ's
                # messages on the leader screen.
                asyncio.ensure_future(
                    _handle_chat_notification_click(
                        conn, message_mailbox, data, cfg
                    )
                )

        conn.add_deal_callback(_on_chat_event)

        # Start the background deal monitor.
        await conn.start_deal_monitor()

        # The three notify loops below send notifications that expire at the
        # end of the turn, so they share one watch that tells the human's own
        # turn from the other times the human holds the slot.
        human_turn = handoff.HumanTurnWatch(cfg)

        # Background task: notify the human about pending deals at turn start.
        _deal_notify_task = asyncio.create_task(
            _deal_notify_loop(
                conn, mailbox, cfg, _notified_proposals, human_turn
            ),
            name="deal-notify",
        )

        # Background task: at the human's turn start, notify about pending
        # agent→human diplo proposals and drain answered human-proposed ones.
        _diplo_notify_task = asyncio.create_task(
            _diplo_notify_loop(conn, diplo_mailbox, cfg, gs, human_turn),
            name="diplo-notify",
        )

        # Background task: during the human's turn, send a clickable
        # notification for chat messages from agents that have none yet.
        _chat_notify_task = asyncio.create_task(
            _chat_notify_loop(conn, message_mailbox, cfg, human_turn),
            name="chat-notify",
        )

        # Re-arm the deal shim and notification handler on every keeper cycle
        # (UI contexts are rebuilt on save load and lose their wrappers).
        async def _rearm_deal_shim():
            await handoff.install_deal_shim(conn, cfg.managed_ids)

        async def _rearm_note_handler():
            try:
                lines = await conn.execute_write(
                    handoff.build_notification_handler_lua(cfg.managed_ids),
                    perspective=False,
                )
                status = next(
                    (l for l in lines if l.startswith("NOTE_HANDLER|")),
                    "unknown",
                )
                log.debug("Notification handler re-armed: %s", status)
            except Exception:
                log.warning("Notification handler re-arm failed", exc_info=True)

        keeper.add_post_install_hook(_rearm_deal_shim)
        keeper.add_post_install_hook(_rearm_note_handler)

        # A loaded save may be from an earlier point than the server has
        # seen, so every seat forgets the game's past. The MCP autosave of
        # the loaded turn is written again, since the one on disk may be
        # from the abandoned game. Deal and diplomacy proposals are dropped
        # too: one could otherwise be accepted in a game where it was never
        # made. The game store (diaries, chat messages) drops what is filed
        # under the loaded turn and later.
        def _reset_after_save_load():
            for seat in [registry.default, *registry.seats]:
                seat.reset_after_save_load()
            conn.last_autosave_turn = None
            mailbox.clear()
            diplo_mailbox.clear()
            human_turn.reset()
            asyncio.ensure_future(
                _attach_game_store(gs, message_mailbox, after_load=True)
            )

        keeper.add_reload_callback(_reset_after_save_load)

        # Re-arm the diplo shim on every keeper cycle (the
        # DiplomacyActionView context is rebuilt on save load).
        async def _rearm_diplo_shim():
            await handoff.install_diplo_shim(conn, cfg.managed_ids)

        keeper.add_post_install_hook(_rearm_diplo_shim)

        # Re-arm the chat shim and chat-panel unhide on every keeper cycle
        # (the ChatPanel and WorldTracker contexts are rebuilt on save load).
        async def _rearm_chat_shim():
            await handoff.install_chat_shim(conn)

        async def _rearm_chat_unhide():
            try:
                await conn.execute_in_named_state(
                    handoff.WORLDTRACKER_STATE,
                    handoff.build_unhide_chat_lua(),
                )
            except Exception:
                log.debug("Chat unhide re-arm failed", exc_info=True)

        keeper.add_post_install_hook(_rearm_chat_shim)
        keeper.add_post_install_hook(_rearm_chat_unhide)

        # Re-arm the unit operation bridge on every keeper cycle (the
        # function it stores is lost on save load).
        async def _rearm_unit_operation_bridge():
            try:
                await handoff.install_unit_operation_bridge(conn)
            except Exception:
                log.warning("Unit operation bridge re-arm failed", exc_info=True)

        keeper.add_post_install_hook(_rearm_unit_operation_bridge)

        # Started only now that its reload callback and hooks are in place: a
        # game that becomes reachable during startup must not be installed
        # with nobody listening (the game store would never be attached).
        keeper.start()

    # Start the web dashboard API as a background task.
    # Loopback by default: the dashboard has no authentication and every
    # request runs Lua in the live game. CIV_MCP_WEB_HOST=0.0.0.0 exposes it
    # to the local network for those who want that.
    web_host = os.environ.get("CIV_MCP_WEB_HOST", "127.0.0.1")
    web_port = int(os.environ.get("CIV_MCP_WEB_PORT", "8000"))
    web_app = create_app(gs)
    uvi_config = uvicorn.Config(
        web_app, host=web_host, port=web_port, log_level="info"
    )
    uvi_server = uvicorn.Server(uvi_config)
    api_task = asyncio.create_task(_serve_web_api(uvi_server, web_port))
    log.info("Web API starting on http://%s:%d", web_host, web_port)

    try:
        yield AppContext(
            game=gs,
            logger=logger,
            camera=camera,
            popup_watcher=popup_watcher,
            spatial=spatial,
            map_capture=map_capture,
            watchdog=watchdog,
            seats=registry,
            handoff_config=cfg,
            keeper=keeper,
            mailbox=mailbox,
            diplo_mailbox=diplo_mailbox,
            message_mailbox=message_mailbox,
        )
    finally:
        await emitter.close()
        for seat_emitter in seat_emitters:
            await seat_emitter.close()
        if keeper is not None:
            await keeper.stop()
            # Leaving the hook armed with nobody driving the agent civs would
            # halt the game on their turn with no way to continue. Disarm and
            # give the slot back so the human's game keeps working.
            try:
                await handoff.hand_back(conn, cfg)
            except Exception:
                log.debug("Handoff teardown failed", exc_info=True)
        await watchdog.stop()
        await camera.stop()
        await popup_watcher.stop()
        uvi_server.should_exit = True
        await api_task
        if _deal_notify_task is not None:
            _deal_notify_task.cancel()
            try:
                await _deal_notify_task
            except asyncio.CancelledError:
                pass
        if _diplo_notify_task is not None:
            _diplo_notify_task.cancel()
            try:
                await _diplo_notify_task
            except asyncio.CancelledError:
                pass
        if _chat_notify_task is not None:
            _chat_notify_task.cancel()
            try:
                await _chat_notify_task
            except asyncio.CancelledError:
                pass
        await conn.stop_deal_monitor()
        await conn.disconnect()


# The MCP SDK enters the server lifespan once per *client session*, which for
# streamable-http means once per connected agent. A shared game needs exactly
# one connection, one seat registry and one web dashboard, so the context is
# built on the first session and reused, then torn down when the last one goes.
_shared_ctx: AppContext | None = None
_shared_stack: Any = None
_shared_refs: int = 0
_shared_lock: asyncio.Lock | None = None


@asynccontextmanager
async def lifespan(server: FastMCP) -> AsyncIterator[AppContext]:
    """Hand every client session the same process-wide context."""
    global _shared_ctx, _shared_stack, _shared_refs, _shared_lock
    from contextlib import AsyncExitStack

    if _shared_lock is None:
        _shared_lock = asyncio.Lock()
    async with _shared_lock:
        if _shared_ctx is None:
            _shared_stack = AsyncExitStack()
            _shared_ctx = await _shared_stack.enter_async_context(_open_app_context())
        _shared_refs += 1
        ctx = _shared_ctx
        log.info("MCP session opened (%d active)", _shared_refs)
    try:
        yield ctx
    finally:
        async with _shared_lock:
            _shared_refs -= 1
            log.info("MCP session closed (%d active)", _shared_refs)
            if _shared_refs <= 0:
                stack, _shared_stack = _shared_stack, None
                _shared_ctx, _shared_refs = None, 0
                if stack is not None:
                    await stack.aclose()


_INSTRUCTIONS = (
    "Read game state and issue commands to a running Civ 6 game. "
    "If the human asked you directly to play the game, you are the Manager. "
    "Call get_manager_reference to get the relevant instructions. "
    "If the manager assigned you a seat token and asked you to play a single turn, "
    "you are a turn agent. Call get_turn_agent_reference to get the relevant instructions. "
)

mcp = FastMCP(
    "Civilization VI",
    instructions=_INSTRUCTIONS,
    lifespan=lifespan,
)


# ---------------------------------------------------------------------------
# Tool-call profiling (CIV_MCP_PROFILE=1)
# ---------------------------------------------------------------------------
#
# Wraps the low-level CallTool handler — the single choke point every tool
# invocation passes through, on both the stdio and streamable-http
# transports — in a per-call pyinstrument run. pyinstrument is await-aware,
# so wall time spent blocked on the FireTuner socket is attributed to the
# tool that spent it: the Python-side answer to "which tool, and was it the
# Lua engine or us". Reports are self-contained HTML, one per call, written
# to ~/.civ6-mcp/profiles/. pyinstrument is an optional extra
# (pip install civ6-mcp[profiling]); without it the flag logs a warning and
# the server runs unprofiled.

PROFILE_ENABLED = bool(os.environ.get("CIV_MCP_PROFILE"))
PROFILE_DIR = Path(
    os.environ.get("CIV_MCP_PROFILE_DIR", Path.home() / ".civ6-mcp" / "profiles")
)

_profile_counter = itertools.count()


def _install_tool_profiler() -> None:
    """Wrap the registered CallTool request handler with pyinstrument."""
    try:
        from pyinstrument import Profiler
    except ImportError:
        log.warning(
            "CIV_MCP_PROFILE is set but pyinstrument is not installed "
            "(pip install civ6-mcp[profiling]) — tool profiling disabled"
        )
        return

    request_type = mcp_types.CallToolRequest
    original = mcp._mcp_server.request_handlers[request_type]

    async def profiled(req):
        profiler = Profiler(async_mode="enabled")
        profiler.start()
        try:
            return await original(req)
        finally:
            profiler.stop()
            try:
                PROFILE_DIR.mkdir(parents=True, exist_ok=True)
                stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
                seq = next(_profile_counter)
                safe_name = re.sub(r"[^\w.-]", "_", req.params.name or "tool")
                report = PROFILE_DIR / f"{stamp}-{seq:04d}-{safe_name}.html"
                profiler.write_html(report)
                log.info("Wrote profile for %s to %s", req.params.name, report)
            except Exception:
                log.warning("Failed to write profile report", exc_info=True)

    # Note: with concurrent tool calls (HTTP handoff mode) overlapping
    # profilers each record the whole sample stream, so reports may
    # interleave — still fine for finding a single slow tool.
    mcp._mcp_server.request_handlers[request_type] = profiled
    log.info("Tool profiling enabled — reports in %s", PROFILE_DIR)


def _app(ctx: Context) -> AppContext:
    return ctx.request_context.lifespan_context


def _get_seat(ctx: Context) -> Seat:
    """Seat this tool call drives, defaulting to the single-agent seat.

    The seat is the one owned by the seat token the call was made with (see
    :func:`seat_tool`).  Also publishes the seat's player id as the read
    perspective for the rest of this tool call, so queries answer for the
    caller's own civ even while another player holds the local-player slot.
    Every state accessor funnels through here, so no tool can accidentally read
    as the wrong player.
    """
    app = _app(ctx)
    seat = app.seats.resolve(seats_mod.get_seat_token())
    if app.seats.enabled and seat is not app.seats.default:
        seats_mod.set_view_player(seat.player_id)
    return seat


_SEAT_TOKEN_PARAM = "seat_token"


def seat_tool(
    *, serialized: bool = False, **tool_kwargs: Any
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Register a tool that acts for a seat.  Use in place of ``mcp.tool``.

    The registered tool takes one parameter more than the decorated function:
    a required ``seat_token``, the secret claim_seat handed out.  The wrapper
    records it for the call, so ``_get_seat`` resolves the caller's seat, and
    refuses the call when no seat owns the token.  The decorated function never
    sees the token, and it is returned unwrapped, so it can still be called
    directly (tests do, after seats_mod.set_seat_token).

    ``serialized=True`` runs the tool under the seat's lock, so calls made
    with the same token never overlap.  Set it on every tool that changes the
    game or the seat's own state.  An agent can send several tool calls at
    once, and each tool is a sequence of Lua commands that another call could
    otherwise interleave with: a command batch still running when the same
    seat's end_turn hands the turn on, or two accepts of one deal.  The turn
    gate is checked inside the tool, so it is evaluated only once the lock is
    held.  Leave it off for tools that only read and for wait_for_turn, which
    blocks for minutes.

    Other keyword arguments are passed on to ``mcp.tool``.
    """

    def decorator(fn: Callable[..., Any]) -> Callable[..., Any]:
        sig = inspect.signature(fn, eval_str=True)
        if "ctx" not in sig.parameters:
            raise TypeError(f"seat tool {fn.__name__} must take a ctx parameter")
        if _SEAT_TOKEN_PARAM in sig.parameters:
            raise TypeError(
                f"seat tool {fn.__name__} must not declare {_SEAT_TOKEN_PARAM}"
            )

        @functools.wraps(fn)
        async def wrapper(*args: Any, **kwargs: Any) -> Any:
            token = kwargs.pop(_SEAT_TOKEN_PARAM)
            seats_mod.set_seat_token(token)
            registry = _app(kwargs["ctx"]).seats
            if registry.enabled and registry.for_token(token) is None:
                log.warning("%s refused: unknown seat token", fn.__name__)
                return (
                    f"{fn.__name__} refused: no seat is held with this "
                    "seat_token. Pass the token exactly as claim_seat returned "
                    "it. If the server was restarted, all tokens are gone: "
                    "call get_seats() and claim_seat(player_id=N) again."
                )
            if not serialized:
                return await fn(*args, **kwargs)
            async with registry.resolve(token).lock:
                return await fn(*args, **kwargs)

        # FastMCP builds the tool's input schema from the signature, so this
        # is what makes seat_token a parameter of every seat tool.
        token_param = inspect.Parameter(
            _SEAT_TOKEN_PARAM,
            inspect.Parameter.KEYWORD_ONLY,
            annotation=Annotated[
                str,
                Field(
                    description=(
                        "Seat token returned by claim_seat for the civ you play."
                    )
                ),
            ],
        )
        wrapper.__signature__ = sig.replace(
            parameters=[*sig.parameters.values(), token_param]
        )
        # Read by the tests, which check that every write tool is serialized.
        wrapper.serialized = serialized
        mcp.tool(**tool_kwargs)(wrapper)
        return fn

    return decorator


def _get_game(ctx: Context) -> GameState:
    return _get_seat(ctx).game


def _get_logger(ctx: Context) -> GameLogger:
    return _get_seat(ctx).logger


def _get_camera(ctx: Context) -> CameraController:
    return _app(ctx).camera


def _get_spatial(ctx: Context) -> SpatialTracker:
    return _get_seat(ctx).spatial


def _get_map_capture(ctx: Context) -> MapCapture:
    return _get_seat(ctx).map_capture


def _get_watchdog(ctx: Context) -> GameOverWatchdog:
    return _app(ctx).watchdog

def _load_instructions() -> str:
    """Load INSTRUCTIONS.md (the packaged agent reference) for the agent.
    """
    path = Path(__file__).resolve().parent / "INSTRUCTIONS.md"
    if path.is_file():
        return path.read_text(encoding="utf-8")
    log.warning("INSTRUCTIONS.md not found; server instructions will be empty.")
    return ""

def _load_manager_instructions() -> str:
    """Load INSTRUCTIONS_MANAGER.md (the packaged manager reference) for the manager.
    """
    path = Path(__file__).resolve().parent / "INSTRUCTIONS_MANAGER.md"
    if path.is_file():
        return path.read_text(encoding="utf-8")
    log.warning("INSTRUCTIONS_MANAGER.md not found; server instructions will be empty.")
    return ""

# ---------------------------------------------------------------------------
# Turn-ownership gating (handoff mode only)
# ---------------------------------------------------------------------------

# Tools that stay open regardless of whose turn it is: seat management, turn
# status, and the diary (a read of local files).
_GATE_EXEMPT: frozenset[str] = frozenset(
    {
        "claim_seat",
        "release_seat",
        "get_seats",
        "get_turn_status",
        "wait_for_turn",
        "reinstall_handoff",
        "update_diary",
        # Debug escape hatch: only registered when the operator sets
        # CIV_MCP_ENABLE_LUA (see main), and then usable at any time, with
        # or without a seat, so engine calls can be probed mid-round.
        "run_lua",
    }
)

# Tools an agent must never call in handoff mode: they reload or kill the game
# out from under the human and the other agents.
_HANDOFF_FORBIDDEN: frozenset[str] = frozenset(
    {
        "list_saves",
        "load_save",
        "load_game_save",
        "load_save_from_menu",
        "restart_and_load",
        "kill_game",
        "launch_game",
    }
)


# Read tools that are turn-gated like a write.  get_full_game_state runs
# about 15 seconds of InGame queries: off the clock that can land while
# built-in AI civs process their turns (InGame queries in that window have
# stalled the AI), it delays the commands of the seat that is playing, and the
# state it returns is out of date before the caller's turn starts.
_TURN_GATED_READS: frozenset[str] = frozenset({"get_full_game_state"})


def _write_tool_names() -> frozenset[str]:
    """Tools that change game state — everything not flagged read-only."""
    names = set()
    for tool in mcp._tool_manager.list_tools():
        ann = tool.annotations
        if ann is not None and ann.readOnlyHint:
            continue
        names.add(tool.name)
    return frozenset(names - _GATE_EXEMPT)


async def _check_turn_gate(
    ctx: Context, tool_name: str, params: dict[str, Any]
) -> str | None:
    """Refuse turn-gated tools from a seat that is not on the clock.

    Returns an error message to hand back to the agent, or None to proceed.
    Gated are the write tools and the reads in _TURN_GATED_READS.  The other
    read tools are always allowed, so an agent can look things up while it
    waits.
    """
    app = _app(ctx)
    if not app.seats.enabled:
        return None  # classic single-agent mode — unchanged
    seat = app.seats.resolve(seats_mod.get_seat_token())
    if tool_name in _GATE_EXEMPT:
        return None
    # Checked before the seat: these tools take no seat token, so the caller
    # is never seated here and would otherwise be told to claim a seat.
    if tool_name in _HANDOFF_FORBIDDEN:
        return (
            f"{tool_name} is disabled in a shared human-vs-agent game — it "
            "would reload or kill the game for the human and every other "
            "agent. Ask the operator if the game needs recovering."
        )
    if seat is app.seats.default:
        available = ", ".join(f"P{p}" for p in app.handoff_config.agent_ids)
        return (
            "You do not hold a seat. This game is shared between a "
            f"human player and the agent seats {available}. "
            "Call get_seats() to see which civ is yours, then "
            "claim_seat(player_id=N) and pass the seat token it returns."
        )
    if tool_name not in _WRITE_TOOLS and tool_name not in _TURN_GATED_READS:
        return None

    own = await handoff.try_ownership(_get_game(ctx).conn)
    if own.local_player is None:
        # Game unreachable — let the call through so the agent sees the real
        # connection error rather than a misleading "not your turn".
        return None
    if own.on_turn(seat.player_id):
        return None
    whose = handoff.describe_ownership(own, app.handoff_config, seat.player_id)
    if seat.waiting_for_turn > 0:
        # Agents send wait_for_turn and the next call in one message and then
        # read the two answers as "your turn, but refused" (seen in every
        # such report of a two-agent game, 2026-12-10).
        return (
            f"Not your turn — {tool_name} refused. {whose}\n"
            "Your wait_for_turn() call is still waiting: this call was sent "
            "alongside it, not after it. Do not send them together. Wait "
            f"for wait_for_turn() to report that it is your turn, then call "
            f"{tool_name} again. A \"Your turn\" answer that arrives "
            "together with this refusal is the later of the two."
        )
    if tool_name in _TURN_GATED_READS:
        return (
            f"Not your turn — {tool_name} refused. {whose}\n"
            "The game state is only served on your own turn: fetched earlier "
            "it would be out of date by the time you play. Call "
            f"wait_for_turn() and call {tool_name} again once it reports "
            "that it is your turn."
        )
    return (
        f"Not your turn — {tool_name} refused. {whose}\n"
        "Call wait_for_turn() to block until you are on the clock."
    )


def _forbidden_in_handoff(ctx: Context, tool_name: str) -> str | None:
    """Guard for lifecycle tools that do not route through :func:`_logged`."""
    app = _app(ctx)
    if not app.seats.enabled:
        return None
    return (
        f"{tool_name} is disabled in a shared human-vs-agent game — it would "
        "kill or reload the game for the human and every other agent."
    )


def _param_summary(params: dict[str, Any]) -> str:
    """Compact one-line summary of tool params for console logging."""
    if not params:
        return ""
    parts = []
    for k, v in params.items():
        s = str(v)
        if len(s) > 40:
            s = s[:37] + "..."
        parts.append(f"{k}={s}")
    return " ".join(parts)


def _result_summary(result: str) -> str:
    """First meaningful line of a result, truncated."""
    line = result.split("\n", 1)[0].strip()
    return line[:120] + "..." if len(line) > 120 else line


# ---------------------------------------------------------------------------
# Deal mailbox helpers
# ---------------------------------------------------------------------------


def _get_mailbox(ctx: Context) -> DealMailbox | None:
    return _app(ctx).mailbox


def _is_managed_target(player_id: int, cfg: HandoffConfig) -> bool:
    """True if *player_id* is an agent-managed civ (not the human)."""
    return player_id in cfg.managed_ids


def _handle_human_deal_proposed(
    mailbox: DealMailbox, data: dict, cfg: HandoffConfig
) -> None:
    """Callback: human proposed a deal to a managed civ via the native UI."""
    from_pid = data.get("from", -1)
    to_pid = data.get("to", -1)
    items_data = data.get("items", [])

    items = [
        SerializedDealItem(
            item_type=it.get("item_type", "UNKNOWN"),
            from_player_id=it.get("from", -1),
            amount=it.get("amount", 0),
            duration=it.get("duration", 0),
            value_type=it.get("value", -1),
            subtype=it.get("sub", -1),
            label=it.get("label", ""),
        )
        for it in items_data
    ]

    # Split items by who provides them.
    # Items FROM the proposer are what the proposer OFFERS.
    # Items FROM the target are what the proposer REQUESTS.
    proposer_items = [i for i in items if i.from_player_id == from_pid]
    target_items = [i for i in items if i.from_player_id == to_pid]

    proposal = PendingProposal(
        proposal_id="",
        from_player=from_pid,
        to_player=to_pid,
        items_from_proposer=proposer_items,
        items_from_target=target_items,
        turn_proposed=0,
        proposed_by="human",
    )
    proposal_id = mailbox.propose(proposal)
    log.info(
        "Deal proposed: human P%d → managed P%d (%d items) [%s]",
        from_pid,
        to_pid,
        len(items),
        proposal_id,
    )

def _handle_deal_response(mailbox: DealMailbox, data: dict) -> None:
    """Callback: the human answered a mailbox deal on the native trade screen.

    ``ACCEPTED``: the shim has already sent the deal to the engine, so it is
    only recorded here, never executed again. Anything else is a decline (the
    Refuse button, Escape, or the turn ending with the review open). The
    proposing agent reads the outcome at its next turn start
    (:func:`_drain_deal_answers`).
    """
    proposal_id = data.get("proposal_id", "")
    response = data.get("response", "")
    if mailbox.get(proposal_id) is None:
        log.warning("Deal response for unknown proposal %s", proposal_id)
        return
    if response == "ACCEPTED":
        mailbox.accept(proposal_id)
    else:
        mailbox.reject(proposal_id)


def _drain_deal_answers(mailbox: DealMailbox, proposer_pid: int) -> list[str]:
    """One line per trade proposal of *proposer_pid* answered since the last
    call. Report-only: an accepted deal was executed when it was accepted."""
    lines: list[str] = []
    for proposal, outcome in mailbox.drain_answered(proposer_pid):
        if outcome == "accepted":
            lines.append(
                f"P{proposal.to_player} accepted your trade proposal "
                f"{proposal.proposal_id}; the deal is in effect."
            )
        else:
            lines.append(
                f"P{proposal.to_player} declined your trade proposal "
                f"{proposal.proposal_id}."
            )
    return lines


async def _report_deal_answers_to_human(
    conn: GameConnection, mailbox: DealMailbox, cfg: HandoffConfig
) -> None:
    """Tell the human in chat how agents answered their trade proposals."""
    for proposal, outcome in mailbox.drain_answered(cfg.human_id):
        leader = await _leader_name(conn, proposal.to_player)
        if outcome == "accepted":
            text = f"{leader} accepted your trade proposal — the deal is in effect."
        else:
            text = f"{leader} declined your trade proposal."
        await _push_chat(conn, proposal.to_player, cfg.human_id, text)


async def _confirm_human_deal_proposed(
    conn: GameConnection, data: dict, cfg: HandoffConfig
) -> None:
    """Tell the human in chat that their trade proposal was filed.

    The deal shim closes the trade screen as soon as the proposal is
    intercepted, with no reply from the other leader.
    """
    try:
        to_pid = data.get("to", -1)
        leader = await _leader_name(conn, to_pid)
        await _push_chat(
            conn,
            to_pid,
            cfg.human_id,
            f"Your trade proposal has been sent — {leader} will respond "
            "on their turn.",
        )
    except Exception:
        log.warning("Trade proposal confirmation failed", exc_info=True)


async def _handle_deal_notification_click(
    conn: GameConnection,
    mailbox: DealMailbox,
    data: dict,
    cfg: HandoffConfig,
    gs: GameState,
) -> None:
    """Callback: human clicked a deal notification in-game.

    Injects the proposal into the OUTGOING deal, opens a MAKE_DEAL session,
    and forces Accept/Refuse buttons so the human can respond natively.
    """
    proposal_id = data.get("proposal_id", "")
    proposal = mailbox.get(proposal_id)
    if proposal is None:
        log.warning("Notification click for unknown proposal %s", proposal_id)
        return

    human_pid = cfg.human_id
    agent_pid = proposal.from_player

    # 1. Inject deal items into OUTGOING working deal.
    try:
        inject_lines = await conn.execute_write(
            handoff.build_inject_deal_lua(human_pid, agent_pid, proposal),
            perspective=False,
        )
        log_deal_duration_warnings(inject_lines)
    except Exception:
        log.warning("Deal injection failed", exc_info=True)
        return

    # 2. Open the MAKE_DEAL session.
    try:
        await conn.execute_write(
            handoff.build_present_deal_lua(human_pid, agent_pid),
            perspective=False,
        )
    except Exception:
        log.warning("Deal session open failed", exc_info=True)
        return

    # 3. Force Accept/Refuse buttons in the deal view.
    try:
        await conn.execute_in_named_state(
            handoff.DEAL_SHIM_STATE,
            handoff.build_force_deal_buttons_lua(agent_pid, proposal_id),
        )
    except Exception:
        log.warning("Deal button force failed", exc_info=True)

    log.info("Presented proposal %s to human on native deal screen", proposal_id)


async def _deal_notify_loop(
    conn: GameConnection,
    mailbox: DealMailbox,
    cfg: HandoffConfig,
    notified: set,
    human_turn: handoff.HumanTurnWatch,
    poll_interval: float = 5.0,
) -> None:
    """Background loop: send deal notifications when the human's turn starts.

    Not when the human gets the slot: that is already when the built-in AI
    players start to move, and a notification sent then expires with the
    turn, before the human can see it (see handoff.HumanTurnWatch).
    """
    was_on_turn = False
    while True:
        try:
            own = await handoff.try_ownership(conn)
            on_turn = human_turn.observe(own)
            if on_turn and not was_on_turn:
                # The human's turn just started — check for pending deals,
                # and report how agents answered the human's own proposals.
                await _send_deal_notifications(conn, mailbox, cfg, notified)
                await _report_deal_answers_to_human(conn, mailbox, cfg)
            was_on_turn = on_turn
        except asyncio.CancelledError:
            raise
        except Exception:
            log.debug("Deal notify loop error", exc_info=True)
        await asyncio.sleep(poll_interval)


def _warn_if_notification_not_unique(lines: list[str], what: str) -> None:
    """Log when a notification went out without ``AlwaysUnique``.

    ``user_notification.lua`` falls back to the positional call when the
    table form fails; the engine may then drop the notification as a
    duplicate of another one of the same type, and the human never sees it.
    """
    for line in lines:
        if line.startswith("MCP_TRACE|user_notification|"):
            log.warning("%s: %s", what, line[len("MCP_TRACE|user_notification|") :])


async def _send_deal_notifications(
    conn: GameConnection,
    mailbox: DealMailbox,
    cfg: HandoffConfig,
    notified: set,
) -> None:
    """Send in-game notifications for pending proposals the human hasn't seen."""
    human_pid = cfg.human_id
    pending = mailbox.get_pending_for(human_pid)
    for proposal in pending:
        if proposal.proposal_id in notified:
            continue
        # Build a human-readable summary.
        parts: list[str] = []
        for item in proposal.items_from_proposer:
            if item.item_type == "GOLD":
                if item.duration > 0:
                    parts.append(f"{item.amount} GPT")
                else:
                    parts.append(f"{item.amount} Gold")
            elif item.item_type == "RESOURCE":
                parts.append("Resources")
            elif item.item_type == "FAVOR":
                parts.append(f"{item.amount} Favor")
            elif item.item_type == "AGREEMENT":
                parts.append("Agreement")
            elif item.item_type == "CITY":
                parts.append("City")
        offer_str = ", ".join(parts) if parts else "items"

        # Get agent civ name.
        try:
            roster = await handoff.get_roster(conn, (proposal.from_player,))
            _, leader, _ = roster.get(
                proposal.from_player, ("?", "Unknown", True)
            )
        except Exception:
            leader = f"P{proposal.from_player}"

        summary = f"{leader} proposes: {offer_str}. Click to review."

        try:
            lines = await conn.execute_write(
                handoff.build_send_deal_notification_lua(
                    human_pid,
                    proposal.from_player,
                    proposal.proposal_id,
                    summary,
                ),
                perspective=False,
            )
            _warn_if_notification_not_unique(
                lines, f"Deal notification {proposal.proposal_id}"
            )
            notified.add(proposal.proposal_id)
            log.info("Sent notification for proposal %s", proposal.proposal_id)
        except Exception:
            log.debug(
                "Failed to send notification for proposal %s",
                proposal.proposal_id,
                exc_info=True,
            )


# ---------------------------------------------------------------------------
# Diplo mailbox — human-side handlers (native leader-screen proposals)
# ---------------------------------------------------------------------------

# Human-readable labels for notification/chat summaries.
_DIPLO_ACTION_LABELS: dict[str, str] = {
    "DECLARE_FRIENDSHIP": "friendship",
    "DIPLOMATIC_DELEGATION": "delegation",
    "RESIDENT_EMBASSY": "embassy",
}


async def _push_chat(
    conn: GameConnection, from_pid: int, to_pid: int, text: str
) -> None:
    """Render one message into the human's native chat panel (best effort)."""
    try:
        await conn.execute_in_named_state(
            handoff.CHAT_SHIM_STATE,
            handoff.build_send_chat_message_lua(from_pid, to_pid, FreeText(text)),
        )
    except Exception:
        log.debug("Chat push to human failed", exc_info=True)


# ---------------------------------------------------------------------------
# Diplo accept-time execution — the live-verified target-local completion
# recipe (DIPLO_EXECUTION_PLAN.md §3). Engine state is stale same-frame and
# the DiplomacyActionView adopts sessions asynchronously, so the steps need
# real round-trips and delays between them; the timings are module-level so
# tests can zero them out.
# ---------------------------------------------------------------------------

_DIPLO_ADOPT_POLL_INTERVAL = 0.3
_DIPLO_ADOPT_TIMEOUT = 3.0
_DIPLO_EFFECT_SETTLE = 0.5
_DIPLO_TEARDOWN_SETTLE = 0.5


def _diplo_line(lines: list[str], marker: str) -> str | None:
    """First recipe response line starting with ``marker`` (""-safe)."""
    return next((l for l in lines if l.startswith(marker)), None)


def _diplo_err(lines: list[str], fallback: str) -> str:
    """The ``ERR:`` payload of a failed recipe step, or ``fallback``."""
    return next((l[4:] for l in lines if l.startswith("ERR:")), fallback)


async def _diplo_action_is_valid(
    conn: GameConnection, from_player: int, to_player: int, action_name: str
) -> tuple[bool, str]:
    """Recipe step 1: ``IsDiplomaticActionValid`` read as the *proposer* —
    the proposer's diplomacy object owns the action's validity — from the
    InGame context while the *target* is the local player."""
    from civ_mcp.lua import diplomacy as diplo_lua

    try:
        lines = await conn.execute_write(
            diplo_lua.build_check_diplo_action_validity(
                to_player, action_name, acting_player_id=from_player
            ),
            perspective=False,
        )
    except Exception as e:
        return False, f"validity check failed: {e}"
    if any(l.startswith("OK|") for l in lines):
        return True, ""
    return False, f"action not valid: {_diplo_err(lines, 'no result')}"


async def _diplo_recipe_prepare(
    conn: GameConnection,
    from_player: int,
    to_player: int,
    action_name: str,
) -> tuple[bool, str, int]:
    """Recipe steps 2–6: clear any stale shim flag, stale-close + open the
    session, prime it, send the adoption nudge, then poll the view's
    ``ms_ActiveSessionID`` until it adopts the session.

    Must run while *to_player* is the local player.  Returns
    ``(ok, reason, sid)``; ``sid`` is the session id once the open step
    succeeded (also on later failures, so the caller can tear down), -1
    before that.
    """
    from civ_mcp.lua import diplomacy as diplo_lua

    enum_key = diplo_lua.DIPLO_ACTION_TO_ENUM.get(action_name)
    if enum_key is None:
        return False, f"{action_name} has no recipe mapping", -1
    session_str = DIPLO_SESSION_STRING_MAP.get(action_name, action_name)

    # A stale armed flag would make the shim report our own nudge (or any
    # unrelated AddResponse) as the human's answer to an old proposal —
    # always start clear.
    try:
        await conn.execute_in_named_state(
            handoff.DIPLO_SHIM_STATE, handoff.build_clear_diplo_flag_lua()
        )
    except Exception:
        log.debug("Diplo flag pre-clear failed", exc_info=True)

    # Steps 2+3: stale-close + open (InGame context).
    try:
        lines = await conn.execute_write(
            diplo_lua.build_diplo_open_step(from_player, to_player, session_str),
            perspective=False,
        )
    except Exception as e:
        return False, f"session open failed: {e}", -1
    opened = _diplo_line(lines, "OK|OPENED|")
    if opened is None:
        return (
            False,
            f"session open failed: {_diplo_err(lines, 'no result')}",
            -1,
        )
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
    if _diplo_line(lines, "OK|PRIMED") is None:
        return False, f"prime failed: {_diplo_err(lines, 'no result')}", sid

    # Step 5: adoption nudge (DiplomacyActionView context). Does NOT complete
    # the orphan session — it triggers the statement delivery the view
    # adopts. The shim flag is clear, so this passes through unreported.
    try:
        lines = await conn.execute_in_named_state(
            handoff.DIPLO_SHIM_STATE,
            diplo_lua.build_diplo_response_step(sid, to_player),
        )
    except Exception as e:
        return False, f"adoption nudge failed: {e}", sid
    if _diplo_line(lines, "OK|RESPONSE_SENT") is None:
        return (
            False,
            f"adoption nudge failed: {_diplo_err(lines, 'no result')}",
            sid,
        )

    # Step 6: poll ms_ActiveSessionID (DAV context) until the view adopts.
    deadline = time.monotonic() + _DIPLO_ADOPT_TIMEOUT
    while True:
        try:
            lines = await conn.execute_in_named_state(
                handoff.DIPLO_SHIM_STATE,
                diplo_lua.build_diplo_adoption_check(sid),
            )
        except Exception as e:
            return False, f"adoption poll failed: {e}", sid
        adopted, state = diplo_lua.parse_diplo_adoption(lines)
        if adopted:
            break
        if time.monotonic() >= deadline:
            log.warning(
                "Diplomacy view did not adopt session %s (P%d to P%d, %s) "
                "within %.0fs; last state: %s",
                sid,
                from_player,
                to_player,
                action_name,
                _DIPLO_ADOPT_TIMEOUT,
                state or "not reported",
            )
            return (
                False,
                "diplomacy view did not adopt the session in time",
                sid,
            )
        await asyncio.sleep(_DIPLO_ADOPT_POLL_INTERVAL)

    return True, "", sid


async def _diplo_recipe_teardown(
    conn: GameConnection, from_player: int, to_player: int
) -> str:
    """Recipe step 9: bare ``CloseSession``, a pause, then dismiss the
    leader screen — strictly separate round-trips (closing + hiding in the
    same instant leaves a stale ``ms_ActiveSessionID`` that swallows the
    next session's statement event; live-observed).

    Best effort — returns a note describing anything that failed ("" when
    clean), appended to the caller's result message.
    """
    from civ_mcp.lua import diplomacy as diplo_lua

    notes: list[str] = []
    try:
        await conn.execute_write(
            diplo_lua.build_diplo_close_step(from_player, to_player),
            perspective=False,
        )
    except Exception:
        notes.append("session close failed")
    if _DIPLO_TEARDOWN_SETTLE > 0:
        await asyncio.sleep(_DIPLO_TEARDOWN_SETTLE)
    try:
        # DAV context on purpose: the dismiss must go through the view's own
        # Close() — raw hide events from the InGame context skip the
        # teardown and froze the UI live (unbalanced bulk-hide bookkeeping).
        lines = await conn.execute_in_named_state(
            handoff.DIPLO_SHIM_STATE,
            handoff.build_dismiss_leader_screen_lua(),
        )
        if _diplo_line(lines, "DIPLO_VIEW_DISMISSED") is None:
            # Close() failed — the screen is deliberately left open for the
            # human to close manually rather than risk the freeze.
            notes.append(
                f"leader screen dismiss failed: {_diplo_err(lines, 'no result')}"
            )
    except Exception:
        notes.append("leader screen dismiss failed")
    return "" if not notes else f" (teardown issues: {', '.join(notes)})"


async def _execute_diplo_agreement(
    gs: GameState,
    conn: GameConnection,
    from_player: int,
    to_player: int,
    action_name: str,
) -> tuple[bool, str]:
    """Execute an accepted diplo proposal target-local (recipe steps 1–9).

    Must run while *to_player* is the local player — i.e. at accept time on
    the target's turn, the only moment the engine accepts the completing
    response.  Returns ``(ok, message)`` where ok is decided ONLY by the
    step-8 verification flip (validity invalid-after, plus
    ``HasDelegationAt`` for delegations) — never by an OK print, which is
    what masked the old proposer-side flow's silent failure.
    """
    from civ_mcp.lua import diplomacy as diplo_lua

    if action_name not in RESPONSEABLE_DIPLO_ACTIONS:
        return False, f"{action_name} is not a response-able action"

    # Step 1: pre-validate as the proposer.
    ok, reason = await _diplo_action_is_valid(
        conn, from_player, to_player, action_name
    )
    if not ok:
        return False, reason

    # Steps 2–6: open, prime, nudge, adoption poll.
    ok, reason, sid = await _diplo_recipe_prepare(
        conn, from_player, to_player, action_name
    )
    if not ok:
        if sid >= 0:
            reason += await _diplo_recipe_teardown(conn, from_player, to_player)
        return False, reason

    # Step 7: the completing response (DAV context, from the target).
    try:
        lines = await conn.execute_in_named_state(
            handoff.DIPLO_SHIM_STATE,
            diplo_lua.build_diplo_response_step(sid, to_player),
        )
    except Exception as e:
        return (
            False,
            f"completing response failed: {e}"
            + await _diplo_recipe_teardown(conn, from_player, to_player),
        )
    if _diplo_line(lines, "OK|RESPONSE_SENT") is None:
        return (
            False,
            f"completing response failed: {_diplo_err(lines, 'no result')}"
            + await _diplo_recipe_teardown(conn, from_player, to_player),
        )

    # Step 8: verify in a separate round-trip after the engine settles —
    # same-frame reads are stale.
    if _DIPLO_EFFECT_SETTLE > 0:
        await asyncio.sleep(_DIPLO_EFFECT_SETTLE)
    try:
        lines = await conn.execute_write(
            diplo_lua.build_diplo_effect_check(
                from_player, to_player, action_name
            ),
            perspective=False,
        )
    except Exception as e:
        return (
            False,
            f"effect check failed: {e}"
            + await _diplo_recipe_teardown(conn, from_player, to_player),
        )
    valid: bool | None = None
    has_del: bool | None = None
    state_line = ""
    for l in lines:
        if l.startswith("VALID|"):
            valid = l.split("|", 1)[1] == "true"
        elif l.startswith("HAS_DELEGATION|"):
            has_del = l.split("|", 1)[1] == "true"
        elif l.startswith("STATE|"):
            state_line = l
    applied = valid is False and (
        action_name != "DIPLOMATIC_DELEGATION" or has_del is True
    )

    # Step 9: teardown regardless of outcome (the human's screen shows the
    # leader dialogue during agent turns and must return to the game).
    note = await _diplo_recipe_teardown(conn, from_player, to_player)

    if applied:
        return True, f"effect verified as applied{note}"
    detail = f"effect did not register (validity still {valid}"
    if action_name == "DIPLOMATIC_DELEGATION":
        detail += f", HasDelegationAt {has_del}"
    if state_line:
        detail += f", {state_line}"
    return False, detail + ")" + note


def _handle_human_diplo_proposed(
    conn: GameConnection,
    diplo_mb: DiploMailbox,
    data: dict,
    cfg: HandoffConfig,
) -> None:
    """Callback: human proposed a response-able diplo action (friendship,
    delegation, embassy) to a managed civ from the native leader screen.

    The diplo shim intercepted the click *before* any engine session existed
    (the target agent's built-in AI would otherwise answer it within
    seconds).  File it in the mailbox; the target agent decides on its turn.
    """
    from_pid = data.get("from", -1)
    to_pid = data.get("to", -1)
    session_str = data.get("action", "")
    action_name = SESSION_STRING_TO_ACTION.get(session_str, session_str)
    if to_pid not in cfg.managed_ids:
        log.warning("Diplo proposal to non-managed P%d — ignoring", to_pid)
        return

    proposal = PendingDiploProposal(
        from_player=from_pid,
        to_player=to_pid,
        action_name=action_name,
        proposed_by="human",
    )
    proposal_id = diplo_mb.propose(proposal)
    log.info(
        "Diplo proposed: human P%d → P%d %s [%s]",
        from_pid,
        to_pid,
        action_name,
        proposal_id,
    )
    # Echo a confirmation to the human's chat: the leader screen closed
    # without the usual AI reply dialogue, so the click needs a visible
    # outcome.
    label = _DIPLO_ACTION_LABELS.get(action_name, action_name)
    asyncio.ensure_future(
        _push_chat(
            conn,
            to_pid,
            cfg.human_id,
            f"Your {label} proposal has been sent — "
            f"P{to_pid} will respond on their turn.",
        )
    )


async def _handle_diplo_notification_click(
    conn: GameConnection,
    diplo_mb: DiploMailbox,
    data: dict,
    cfg: HandoffConfig,
    gs: GameState,
) -> None:
    """Callback: human clicked a diplo notification in-game.

    Runs recipe steps 1–6 (DIPLO_EXECUTION_PLAN.md §4, agent→human flow):
    validate as the proposer, then open + prime a synthetic AI-initiated
    session and nudge the view into adopting it, so the native leader screen
    presents the proposal with its real Accept/Decline buttons.  The human's
    own click is the completing response (step 7): the engine applies the
    effect natively and the shim's AddResponse wrapper reports
    ``MCPDIPLO_RESPONDED`` — Python then marks the proposal executed/rejected
    (``_handle_diplo_response``).

    The shim flag is armed *after* adoption is confirmed, not before the
    nudge: the wrapper consumes the flag on the first AddResponse involving
    a managed player, so an early flag would misreport our own nudge as the
    human's answer.  The human cannot click before the dialogue presents,
    so there is no window where the real answer goes unreported.
    """
    from civ_mcp.lua import diplomacy as diplo_lua

    proposal_id = data.get("proposal_id", "")
    proposal = diplo_mb.get(proposal_id)
    if proposal is None:
        log.warning(
            "Diplo notification click for unknown proposal %s", proposal_id
        )
        return

    human_pid = cfg.human_id
    agent_pid = proposal.from_player
    label = _DIPLO_ACTION_LABELS.get(proposal.action_name, proposal.action_name)

    # Step 1: pre-validate as the proposer.
    ok, reason = await _diplo_action_is_valid(
        conn, agent_pid, human_pid, proposal.action_name
    )
    if not ok:
        # Doomed proposal (became invalid since filing — already friends,
        # obsolete delegation, ...): drop it with a chat note instead of
        # presenting a dialogue the human cannot meaningfully answer (and
        # which would be re-notified every slot).
        diplo_mb.remove(proposal_id)
        await _push_chat(
            conn,
            agent_pid,
            human_pid,
            f"The {label} proposal from P{agent_pid} is no longer valid "
            f"({reason}) and was withdrawn.",
        )
        return

    # Steps 2–6: open, prime, nudge, poll for adoption.
    ok, reason, _sid = await _diplo_recipe_prepare(
        conn, agent_pid, human_pid, proposal.action_name
    )
    if not ok:
        # Transient failure (e.g. the view did not adopt in time): tear the
        # half-open session down and leave the proposal pending — the
        # notification re-sends at the next human slot.
        await _diplo_recipe_teardown(conn, agent_pid, human_pid)
        log.warning(
            "Diplo presentation failed for %s: %s", proposal_id, reason
        )
        return

    # Open-risk check (plan §4): the nudge must NOT have applied the effect
    # (live-verified not to, but if it ever auto-accepts, record the honest
    # state instead of presenting a dead dialogue).
    try:
        lines = await conn.execute_write(
            diplo_lua.build_diplo_effect_check(
                agent_pid, human_pid, proposal.action_name
            ),
            perspective=False,
        )
    except Exception:
        lines = []
    valid = next(
        (
            l.split("|", 1)[1] == "true"
            for l in lines
            if l.startswith("VALID|")
        ),
        None,
    )
    if valid is False:
        log.warning(
            "Diplo nudge auto-applied proposal %s — marking executed",
            proposal_id,
        )
        diplo_mb.mark_executed(proposal_id)
        await _diplo_recipe_teardown(conn, agent_pid, human_pid)
        return

    # Arm the AddResponse wrapper now: the dialogue is on screen, and the
    # next AddResponse from this state is the human's own click.
    try:
        await conn.execute_in_named_state(
            handoff.DIPLO_SHIM_STATE,
            handoff.build_set_diplo_proposal_lua(agent_pid, proposal_id),
        )
    except Exception:
        log.warning("Diplo proposal flag arm failed", exc_info=True)
        await _diplo_recipe_teardown(conn, agent_pid, human_pid)
        return

    log.info(
        "Presented diplo proposal %s to human on native leader screen",
        proposal_id,
    )


def _handle_diplo_response(diplo_mb: DiploMailbox, data: dict) -> None:
    """Callback: human answered a presented diplo proposal on the leader
    screen.

    POSITIVE: the engine applied the effect from that single response, so
    the proposal is marked ``executed`` — the proposer agent's drain reports
    it without re-executing.  Anything else (NEGATIVE, REJECTED_PERMANENT,
    RESPONSE_IGNORE) counts as a rejection.
    """
    proposal_id = data.get("proposal_id", "")
    response = data.get("response", "")
    p = diplo_mb.get(proposal_id)
    if p is None:
        log.warning("Diplo response for unknown proposal %s", proposal_id)
        return
    if response == "POSITIVE":
        diplo_mb.mark_executed(proposal_id)
    else:
        diplo_mb.reject(proposal_id)


async def _diplo_notify_loop(
    conn: GameConnection,
    diplo_mb: DiploMailbox,
    cfg: HandoffConfig,
    gs: GameState,
    human_turn: handoff.HumanTurnWatch,
    poll_interval: float = 5.0,
) -> None:
    """Background loop: at the start of the human's turn, (a) re-send
    clickable notifications for still-pending agent→human diplo proposals
    and (b) report human-proposed proposals the target agents have answered
    (accepted ones were executed at accept time on the target's turn, so
    this is chat-report-only).

    The human's turn, not the human's slot: see _deal_notify_loop."""
    was_on_turn = False
    while True:
        try:
            own = await handoff.try_ownership(conn)
            on_turn = human_turn.observe(own)
            if on_turn and not was_on_turn:
                await _send_diplo_notifications(conn, diplo_mb, cfg)
                await _drain_human_diplo_proposals(conn, diplo_mb, cfg)
            was_on_turn = on_turn
        except asyncio.CancelledError:
            raise
        except Exception:
            log.debug("Diplo notify loop error", exc_info=True)
        await asyncio.sleep(poll_interval)


async def _send_diplo_notifications(
    conn: GameConnection, diplo_mb: DiploMailbox, cfg: HandoffConfig
) -> None:
    """Send clickable notifications for pending agent→human diplo proposals.

    Unlike deals (notified once), these re-send at every human slot start
    while still pending — the only way the human can answer is through the
    notification, so a dismissed one must come back.
    """
    human_pid = cfg.human_id
    pending = diplo_mb.get_pending_for(human_pid)
    for proposal in pending:
        label = _DIPLO_ACTION_LABELS.get(proposal.action_name, proposal.action_name)
        try:
            roster = await handoff.get_roster(conn, (proposal.from_player,))
            _, leader, _ = roster.get(
                proposal.from_player, ("?", "Unknown", True)
            )
        except Exception:
            leader = f"P{proposal.from_player}"
        summary = (
            f"{leader} proposes {label}. Click to respond."
        )
        try:
            lines = await conn.execute_write(
                handoff.build_send_diplo_notification_lua(
                    human_pid,
                    proposal.from_player,
                    proposal.proposal_id,
                    summary,
                ),
                perspective=False,
            )
            _warn_if_notification_not_unique(
                lines, f"Diplo notification {proposal.proposal_id}"
            )
            log.info(
                "Sent diplo notification for proposal %s", proposal.proposal_id
            )
        except Exception:
            log.debug(
                "Failed to send diplo notification for %s",
                proposal.proposal_id,
                exc_info=True,
            )


async def _drain_human_diplo_proposals(
    conn: GameConnection, diplo_mb: DiploMailbox, cfg: HandoffConfig
) -> None:
    """Report human-proposed diplo proposals the target has answered.

    Accepted ones were already executed at accept time on the target's turn
    (the target is the local player then — ``_execute_diplo_agreement``), so
    this drain is chat-report-only: no engine calls at the human's slot
    start, just the outcome the human cannot otherwise see (their click was
    intercepted before any AI reply dialogue existed).
    """
    human_pid = cfg.human_id
    for proposal in diplo_mb.get_drainable_by(human_pid):
        label = _DIPLO_ACTION_LABELS.get(proposal.action_name, proposal.action_name)
        if proposal.status == "executed":
            await _push_chat(
                conn,
                proposal.to_player,
                human_pid,
                f"Your {label} proposal took effect.",
            )
        elif proposal.status == "accepted":
            # Accept-time execution failed or was interrupted — report
            # honestly; it is not retried.
            await _push_chat(
                conn,
                proposal.to_player,
                human_pid,
                f"Your {label} proposal was accepted but could not be "
                "completed.",
            )
        else:  # rejected
            await _push_chat(
                conn,
                proposal.to_player,
                human_pid,
                f"P{proposal.to_player} declined your {label} proposal.",
            )
        diplo_mb.remove(proposal.proposal_id)


# ---------------------------------------------------------------------------
# Managed-player messaging (chat)
# ---------------------------------------------------------------------------


async def _current_turn(conn: GameConnection) -> int:
    """The current game turn (one round-trip). Chat is infrequent.

    Raises if the game cannot be read: a message filed under a made-up turn
    would be dropped or shown at the wrong time.
    """
    lines = await conn.execute_read(
        "print(tostring(Game.GetCurrentGameTurn())) print('---END---')",
        perspective=False,
    )
    for line in lines:
        line = line.strip()
        if line and not line.startswith("---"):
            try:
                return int(float(line))
            except ValueError:
                continue
    raise RuntimeError(f"current turn query: no turn in {lines!r}")


async def _attach_game_store(
    gs: GameState, mb: MessageMailbox, after_load: bool
) -> None:
    """Prune the current game's store and bind the mailbox to it.

    The only two places the store is attached, so nothing that uses the
    diary or the mailbox has to bind or prune:

    - At server start (``after_load`` False): the server may have been down
      while an earlier save was loaded, so turns after the current one are
      dropped. The current turn is kept: a restart mid-turn is the usual case.
    - After a save load (``after_load`` True): the loaded turn and later
      belong to the abandoned game and are dropped. The loaded save may be of
      another game, which the mailbox then switches to.
    """
    when = "after a save load" if after_load else "at server start"
    try:
        path, turn = await gs.get_store_location()
    except Exception:
        log.warning(
            "Game store %s: could not read the game key, the store was not "
            "attached",
            when,
            exc_info=True,
        )
        return
    try:
        if after_load:
            dropped = drop_turns_from(path, turn)
        else:
            dropped = drop_turns_after(path, turn)
    except Exception:
        log.warning(
            "Game store %s: could not prune %s", when, path, exc_info=True
        )
        return
    if dropped:
        log.info(
            "Game store %s %s: game turn %s, dropped turns %s",
            path.name,
            when,
            turn,
            dropped,
        )
    mb.bind(path, reload=True)


async def _send_message(app, seat, params: dict) -> str:
    """Post a chat message from the calling seat to a target player.

    - Target is a managed civ: file in the mailbox only (the target agent reads
      it in ``get_full_game_state`` next turn). No UI action.
    - Target is the human: file in the mailbox AND render into the human's
      native chat panel via ``OnChat`` in the ChatPanel state.
    - Target is an unmanaged (built-in AI) civ: file for the log, but no agent
      reads it.
    """
    mb = app.message_mailbox
    if mb is None:
        return "Error: message mailbox not available"
    target = params.get("other_player_id", -1)
    # The agent's text arrives wrapped in FreeText (sanitize_params): it can
    # only reach Lua through .quoted(); .raw() is for the non-Lua uses below.
    text = params.get("text")
    if (
        not isinstance(target, int)
        or target < 0
        or not isinstance(text, FreeText)
        or not text
    ):
        return "Error: other_player_id (int) and non-empty text are required"
    # Optional leader animation for the human's leader screen. Checked
    # against the fixed list, so it never reaches Lua as free text.
    from civ_mcp.lua.leader_message import LEADER_ANIMATIONS

    animation = params.get("animation", "")
    if animation != "" and animation not in LEADER_ANIMATIONS:
        return (
            "Error: animation must be one of "
            + ", ".join(LEADER_ANIMATIONS)
            + " (or left out)"
        )
    preview = repr(text.raw()[:60])
    agent_pid = seat.player_id
    cfg = app.handoff_config
    conn = app.game.conn
    try:
        turn = await _current_turn(conn)
    except Exception:
        log.warning("send_message: could not read the game turn", exc_info=True)
        return "Error: could not read the game to file the message. Try again."

    to_human = target == cfg.human_id
    mb.post(Message(
        from_player=agent_pid,
        to_player=target,
        text=text.raw(),
        turn=turn,
        direction="out",
        # A message to the human also gets a notification and the leader
        # screen (_chat_notify_loop, _handle_chat_notification_click).
        notified=not to_human,
        presented=not to_human,
        animation=animation,
    ))

    if to_human:
        try:
            await conn.execute_in_named_state(
                handoff.CHAT_SHIM_STATE,
                handoff.build_send_chat_message_lua(agent_pid, target, text),
            )
        except Exception:
            log.warning("Chat message push to human failed", exc_info=True)
            return f"Posted to mailbox but UI push failed: {preview}"
        # Record last sender so the human's reply routes back to this agent.
        mb.set_last_inbound_sender(target, agent_pid)
        return f"Message sent to human P{target}: {preview}"

    if target in cfg.managed_ids:
        return f"Message sent to P{target} (managed): {preview}"

    return (
        f"Message logged to P{target} (unmanaged AI — no agent reads it): "
        f"{preview}"
    )


async def _leader_name(conn: GameConnection, pid: int) -> str:
    """The leader name of *pid*, or ``P<pid>`` when the roster has none."""
    roster = await handoff.get_roster(conn, (pid,))
    leader = roster.get(pid, ("?", "?", True))[1]
    if not leader or leader == "?":
        log.warning("No leader name for P%d in the roster", pid)
        return f"P{pid}"
    return leader


async def _chat_notify_loop(
    conn: GameConnection,
    mb: MessageMailbox,
    cfg: HandoffConfig,
    human_turn: handoff.HumanTurnWatch,
    poll_interval: float = 5.0,
) -> None:
    """Background loop: during the human's turn, send one clickable
    notification per civ whose chat messages have none yet.

    An agent sends during its own turn, when the human is not the local
    player and the leader screen cannot be opened for them. The messages
    wait here until the human's turn; the click opens the leader screen
    (:func:`_handle_chat_notification_click`). Holding the slot is not
    enough: see _deal_notify_loop.
    """
    while True:
        try:
            # No game round-trip while there is nothing to announce.
            if mb.unnotified_senders(cfg.human_id):
                own = await handoff.try_ownership(conn)
                if human_turn.observe(own):
                    await _send_chat_notifications(conn, mb, cfg)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.warning("Chat notify loop error", exc_info=True)
        await asyncio.sleep(poll_interval)


async def _send_chat_notifications(
    conn: GameConnection, mb: MessageMailbox, cfg: HandoffConfig
) -> None:
    """Send the human one notification per civ with unannounced messages.

    Each message is announced once: a dismissed notification does not come
    back, since the text is in the chat panel anyway.
    """
    from civ_mcp.lua import leader_message as leader_lua

    human_pid = cfg.human_id
    for from_pid in mb.unnotified_senders(human_pid):
        leader = await _leader_name(conn, from_pid)
        summary = f"{leader} has a message for you. Click to hear it."
        try:
            lines = await conn.execute_write(
                leader_lua.build_send_chat_notification(
                    human_pid, from_pid, summary
                ),
                perspective=False,
            )
        except Exception:
            log.warning(
                "Chat notification for P%d failed", from_pid, exc_info=True
            )
            continue
        _warn_if_notification_not_unique(
            lines, f"Chat notification for P{from_pid}"
        )
        if not any(l.startswith("CHAT_NOTIFY_SENT|") for l in lines):
            log.warning(
                "Chat notification for P%d not confirmed: %r", from_pid, lines
            )
            continue
        mb.mark_notified(human_pid, from_pid)
        log.info("Sent chat notification for messages from P%d", from_pid)


async def _handle_chat_notification_click(
    conn: GameConnection,
    mb: MessageMailbox,
    data: dict,
    cfg: HandoffConfig,
) -> None:
    """Callback: the human clicked a chat notification.

    Opens the native leader screen for the sending civ with all its messages
    that were not shown there yet, and a "Respond" / "Ignore" choice. No
    diplomacy session is involved; the buttons are handled in Lua
    (``leader_message.lua`` and the chat shim).

    If the screen cannot be opened (for example because it is already up),
    the messages become due for a new notification.
    """
    from civ_mcp.lua import leader_message as leader_lua

    try:
        human_pid = cfg.human_id
        from_pid = data.get("from", -1)
        msgs = mb.unpresented_from(human_pid, from_pid)
        if not msgs:
            log.warning(
                "Chat notification click for P%s, but it has no unshown "
                "messages",
                from_pid,
            )
            return
        text = leader_lua.format_leader_text([m.text for m in msgs])
        # One bubble, one animation: that of the newest message that has one.
        animation = next(
            (m.animation for m in reversed(msgs) if m.animation), ""
        )
        try:
            lines = await conn.execute_in_named_state(
                handoff.DIPLO_SHIM_STATE,
                leader_lua.build_show_leader_message(from_pid, text, animation),
            )
        except Exception:
            log.warning(
                "Leader message for P%d failed", from_pid, exc_info=True
            )
            mb.reset_notified(msgs)
            return
        if not any(l.startswith("LEADER_MESSAGE_SHOWN|") for l in lines):
            log.warning(
                "Leader message for P%d was not shown: %r", from_pid, lines
            )
            mb.reset_notified(msgs)
            return
        mb.mark_presented(msgs)
        # A reply typed without a leader name goes to this civ.
        mb.set_last_inbound_sender(human_pid, from_pid)
        log.info(
            "Showed %d message(s) from P%d on the leader screen",
            len(msgs),
            from_pid,
        )
    except Exception:
        log.warning("_handle_chat_notification_click failed", exc_info=True)


async def _handle_human_chat(
    conn: GameConnection,
    mb: MessageMailbox,
    data: dict,
    cfg: HandoffConfig,
    gs: GameState,
) -> None:
    """Human typed a message in the native chat panel — route to the mailbox.

    The recipient is resolved by :func:`_resolve_chat_recipient` (which may
    strip a leader-name prefix from ``data["text"]``). If no recipient can be
    resolved, a hint is echoed back to the human's chat log.
    """
    async def _hint(hint: str) -> None:
        try:
            await conn.execute_in_named_state(
                handoff.CHAT_SHIM_STATE,
                handoff.build_send_chat_message_lua(
                    human_pid, human_pid, FreeText(hint)
                ),
            )
        except Exception:
            log.warning("Chat hint echo failed", exc_info=True)

    human_pid = data.get("from", cfg.human_id)
    try:
        text = data.get("text", "")
        if not text:
            return
        try:
            turn = await _current_turn(conn)
        except Exception:
            log.warning(
                "Human chat: could not read the game turn, message %r not "
                "delivered",
                text,
                exc_info=True,
            )
            await _hint("(Message not delivered: the game could not be read. "
                        "Please send it again.)")
            return
        target = await _resolve_chat_recipient(conn, mb, data, cfg)
        log.info(
            "Human chat: from P%d, text=%r, resolved target=%s",
            human_pid, text, target,
        )
        if target is None:
            await _hint("(No recipient resolved. Address a leader by "
                        "name or reply after they message you.)")
            return
        final_text = data.get("text", text)
        mb.post(Message(
            from_player=human_pid,
            to_player=target,
            text=final_text,
            turn=turn,
            direction="in",
        ))
    except Exception:
        log.warning("_handle_human_chat failed", exc_info=True)


async def _resolve_chat_recipient(
    conn: GameConnection,
    mb: MessageMailbox,
    data: dict,
    cfg: HandoffConfig,
) -> int | None:
    """Decide which managed civ a human's chat message is addressed to.

    The native chat pulldown cannot target managed civs (they are AI to the
    engine during another player's turn), so routing is decided here, in
    priority order:

    1. Explicit whisper ``targetID`` that is a managed civ.
    2. A leader/civ name prefix in the text (stripped from the stored text).
    3. Reply to last sender (most recent managed civ that messaged this human).
    4. ``None`` — caller echoes a hint.
    """
    human_pid = cfg.human_id

    # 1. Explicit whisper target that is a managed civ.
    target_id = data.get("to", -1)
    if isinstance(target_id, int) and target_id in cfg.managed_ids:
        return target_id

    text = data.get("text", "")

    # 2. Name-in-text prefix. Resolve via the roster: {pid: (civ, leader, alive)}.
    roster = await handoff.get_roster(conn, cfg.managed_ids)
    if roster:
        # Longest leader-name-first so longer names win prefix matches.
        candidates = sorted(roster.items(), key=lambda kv: -len(kv[1][1]))
        for pid, (civ, leader, _alive) in candidates:
            if pid == human_pid:
                continue
            for name in (leader, civ):
                if name and name != "?" and text.lower().startswith(name.lower()):
                    # Strip the matched prefix from the stored text.
                    data["text"] = text[len(name):].lstrip(" :,-")
                    return pid

    # 3. Reply to last sender.
    last = mb.last_inbound_sender(human_pid)
    if last is not None and last in cfg.managed_ids:
        return last

    return None


async def _logged(
    ctx: Context,
    tool_name: str,
    params: dict[str, Any],
    fn: Callable[[], Awaitable[str]],
    *,
    tiles: set[tuple[int, int]] | None = None,
) -> str:
    """Run a tool function with timing, error handling, and logging."""
    logger = _get_logger(ctx)
    turn = logger._turn or "?"
    try:
        refusal = await _check_turn_gate(ctx, tool_name, params)
    except Exception:
        # Fail closed: an unverified call must not act on the game.
        log.error("Turn-gate check failed, refusing %s", tool_name, exc_info=True)
        refusal = (
            f"{tool_name} refused: the turn-ownership check failed, so the "
            "server could not confirm it is your turn. Try again; if it "
            "keeps failing, tell the operator to check the server log."
        )
    if refusal is not None:
        log.info("[T%s] %s(%s) GATED", turn, tool_name, _param_summary(params))
        await logger.log_error(tool_name, refusal)
        return refusal
    start = time.monotonic()
    try:
        result = await fn()
    except (LuaError, ValueError) as e:
        result = f"Error: {e}"
        ms = int((time.monotonic() - start) * 1000)
        log.info(
            "[T%s] %s(%s) ERR %dms: %s",
            turn,
            tool_name,
            _param_summary(params),
            ms,
            _result_summary(result),
        )
        await logger.log_error(tool_name, result)
        return result
    except ConnectionError as e:
        result = str(e)
        ms = int((time.monotonic() - start) * 1000)
        log.info(
            "[T%s] %s(%s) ERR %dms: %s",
            turn,
            tool_name,
            _param_summary(params),
            ms,
            _result_summary(result),
        )
        await logger.log_error(tool_name, result)
        # The error goes back to the caller as it is. The server never
        # restarts or reloads the game on its own.
        return result
    except Exception:
        # Unexpected errors are turned into a tool error by FastMCP without
        # any log line, so record the traceback here before passing it on.
        ms = int((time.monotonic() - start) * 1000)
        log.error(
            "[T%s] %s(%s) CRASHED %dms",
            turn,
            tool_name,
            _param_summary(params),
            ms,
            exc_info=True,
        )
        raise
    # Success — refresh heartbeat
    heartbeat.write("playing", turn=turn or 0)
    ms = int((time.monotonic() - start) * 1000)
    log.info(
        "[T%s] %s(%s) OK %dms: %s",
        turn,
        tool_name,
        _param_summary(params),
        ms,
        _result_summary(result),
    )
    await logger.log_tool_call(tool_name, params, result, ms)
    try:
        await _get_spatial(ctx).record(tool_name, params, result, ms, tiles=tiles)
    except Exception:
        pass
    return result

@mcp.tool(
        annotations={"readOnlyHint": True},
        meta={"anthropic/maxResultSizeChars": 500000},
)
async def get_turn_agent_reference(ctx: Context) -> str:
    """Get the turn agent reference instructions.
    Describes the game rules, game concepts and how to use the other tools.
    """
    return _load_instructions()

@mcp.tool(annotations={"readOnlyHint": True})
async def get_manager_reference(ctx: Context) -> str:
    """Get the manager instructions.
    Describes how to manage turn agents to play the game.
    """
    return _load_manager_instructions()

# ---------------------------------------------------------------------------
# Unified tools — get_full_game_state and execute_commands
# ---------------------------------------------------------------------------
# These two tools consolidate ~70 individual query/action tools into two.
# The code for the original tools is preserved in game_state.py and the
# lua/ modules — they're just not exposed as individual MCP tools.


# Turn timer — a soft pace limit on each seat's own turn.  The seat has
# 60 + <turn number> seconds, measured from the first get_full_game_state
# completion while it holds the clock (the slow orientation fetch itself
# costs no budget).  Nothing is actually terminated when the budget runs
# out: execute_commands merely appends a yellow-card warning, to nudge the
# agent toward an imperfect-but-timely turn instead of endless deliberation.
_TURN_TIMER_BASE_SECONDS = 60

# Assumed thinking speed, used to express the remaining time as a word
# budget.  INSTRUCTIONS.md quotes the same figure to the agents.
_THINKING_WORDS_PER_SECOND = 100


def _start_turn_timer(seat: Seat, own: TurnOwnership) -> None:
    """Start the seat's turn timer, unless it already runs for this turn.

    Only the *first* get_full_game_state completion of a turn starts the
    clock — later calls that same turn leave it running.  Reads made while
    another player is on the clock never start it, so scouting during
    someone else's turn does not eat the budget.
    """
    if own.local_player != seat.player_id:
        return
    if own.turn is None or seat.timer_turn == own.turn:
        return
    seat.timer_turn = own.turn
    seat.timer_start = time.monotonic()
    log.info("[T%s] turn timer started for P%s", own.turn, seat.player_id)


async def _turn_timer_warning(seat: Seat, conn: GameConnection) -> str | None:
    """Yellow-card text when the seat is over budget on its own turn."""
    if seat.timer_start is None or seat.timer_turn is None:
        return None
    # Judge against the live game, not the stale timer: a timer left over
    # from an earlier turn (the agent never oriented this turn) never fires.
    own = await handoff.try_ownership(conn)
    if own.turn != seat.timer_turn or own.local_player != seat.player_id:
        return None
    budget = _TURN_TIMER_BASE_SECONDS + seat.timer_turn
    over = (time.monotonic() - seat.timer_start) - budget
    if over <= 0:
        return None
    return (
        f"\n\n⚠ YELLOW CARD: you have exceeded the turn time limit "
        f"(over by {over:.0f}s; your budget is {budget}s = "
        f"{_TURN_TIMER_BASE_SECONDS} + turn number). The turn will be terminated if this happens again. "
        "Accept an imperfect solution and finish your turn."
    )


# Serialized although it only reads the game: it consumes the seat's pending
# turn report and replaces its snapshot baseline.  It is also turn-gated,
# see _TURN_GATED_READS.
@seat_tool(
    serialized=True,
    annotations={"readOnlyHint": True},
    meta={"anthropic/maxResultSizeChars": 500000},
)
async def get_full_game_state(ctx: Context) -> str:
    """Get the complete game state in a single call.

    Returns all game information needed to plan your turn: overview, units,
    cities, diplomacy, research, trade routes, resources, victory progress,
    religion, governors, policies, city-states, builder tasks, great people,
    world congress, notifications, strategic map, and your diary (long-term
    plans and the next-turn plan you wrote last turn).

    This replaces all individual get_* query tools. Call this once at the
    start of your turn to orient yourself, then issue commands via
    execute_commands.

    Call wait_for_turn first and wait for its answer: this tool is refused
    while another player is on the clock, so it must not be sent in the same
    message as wait_for_turn.
    """
    gs = _get_game(ctx)

    async def _run():
        app = _app(ctx)
        text = await gs.get_full_game_state(app.handoff_config.managed_ids)
        status: TurnOwnership = await handoff.get_ownership(gs.conn)
        logger = _get_logger(ctx)
        if status is not None:
            logger.set_turn(status.turn)
            spatial = _get_spatial(ctx)
            spatial.set_turn(status.turn)
            try:
                civ, seed = await gs.get_game_identity()
                logger.bind_game(civ, seed)
                spatial.bind_game(civ, seed)
                heartbeat.bind_game(civ, seed)
                gs.spatial = spatial
            except Exception:
                pass

        # Prepend the deferred post-turn report (snapshot diff, threats,
        # warnings) stashed when this seat ended its last turn. Built once —
        # on the first get_full_game_state call after the seat is back on the
        # clock — then consumed, so subsequent calls this turn don't re-diff
        # against a stale baseline. Only built when we actually hold the
        # local-player slot; otherwise the snapshot is mid-round and querying
        # stalls the AI processing the turn.
        try:
            seat = _get_seat(ctx)
            pending = seat.pending_report
            if pending is not None:
                own = await handoff.try_ownership(gs.conn)
                if own.local_player == seat.player_id:
                    # Consume before building so a build failure can't loop.
                    seat.pending_report = None
                    from civ_mcp.end_turn import build_post_turn_report

                    try:
                        report = await build_post_turn_report(
                            gs,
                            pending.snapshot,
                            pending.turn_before,
                            own.turn,
                            pending.threats_before,
                        )
                        text = (
                            "\n=== TURN ROLLOVER REPORT ===\n" + report + "\n\n" + text
                        )
                    except Exception:
                        log.warning(
                            "Deferred turn report failed", exc_info=True
                        )
                        text = (
                            "=== TURN REPORT ===\n"
                            "Turn report failed to build; query state "
                            "directly.\n\n" + text
                        )
        except Exception:
            log.warning(
                "Failed to prepend deferred turn report", exc_info=True
            )

        # Append mailbox deals (managed civ proposals).
        try:
            mailbox = _get_mailbox(ctx)
            if mailbox is not None:
                seat = _get_seat(ctx)
                pending = mailbox.get_pending_for(seat.player_id)
                sent = mailbox.get_sent_by(seat.player_id)
                if pending or sent:
                    text += "\n\n=== DEAL MAILBOX ==="
                    for p in pending:
                        text += f"\n\nIncoming from P{p.from_player}"
                        text += f" (proposal {p.proposal_id}):"
                        if p.items_from_proposer:
                            text += "\n  They offer:"
                            for item in p.items_from_proposer:
                                text += _format_mailbox_item(item, indent="    ")
                        if p.items_from_target:
                            text += "\n  They request:"
                            for item in p.items_from_target:
                                text += _format_mailbox_item(item, indent="    ")
                        text += "\n  Use execute_commands with action='respond_to_trade'"
                        text += f" (other_player_id={p.from_player}, accept=True/False)"
                    for p in sent:
                        text += f"\n\nOutgoing to P{p.to_player}"
                        text += f" (proposal {p.proposal_id}): awaiting response."
        except Exception:
            log.warning("Failed to append mailbox deals", exc_info=True)

        # Append diplo mailbox (response-able actions to managed civs).
        try:
            app = _app(ctx)
            diplo_mb = app.diplo_mailbox
            if diplo_mb is not None:
                seat = _get_seat(ctx)
                incoming = diplo_mb.get_pending_for(seat.player_id)
                outgoing = diplo_mb.get_sent_by(seat.player_id)
                if incoming or outgoing:
                    text += "\n\n=== DIPLOMACY MAILBOX ==="
                    for p in incoming:
                        text += (
                            f"\n\nIncoming from P{p.from_player}"
                            f" (proposal {p.proposal_id}): {p.action_name}"
                        )
                        text += (
                            "\n  Use execute_commands with "
                            "action='respond_to_diplo_action'"
                            f" (other_player_id={p.from_player}, "
                            "accept=True/False)"
                        )
                        text += (
                            "\n  (accepting executes the agreement "
                            "immediately on your turn)"
                        )
                    for p in outgoing:
                        if p.status == "pending":
                            status_text = "awaiting response"
                        elif p.status == "accepted":
                            status_text = (
                                "accepted but execution did not complete "
                                "(it will not be retried)"
                            )
                        elif p.status == "executed":
                            status_text = "took effect"
                        else:
                            status_text = "rejected"
                        text += (
                            f"\n\nOutgoing to P{p.to_player}"
                            f" (proposal {p.proposal_id}): {p.action_name}"
                            f" — {status_text}."
                        )
        except Exception:
            log.warning("Failed to append diplo mailbox", exc_info=True)

        # Append chat messages (managed-player messaging).
        try:
            app = _app(ctx)
            mb = app.message_mailbox
            if mb is not None:
                seat = _get_seat(ctx)
                msgs = mb.for_player(seat.player_id, limit=50)
                if msgs:
                    text += "\n\n=== MESSAGES ==="
                    for m in msgs:
                        if m.from_player == seat.player_id:
                            who = "To"
                            other = m.to_player
                        else:
                            who = "From"
                            other = m.from_player
                        text += f"\n[{who} P{other} (T{m.turn})] {m.text}"
        except Exception:
            log.warning("Failed to append messages", exc_info=True)

        # The turn timer starts now, at completion: get_full_game_state's
        # own (slow) runtime is not charged against the seat's budget.
        _start_turn_timer(_get_seat(ctx), status)
        timer_str = await get_turn_timer(ctx)
        text += f"\n\n=== TURN TIMER ===\n{timer_str}"

        return text

    return await _logged(ctx, "get_full_game_state", {}, _run)


@seat_tool(serialized=True)
async def execute_commands(ctx: Context, commands_json: str) -> str:
    """Execute a batch of game commands sequentially. This is your main interface for taking actions in the game.
    See the agent_reference for the full specification of each command.
    """
    gs = _get_game(ctx)
    app = _app(ctx)
    seat = _get_seat(ctx)

    async def _run():
        # Parse once to check for mailbox-aware trade commands.
        try:
            commands: list[dict] = json.loads(commands_json)
        except json.JSONDecodeError as e:
            return f"Invalid JSON: {e}"
        if not isinstance(commands, list):
            return "Error: commands_json must be a JSON array."

        # Whitelist of actions documented in this tool's doc comment. Any
        # command whose action is not in this set aborts the whole batch —
        # nothing executes — so an unknown/typo'd action can never reach the
        # engine.
        _ALLOWED_ACTIONS = frozenset({
            # Units.  Everything beyond move/attack/skip goes through the
            # generic unit_action command (fortify, heal, sleep, alert,
            # automate, delete, formations, promote, upgrade, builder ops,
            # spread religion, trader teleport, spy travel/missions, ...).
            "move_unit", "attack_unit", "unit_action",
            "skip_unit", "skip_remaining_units",
            # Settling & cities
            "found_city", "resolve_city_capture", "set_city_production",
            "purchase_item", "set_city_focus",
            "purchase_tile", "city_attack",
            # Map tacks (district planning markers)
            "place_map_tack", "remove_map_tack",
            # Research & civics
            "set_research", "set_civic",
            # Diplomacy & trade.  No diplomacy_respond/get_diplomacy_sessions
            # or engine respond_to_deal: AI-initiated diplomacy toward an
            # agent is auto-resolved by end_turn (_auto_clear_diplomacy) —
            # silent decline/dismiss, wars reported in the turn report.
            "send_diplomatic_action", "propose_peace",
            "form_alliance", "propose_trade",
            "respond_to_trade", "respond_to_diplo_action",
            # Messaging (managed-player chat)
            "send_message",
            # Governance
            "set_policies", "change_government", "appoint_governor",
            "assign_governor", "promote_governor", "send_envoy",
            "levy_military", "choose_dedication",
            # Religion & Great People
            "choose_pantheon", "found_religion", "recruit_great_person",
            "patronize_great_person", "reject_great_person",
            # Trade routes
            "make_trade_route",
            # No World Congress commands: agents do not vote (end_turn.py).
        })
        if not all(isinstance(cmd, dict) for cmd in commands):
            return (
                "Error: refusing to execute commands — every command must be "
                'an object like {"action": ..., "params": {...}}.'
            )
        unknown = sorted(
            {str(cmd.get("action", "")) for cmd in commands}
            - _ALLOWED_ACTIONS
        )
        if unknown:
            return (
                "Error: refusing to execute commands — unknown action(s): "
                + ", ".join(unknown)
                + ". Only actions listed in the execute_commands doc "
                "comment are permitted."
            )

        # Validate every command's params before anything runs. Params are
        # untyped JSON and end up interpolated into Lua source, both by the
        # routing below and by the builders behind the executor, so a value
        # that is not plain data aborts the whole batch (see
        # command_executor.sanitize_params).
        for cmd in commands:
            try:
                cmd["params"] = _sanitize_params(
                    cmd.get("action", ""), cmd.get("params", {})
                )
            except _ParamError as e:
                log.warning("execute_commands rejected a parameter: %s", e)
                return (
                    "Error: refusing to execute commands — invalid "
                    f"parameter: {e}. Nothing was executed."
                )

        results: list[str] = []
        remaining: list[dict] = []
        for cmd in commands:
            action = cmd.get("action", "")
            params = cmd.get("params", {})
            if action == "send_message":
                # Managed-player chat — never reaches the engine or the
                # executor (_send_message reports a missing mailbox itself).
                result = await _send_message(app, seat, params)
                results.append(f"send_message: {result}")
                continue
            if action == "propose_trade" and app.mailbox is not None:
                target = params.get("other_player_id", -1)
                if (target == -1):
                    results.append(
                        "propose_trade: other_player_id is required in params"
                    )
                    continue

                # First verify no peace or alliance items are present (those are handled by propose_peace/form_alliance).
                if(params.get("offer_peace") or params.get("offer_alliance")):
                    results.append(
                        "propose_trade: peace/alliance items are not allowed in propose_trade; use propose_peace/form_alliance instead."
                    )
                    continue

                # Open Borders requires the Early Empire civic on the party
                # granting it (offer_open_borders → proposer grants;
                # request_open_borders → target grants). The mailbox
                # forced-deal path bypasses the engine's own validation, so
                # guard here to avoid filing/executing a deal that the engine
                # path would otherwise accept. Covers both the mailbox target
                # and the engine target within this block.
                ob_err = await _check_open_borders_civics(
                    gs, seat.player_id, target, params
                )
                if ob_err:
                    results.append(f"propose_trade: {ob_err}")
                    continue

                if target in app.handoff_config.managed_ids:
                    # Managed target — route through mailbox.
                    result = await _mailbox_propose_trade(
                        app, seat, target, params
                    )
                    results.append(f"propose_trade: {result}")
                    continue
                # Non-managed target — convert flat params and pass to engine.
                offer_items, request_items = _parse_trade_params(params)
                converted = {
                    "other_player_id": target,
                    "offer_items": offer_items,
                    "request_items": request_items,
                }
                cmd["params"] = converted
                remaining.append(cmd)
                continue
            elif (
                action in ("propose_peace", "form_alliance")
                and app.mailbox is not None
            ):
                target = params.get("other_player_id", -1)
                if target in app.handoff_config.managed_ids:
                    # Managed target — the default AI would auto-answer a
                    # peace/alliance proposal inside SendWorkingDeal, so route
                    # through the deal mailbox instead.  Check eligibility
                    # first (same guards the engine path uses), then convert
                    # to a propose_trade mailbox filing.
                    kind = "MAKE_PEACE" if action == "propose_peace" else "ALLIANCE"
                    if kind == "ALLIANCE":
                        alliance_type = params.get("alliance_type")
                        if not alliance_type:
                            results.append(
                                "form_alliance: alliance_type is required "
                                "(MILITARY|RESEARCH|CULTURAL|ECONOMIC|RELIGIOUS)"
                            )
                            continue
                    ok, reason = await _check_proposal_eligibility(
                        gs, target, kind
                    )
                    if not ok:
                        results.append(f"{action}: {reason}")
                        continue
                    if kind == "MAKE_PEACE":
                        params["offer_peace"] = True
                    else:
                        params["offer_alliance"] = alliance_type
                        params.pop("alliance_type", None)
                    result = await _mailbox_propose_trade(
                        app, seat, target, params
                    )
                    results.append(f"{action}: {result}")
                    continue

                # Unmanaged target — fall through to gs.propose_peace /
                # gs.form_alliance (the default AI responds). These don't accept
                # trade items so strip them.
                cmd_buf: dict = {"action": action, "params": {"other_player_id": target}}
                if (action == "form_alliance"):
                    alliance_type = params.get("alliance_type")
                    if alliance_type:
                        cmd_buf["params"]["alliance_type"] = alliance_type
                remaining.append(cmd_buf)
                continue
            elif action == "send_diplomatic_action" and app.diplo_mailbox is not None:
                target = params.get("other_player_id", -1)
                # The diplo action arrives under either key: the documented
                # engine kwarg `action` or the mailbox convention
                # `action_name`. Read both so a mailbox-eligible proposal
                # can never leak to the engine path (where the target's
                # built-in AI would auto-answer it).
                action_name = params.get("action_name") or params.get("action") or ""
                # Only response-able actions (friendship/delegation/embassy)
                # to a managed target (another agent or the human) are
                # mailbox-routed. One-way actions (denounce, war
                # declarations) always go to the engine, and so do
                # response-able actions to non-managed (built-in AI) civs —
                # the AI responding is the correct behaviour there.
                if (
                    target in app.handoff_config.managed_ids
                    and action_name in RESPONSEABLE_DIPLO_ACTIONS
                ):
                    if target == app.handoff_config.human_id:
                        # Agent→human: pre-check validity so the human is
                        # never asked to answer a doomed proposal (already
                        # friends, obsolete delegation, ...). Managed-agent
                        # targets skip this — parity with the existing flow,
                        # and the accept-time recipe re-validates before
                        # executing anyway.
                        ok, reason = await _check_diplo_action_validity(
                            gs, target, action_name
                        )
                        if not ok:
                            results.append(
                                f"send_diplomatic_action: {action_name} to "
                                f"P{target} is not valid: {reason}"
                            )
                            continue
                    result = await _mailbox_propose_diplo(
                        app, seat, target, action_name
                    )
                    results.append(f"send_diplomatic_action: {result}")
                    continue
                # Non-managed target or one-way action — engine path.
                remaining.append(cmd)
                continue
            elif action == "respond_to_trade":
                # Answers a deal-mailbox proposal and nothing else.  The
                # engine executor has no such command (AI-initiated deals are
                # resolved by end_turn), so a call without a matching proposal
                # is answered here and never passed on.
                target = params.get("other_player_id", -1)
                accept = params.get("accept", False)
                if isinstance(accept, str):
                    accept = accept.lower() in ("true", "yes", "1", "accept")
                mailbox = app.mailbox
                pending = (
                    mailbox.get_pending_for(seat.player_id)
                    if mailbox is not None
                    else []
                )
                proposal = next(
                    (p for p in pending if p.from_player == target), None
                )
                if proposal is None:
                    result = (
                        f"No pending trade proposal from P{target}. Pending "
                        "proposals are listed under DEAL MAILBOX in "
                        "get_full_game_state; one that was already answered "
                        "cannot be answered again."
                    )
                elif accept:
                    result = await _execute_mailbox_deal(
                        gs, mailbox, proposal, seat.player_id
                    )
                else:
                    mailbox.reject(proposal.proposal_id)
                    result = f"Deal from P{target} rejected."
                results.append(f"respond_to_trade: {result}")
                continue
            elif action == "respond_to_diplo_action":
                # Like respond_to_trade: only ever answers a mailbox proposal.
                target = params.get("other_player_id", -1)
                accept = params.get("accept", False)
                if isinstance(accept, str):
                    accept = accept.lower() in ("true", "yes", "1", "accept")
                # Look up a pending diplo proposal from `target` to this seat.
                diplo_mb = app.diplo_mailbox
                if diplo_mb is not None:
                    pending = diplo_mb.get_pending_for(seat.player_id)
                    proposal = next(
                        (p for p in pending if p.from_player == target), None
                    )
                    if proposal is not None:
                        label = _DIPLO_ACTION_LABELS.get(
                            proposal.action_name, proposal.action_name
                        )
                        if accept:
                            # Record the decision, then execute the agreed
                            # action right here: this seat IS the target and
                            # is on its turn, so the target-local recipe can
                            # run immediately (DIPLO_EXECUTION_PLAN.md §4).
                            # ok comes only from the verification flip —
                            # never from an OK print.
                            diplo_mb.accept(proposal.proposal_id)
                            try:
                                ok, msg = await _execute_diplo_agreement(
                                    gs,
                                    gs.conn,
                                    proposal.from_player,
                                    seat.player_id,
                                    proposal.action_name,
                                )
                            except Exception as e:  # pragma: no cover
                                ok, msg = False, f"execution error: {e}"
                            if ok:
                                diplo_mb.mark_executed(proposal.proposal_id)
                                result = (
                                    f"Accepted P{target}'s {label} proposal "
                                    f"— took effect ({msg})."
                                )
                            else:
                                # Honest failure: no retry loops, the
                                # proposer simply never hears "took effect".
                                diplo_mb.remove(proposal.proposal_id)
                                result = (
                                    f"Error: accepted P{target}'s {label} "
                                    f"proposal but it did not take effect: "
                                    f"{msg}. The proposal was dropped."
                                )
                        else:
                            diplo_mb.reject(proposal.proposal_id)
                            result = (
                                f"Rejected P{target}'s "
                                f"{proposal.action_name} proposal."
                            )
                        results.append(f"respond_to_diplo_action: {result}")
                        continue
                results.append(
                    "respond_to_diplo_action: No pending diplomacy proposal "
                    f"from P{target}. Pending proposals are listed under "
                    "DIPLOMACY MAILBOX in get_full_game_state; one that was "
                    "already answered cannot be answered again."
                )
                continue
            remaining.append(cmd)

        # Pass remaining commands to the executor.
        if remaining:
            rem_json = json.dumps(remaining)
            rest_result = await _execute_commands(gs, rem_json, len(results))
            if results:
                results.append(rest_result)
            else:
                return rest_result

        return "\n".join(results) if results else "No commands to execute."

    result = await _logged(ctx, "execute_commands", {}, _run)
    # Dismiss any popups the batch produced — once, shortly after the batch
    # (never per command). The fire-time guard no-ops unless a managed
    # agent is on the clock.
    app.popup_watcher.schedule_post_batch_dismiss()
    # Over-budget turns get a yellow card appended — a warning only, the
    # commands above were executed regardless.
    warning = await _turn_timer_warning(seat, gs.conn)
    if warning:
        result += warning
    return result


@seat_tool(annotations={"readOnlyHint": True})
async def get_turn_timer(ctx: Context) -> str:
    """Check how much time you have left to play this turn.

    Your turn timer starts when get_full_game_state first completes on your
    turn (that call's own runtime is not counted against you), and your
    budget is 60 + <turn number> seconds. Once the budget is spent,
    execute_commands appends a yellow-card warning.
    """
    gs = _get_game(ctx)
    seat = _get_seat(ctx)

    async def _run():
        own = await handoff.try_ownership(gs.conn)
        if own.turn is None:
            return (
                "Could not read the current turn — the game may not have a "
                "save loaded."
            )
        budget = _TURN_TIMER_BASE_SECONDS + own.turn
        if seat.timer_start is None or seat.timer_turn != own.turn:
            return (
                f"Turn {own.turn}: your turn timer has not started yet. It "
                "starts when get_full_game_state first completes on your "
                f"turn; your budget will be {budget}s "
                f"({_TURN_TIMER_BASE_SECONDS} + turn number)."
            )
        elapsed = time.monotonic() - seat.timer_start
        remaining = budget - elapsed
        if remaining >= 0:
            return (
                f"Turn {own.turn}: {remaining:.0f}s remaining of your "
                f"{budget}s budget, that is roughly "
                f"{(_THINKING_WORDS_PER_SECOND * remaining):.0f} words worth "
                "of thinking. "
                f"Elapsed: {elapsed:.0f}s."
            )
        return (
            f"Turn {own.turn}: TIME EXCEEDED — {(-remaining):.0f}s over your "
            f"{budget}s budget ({_TURN_TIMER_BASE_SECONDS} + turn number). "
            "execute_commands now "
            "appends a yellow-card warning. Accept an imperfect solution "
            "and finish your turn."
        )

    return await _logged(ctx, "get_turn_timer", {}, _run)


# ---------------------------------------------------------------------------
# Seats and turn ownership (human-vs-agent mode)
# ---------------------------------------------------------------------------
# These tools exist only when the server was started with
# CIV_MCP_AGENT_PLAYERS set; main() removes them otherwise.


@mcp.tool(annotations={"readOnlyHint": True})
async def get_seats(ctx: Context) -> str:
    """List the players in this shared game and which agent seats are free.

    This game has a human playing in the Civ 6 UI plus one or more agent
    seats. Call this first, then claim_seat(player_id=N) to take a civ.
    """
    app = _app(ctx)
    cfg = app.handoff_config
    registry = app.seats
    conn = app.game.conn
    roster = await handoff.get_roster(conn, cfg.managed_ids)

    def _name(pid: int) -> str:
        civ, leader, alive = roster.get(pid, ("?", "?", True))
        dead = "" if alive else " [ELIMINATED]"
        return f"{civ} ({leader}){dead}"

    lines = [f"Human player: P{cfg.human_id} {_name(cfg.human_id)} — plays in the UI"]
    lines.append("Agent seats:")
    for seat in registry.seats:
        held = "claimed" if seat.claimed else "FREE"
        client = f" by {seat.client_name}" if seat.claimed and seat.client_name else ""
        lines.append(f"  P{seat.player_id} {_name(seat.player_id)} — {held}{client}")
    lines.append("")
    lines.append(
        "Call claim_seat(player_id=N) to take a FREE seat. A claimed seat "
        "belongs to whoever holds its seat token."
    )

    own = await handoff.try_ownership(conn)
    lines.append("")
    if own.local_player in roster:
        on_clock = f"P{own.local_player} {_name(own.local_player)}"
    elif own.local_player is None:
        on_clock = "unknown"
    else:
        on_clock = f"P{own.local_player} (built-in AI)"
    lines.append(f"Turn {own.turn} — on the clock: {on_clock}")
    if not own.handler_installed:
        lines.append(
            "WARNING: the turn-handoff hook is not armed. Turns will not pass "
            "to agent seats until reinstall_handoff() is called."
        )
    return "\n".join(lines)


@mcp.tool()
async def claim_seat(ctx: Context, player_id: int) -> str:
    """Take control of a free agent seat. Returns the seat token that owns it.

    Args:
        player_id: Player id of the civ to play. See get_seats().

    The game tools take the token as their seat_token parameter and act for
    the seat it belongs to, so whoever holds the token plays the civ. A manager
    agent claims the seat and gives the token to the turn agent playing it. You
    can claim several seats; each has its own token.

    get_full_game_state and the write tools work only during the seat's own
    turn. The smaller read tools answer for that civ at any time.
    """
    app = _app(ctx)
    seat, message = app.seats.claim(player_id, seats_mod.client_name(ctx))
    if seat is None:
        return message
    log.info("Seat P%s claimed by %s", player_id, seat.client_name or "unknown client")
    roster = await handoff.get_roster(app.game.conn, (player_id,))
    if player_id in roster:
        civ, leader, _alive = roster[player_id]
        seat.label = f"{civ} ({leader})"
        who = f"P{player_id} — {civ} led by {leader}"
    else:
        who = f"P{player_id} (the game is not reachable yet, so its civ is unknown)"
    own = await handoff.try_ownership(app.game.conn)
    if own.local_player == player_id:
        # Claimed straight onto the clock — treat it as a turn start for
        # the (delayed, guarded) popup dismissal.
        app.popup_watcher.schedule_turn_start_dismiss()
    return (
        f"Seat claimed: {who}.\n"
        f"seat_token: {seat.token}\n"
        "Pass this token as the seat_token parameter of every game tool. "
        "Whoever holds it plays this civ, so give it only to the agent that "
        "plays this seat. It is valid until the seat is released or the "
        "server restarts; a lost token cannot be recovered.\n"
        f"{handoff.describe_ownership(own, app.handoff_config, player_id)}\n"
        "get_full_game_state and the write tools (moving units, production, "
        "research, diplomacy, end_turn) work only on its turn. Use "
        "wait_for_turn() to block until it is on the clock."
    )


@seat_tool()
async def release_seat(ctx: Context) -> str:
    """Give up the seat this token owns so it can be claimed again."""
    seat = _app(ctx).seats.release(seats_mod.get_seat_token())
    if seat is None:
        return "You did not hold a seat."
    log.info("Seat P%s released", seat.player_id)
    return f"Released P{seat.player_id}. Its seat token is no longer valid."


@seat_tool(annotations={"readOnlyHint": True})
async def get_turn_status(ctx: Context) -> str:
    """Check whether it is your turn, without blocking.

    Use this to decide between acting now and waiting.
    """
    app = _app(ctx)
    seat = app.seats.resolve(seats_mod.get_seat_token())
    own = await handoff.try_ownership(app.game.conn)
    if seat is app.seats.default:
        return (
            f"Turn {own.turn}, on the clock: P{own.local_player}. "
            "You hold no seat — call get_seats() then claim_seat(player_id=N)."
        )
    text = handoff.describe_ownership(own, app.handoff_config, seat.player_id)
    if own.local_player is None:
        return (
            f"{text} The game may not have a save loaded yet — ask the human, "
            "or call wait_for_turn() to wait for it."
        )
    if own.on_turn(seat.player_id):
        return f"{text} Give your orders, then call end_turn()."
    return (
        f"{text} get_full_game_state and the write tools are refused. Call "
        "wait_for_turn() to block until your turn starts."
    )


@seat_tool(annotations={"readOnlyHint": True})
async def wait_for_turn(ctx: Context, timeout_seconds: float = 90.0) -> str:
    """Block until it is your turn.

    Args:
        timeout_seconds: How long to wait before returning. Capped at 600.

    Returns a short status telling you your turn has started.  Call update_diary()
    first to record your plans, then call wait_for_turn() to block until your next
    turn. Call it again on timeout — no diary interaction happens here.

    Send this call on its own and read its answer before calling anything
    else. get_full_game_state or execute_commands sent in the same message is
    refused, because it is answered while this call is still waiting.
    """
    app = _app(ctx)
    seat = app.seats.resolve(seats_mod.get_seat_token())
    if seat is app.seats.default:
        return (
            "You hold no seat — call get_seats() then claim_seat(player_id=N) "
            "before waiting for a turn."
        )
    timeout = max(1.0, min(float(timeout_seconds), 600.0))

    async def _wait_and_drain() -> str:
        seat.waiting_for_turn += 1
        try:
            report = await handoff.wait_for_turn(
                seat.game, seat, app.handoff_config, timeout
            )
        finally:
            seat.waiting_for_turn -= 1
        # If the turn actually started (not a timeout), report diplo
        # proposals this seat filed that the target has since answered.
        # Accepted ones were already executed at accept time on the target's
        # turn, so this only surfaces outcomes.
        diplo_mb = app.diplo_mailbox
        if diplo_mb is not None and diplo_mb.pending_count:
            try:
                own = await handoff.try_ownership(seat.game.conn)
            except Exception:
                own = None
            if own is not None and own.local_player == seat.player_id:
                drain = await _drain_diplo_proposals(diplo_mb, seat.player_id)
                if drain:
                    report = report + "\n\n=== DIPLOMACY RESOLVED ===\n" + "\n".join(
                        drain
                    )
        # Trade proposals this seat sent that have been answered. Only when
        # the turn really started, so a timeout does not use up the report.
        if app.mailbox is not None and report.startswith("Your turn"):
            deals = _drain_deal_answers(app.mailbox, seat.player_id)
            if deals:
                report = report + "\n\n=== TRADE PROPOSALS ANSWERED ===\n" + "\n".join(
                    deals
                )
        return report

    report = await _logged(
        ctx,
        "wait_for_turn",
        {"timeout_seconds": timeout},
        _wait_and_drain,
    )
    # Turn-start popup dismissal (single, delayed). Scheduled on every
    # return — timeout or not — and the fire-time guard no-ops unless this
    # seat is actually on the clock 5s later.
    app.popup_watcher.schedule_turn_start_dismiss()
    return report

@seat_tool(annotations={"readOnlyHint": True})
async def get_pathing_estimate(
    ctx: Context, unit_id: int, target_x: int, target_y: int
) -> str:
    """Estimate how many turns a unit needs to reach a destination.

    Args:
        unit_id: The unit's ID — the [id:N] value from the Units section
            of get_full_game_state
        target_x: Destination X coordinate
        target_y: Destination Y coordinate

    Returns estimated turns, path length, and reachable tiles this turn.
    """
    gs = _get_game(ctx)

    async def _run():
        lines: list[str] = await gs.conn.execute_write(build_pathing_estimate_query(unit_id, target_x, target_y))
        return "\n".join(lines)

    return await _logged(
        ctx,
        "get_pathing_estimate",
        {"unit_id": unit_id, "target_x": target_x, "target_y": target_y},
        _run,
    )

@seat_tool(annotations={"readOnlyHint": True})
async def get_combat_estimate(
    ctx: Context, unit_id: int, target_x: int, target_y: int
) -> str:
    """Estimate the outcome of one of your units attacking a tile.

    Uses the game's own combat preview, like the CAN ATTACK lines of the
    Units section, but for any tile you can currently see: the target may be
    out of range, out of movement reach, or owned by a player you are at
    peace with. Nothing is ordered.

    The target is what the unit would fight on that tile: a defensible
    district (city center, encampment), else the military unit, or for a
    religious attacker the religious unit there.

    Args:
        unit_id: The attacking unit's ID — the [id:N] value from the Units
            section of get_full_game_state
        target_x: Target tile X coordinate
        target_y: Target tile Y coordinate

    Returns the same line the Units section shows for a target: expected
    damage to both sides, each side's strength and the modifiers applied. It
    does not say whether the unit can reach or see the target. The estimate
    is made from the unit's current position, so position-dependent
    modifiers can change once it has moved.
    """
    gs = _get_game(ctx)

    async def _run():
        lines: list[str] = await gs.conn.execute_write(
            build_combat_estimate_query(unit_id, target_x, target_y)
        )
        return nr.narrate_combat_estimate(parse_combat_estimate(lines, unit_id))

    return await _logged(
        ctx,
        "get_combat_estimate",
        {"unit_id": unit_id, "target_x": target_x, "target_y": target_y},
        _run,
    )

@seat_tool(annotations={"readOnlyHint": True})
async def get_available_governors(ctx: Context) -> str:
    """Get all governors, including the ones not yet appointed.

    Shows governor points, every appointed governor and every governor still
    available to appoint, each with its full promotion tree: what each
    promotion does, which are owned, which can be taken now and what the
    locked ones require. Use appoint_governor to appoint one.
    """
    gs = _get_game(ctx)

    async def _run():
        return await gs.get_governors(include_unappointed=True)

    return await _logged(ctx, "get_available_governors", {}, _run)

@seat_tool(annotations={"readOnlyHint": True})
async def get_pantheon_beliefs(ctx: Context) -> str:
    """Get pantheon status and available beliefs for selection.

    Shows current pantheon (if any), faith balance, and all available
    pantheon beliefs with their bonuses. Use choose_pantheon to found one.
    """
    gs = _get_game(ctx)

    async def _run():
        status = await gs.get_pantheon_status()
        return nr.narrate_pantheon_status(status)

    return await _logged(ctx, "get_pantheon_beliefs", {}, _run)

@seat_tool(annotations={"readOnlyHint": True})
async def get_religion_beliefs(ctx: Context) -> str:
    """Get religion founding status, available religions, and available beliefs.

    Shows whether you've founded a religion, available religion types to choose,
    and beliefs grouped by class (Follower, Founder, Enhancer, Worship).
    Use found_religion to found a religion after your Great Prophet activates.
    """
    gs = _get_game(ctx)

    async def _run():
        status = await gs.get_religion_founding_status()
        return nr.narrate_religion_founding_status(status)

    return await _logged(ctx, "get_religion_beliefs", {}, _run)

@seat_tool(annotations={"readOnlyHint": True})
async def get_dedications(ctx: Context) -> str:
    """Get current era age, available dedications, and active ones.

    Shows era score thresholds, whether you're in a Golden/Dark/Normal age,
    and lists available dedication choices with their bonuses.
    Use choose_dedication to select one when required.
    """
    gs = _get_game(ctx)

    async def _run():
        status = await gs.get_dedications()
        return nr.narrate_dedications(status)

    return await _logged(ctx, "get_dedications", {}, _run)


@seat_tool(annotations={"readOnlyHint": True})
async def civilopedia_search(ctx: Context, query: str = "", section: str = "") -> str:
    """Find pages in the game's Civilopedia, its built-in rules encyclopedia.

    Args:
        query: Words to look for in page titles, e.g. "zone of control",
            "amenities" or "campus". Partial words work. The text of the
            pages is not searched, so prefer a single keyword.
        section: A section id to limit the search to, e.g. "CONCEPTS" or
            "UNITS".

    Three uses:
      - query given: the matching pages, each as "SECTION / PAGE_ID: Title".
      - only section given: every page of that section.
      - neither given: the list of sections.

    Read a page with civilopedia_page(page_id). The CONCEPTS section explains
    the game rules (movement, combat, loyalty, ...); the other sections have
    one page per unit, building, district, technology and so on.
    """
    gs = _get_game(ctx)

    async def _run():
        return await gs.civilopedia_search(query, section)

    return await _logged(
        ctx, "civilopedia_search", {"query": query, "section": section}, _run
    )


@seat_tool(annotations={"readOnlyHint": True})
async def civilopedia_page(ctx: Context, page_id: str, section: str = "") -> str:
    """Read one page of the game's Civilopedia.

    Args:
        page_id: The page id from civilopedia_search, e.g. "MOVEMENT_3". For
            game items it is the GameInfo type name used everywhere else,
            e.g. "UNIT_ARCHER", "DISTRICT_CAMPUS", "TECH_WRITING".
        section: Only needed when the same page id exists in several
            sections (every section has an "INTRO" page).

    Returns the page's stats, requirements and rules text. A name followed by
    an id in braces, like "Writing {TECH_WRITING}", links to another page:
    pass that id to civilopedia_page to read it.
    """
    gs = _get_game(ctx)

    async def _run():
        return await gs.civilopedia_page(page_id, section)

    return await _logged(
        ctx, "civilopedia_page", {"page_id": page_id, "section": section}, _run
    )

def _hang_message(result: str) -> str:
    """Agent-facing text for a "HANG:{turn}:{save}|..." end_turn result."""
    _, hang_turn, hang_save = result.split("|", 1)[0].split(":")
    return (
        f"The game stopped responding at turn {hang_turn}: the turn was "
        "ended but play did not move on. The server does not restart or "
        "reload the game on its own. Do not take further game actions; tell "
        f"the human. The most recent save for this turn is '{hang_save}'."
    )


@seat_tool(serialized=True, annotations={"destructiveHint": True})
async def end_turn(ctx: Context, force: bool = False) -> str:
    """End the current turn.

    Args:
        force: If unfinished actions block the turn (units without orders,
            empty policy slots, no production or research chosen, ...),
            end_turn returns the list of blockers and does NOT end the turn.
            Resolve them and call again, or pass force=true to end the turn
            anyway and leave them undone.

    After end_turn(), think about what to do next turn and call
    update_diary(next_turn_plan=..., long_term_plans=..., notes=...) to
    record your plans. Then call wait_for_turn() to block until your next
    turn starts.
    """
    gs = _get_game(ctx)

    # Check turn ownership up front.
    refusal = await _check_turn_gate(ctx, "end_turn", {"force": force})
    if refusal is not None:
        return refusal

    # Model ID comes from CIV_MCP_AGENT_MODEL env var (set by eval runner)
    env_model = os.environ.get("CIV_MCP_AGENT_MODEL", "")
    if env_model:
        _get_logger(ctx).set_agent_model(env_model)

    # Capture turn info for later use (map capture, heartbeat, etc.)
    _diary_turn = 0
    _diary_civ_type = None
    _diary_seed = None
    try:
        status: TurnOwnership = await handoff.get_ownership(gs.conn)
        _diary_turn = status.turn
        # Diary updates from now until wait_for_turn hands over the next
        # turn belong to the turn being ended.
        if status.turn is not None:
            gs._agent_turn = status.turn
        # Keep logger/spatial turn in sync
        _get_logger(ctx).set_turn(status.turn)
        _get_spatial(ctx).set_turn(status.turn)
    except Exception:
        log.warning("Failed to capture overview before end_turn", exc_info=True)
    try:
        _diary_civ_type, _diary_seed = await gs.get_game_identity()
    except Exception:
        log.warning("Failed to get game identity before end_turn", exc_info=True)

    # Advance the turn
    _seat = _get_seat(ctx)
    _seated = _app(ctx).seats.enabled and _seat is not _app(ctx).seats.default
    result = await _logged(
        ctx,
        "end_turn",
        {"force": force},
        lambda: gs.end_turn(_seat if _seated else None, force),
    )

    # end_turn returns "HANG:{turn}:{save}|..." when the turn did not move on
    # and no blocker explains it.  The server never restarts or reloads the
    # game on its own: the hang is reported (after the game-over recheck
    # below, see _hang_message) and the human decides what to do.

    # Clear stale camera events on successful turn advance
    from civ_mcp.end_turn import BLOCKERS_PREFIX

    turn_advanced = (
        "->" in result
        and not result.startswith(BLOCKERS_PREFIX)
        and "Error" not in result
    )
    if turn_advanced:
        _get_camera(ctx).clear()
        gs._end_turn_blocked = False
        # Update logger/spatial turn from result ("Turn X -> Y")
        m = re.search(r"Turn \d+ -> (\d+)", result)
        if m:
            new_turn = int(m.group(1))
            _get_logger(ctx).set_turn(new_turn)
            _get_spatial(ctx).set_turn(new_turn)
            heartbeat.write("playing", turn=new_turn)
        # Map capture — record terrain (first turn) + ownership delta
        if _diary_civ_type and _diary_seed:
            try:
                mc = _get_map_capture(ctx)
                mc.bind_game(_diary_civ_type, _diary_seed)
                capture_turn = new_turn if m else _diary_turn
                await mc.capture(gs.conn, capture_turn)
            except Exception:
                log.debug("Map capture failed", exc_info=True)
    elif "Turn paused" in result:
        gs._end_turn_blocked = True

    # Log structured game-over entry.
    # Also check on HANG — the game may have ended during AI processing but
    # InGame Lua froze, so end_turn returned HANG instead of GAME OVER.
    # The GameCore fallback in check_game_over can detect this.
    if "HANG:" in result and "GAME OVER" not in result:
        try:
            hang_check = await gs.check_game_over()
            if hang_check is not None:
                gs._last_game_over = hang_check
                vtype = (
                    hang_check.victory_type.replace("VICTORY_", "")
                    .replace("_", " ")
                    .title()
                )
                if hang_check.is_defeat:
                    result = (
                        f"GAME OVER — DEFEAT. {hang_check.winner_leader} "
                        f"of {hang_check.winner_name} won a {vtype} victory. "
                        f"The game has ended. No further actions are possible."
                    )
                else:
                    result = (
                        f"GAME OVER — VICTORY! You won a {vtype} victory! "
                        f"The game has ended."
                    )
        except Exception:
            log.debug("HANG game-over recheck failed", exc_info=True)

    if "GAME OVER" in result:
        heartbeat.write("finished", turn=_diary_turn or 0)
        try:
            gameover = gs._last_game_over
            if gameover is None:
                gameover = await gs.check_game_over()
            if gameover is not None:
                gs._last_game_over = None
                vtype = (
                    gameover.victory_type.replace("VICTORY_", "")
                    .replace("_", " ")
                    .title()
                )
                await _get_logger(ctx).log_game_over(
                    is_defeat=gameover.is_defeat,
                    winner_civ=gameover.winner_name,
                    winner_leader=gameover.winner_leader,
                    victory_type=vtype,
                    player_alive=gameover.player_alive,
                )
            else:
                log.error(
                    "GAME OVER detected but no GameOverStatus available "
                    "— outcome will be missing from log"
                )
        except Exception:
            log.warning("Failed to log game-over entry", exc_info=True)

    if result.startswith("HANG:"):
        log.warning("end_turn hang reported to the agent: %s", result)
        result = _hang_message(result)

    # Arm the watchdog after first successful end_turn so it starts
    # polling for game-over independently of future tool calls.
    if "GAME OVER" not in result:
        _get_watchdog(ctx).arm()

    return result


# ---------------------------------------------------------------------------
# Diary
# ---------------------------------------------------------------------------


@seat_tool(serialized=True)
async def update_diary(
    ctx: Context,
    next_turn_plan: str = "",
    long_term_plans: str = "",
    notes: str = "",
) -> str:
    """Record your plans for the next turn and your long-term strategy.

    Call this after end_turn() and before wait_for_turn() — once per turn
    cycle. The plans you write here will appear in get_full_game_state() at
    the start of your next turn. The entry is filed under the turn you just
    played, even if the next turn has already begun.

    Args:
        next_turn_plan: Your plan for the NEXT turn — what you intend to do
            when you get the turn back. This is overwritten each turn, so
            only the most recent entry matters. Be specific: mention unit
            movements, production choices, research targets.
        long_term_plans: Your long-term strategy — victory path, expansion
            goals, tech progression, diplomatic posture. Pass the complete
            current version when something changes. Leave empty to keep the
            existing long-term plans unchanged — the previous value persists.
        notes: Learnings worth remembering — game rules you discovered,
            mistakes you made and corrected, things the civilopedia taught
            you. Unlike the plan fields, notes are APPENDED to the existing
            notes each call rather than replacing them, so they accumulate
            across turns. Leave empty to leave the notes unchanged. Use this
            for durable facts (e.g. "tried to move onto an enemy unit's tile
            — illegal; must declare war first"), not transient plans.
    """
    gs = _get_game(ctx)
    try:
        path, game_turn = await gs.get_store_location()
        civ = await gs.get_civ_name()
    except Exception:
        log.warning("update_diary: could not locate the diary", exc_info=True)
        return "Could not detect current game. Is the game running?"

    # File the entry under the turn the agent is playing or just ended.
    # Without one (no wait_for_turn or end_turn since the server started or
    # a save was loaded), the agent is on the game's current turn.
    turn = gs._agent_turn
    if turn is None:
        turn = game_turn
    elif turn > game_turn:
        log.warning(
            "update_diary: tracked agent turn %s is after game turn %s; "
            "using the game turn",
            turn,
            game_turn,
        )
        turn = game_turn

    notes_in = notes.strip()
    try:
        store = load_store(path)
        record_entry(
            store,
            civ,
            turn,
            next_turn_plan.strip(),
            long_term_plans.strip(),
            notes_in,
        )
        save_store(path, store)
    except Exception:
        log.warning("update_diary: failed to write entry to %s", path, exc_info=True)
        return "Error: failed to write diary entry."
    log.info("Diary of %s updated for turn %s (%s)", civ, turn, path.name)

    parts = [f"Diary updated for turn {turn}."]
    if next_turn_plan.strip():
        parts.append(f"Next-turn plan recorded ({len(next_turn_plan)} chars).")
    if long_term_plans.strip():
        parts.append(f"Long-term plans recorded ({len(long_term_plans)} chars).")
    if notes_in:
        parts.append(f"Notes appended ({len(notes_in)} chars).")
    return " ".join(parts)

@seat_tool(annotations={"readOnlyHint": True})
async def get_trade_destinations(ctx: Context, unit_id: int) -> str:
    """List valid trade route destinations for a trader unit.

    Args:
        unit_id: The trader's ID — the [id:N] value from the Units section
            of get_full_game_state

    Shows domestic and international destinations. Use make_trade_route
    with target_x/target_y to start a route.
    """
    gs = _get_game(ctx)

    async def _run():
        dests = await gs.get_trade_destinations(unit_id)
        return nr.narrate_trade_destinations(dests)

    return await _logged(ctx, "get_trade_destinations", {"unit_id": unit_id}, _run)

# ---------------------------------------------------------------------------
# Utility tools
# ---------------------------------------------------------------------------


@seat_tool(serialized=True)
async def dismiss_popup(ctx: Context) -> str:
    """Dismiss any blocking popup in the game UI.

    Call this if you suspect a popup (e.g. historic moment, boost notification)
    is blocking interaction.
    """
    gs = _get_game(ctx)
    return await _logged(ctx, "dismiss_popup", {}, gs.dismiss_popup)


@mcp.tool(annotations={"destructiveHint": True})
async def run_lua(ctx: Context, code: str, context: str = "gamecore") -> str:
    """Run arbitrary Lua code in the game. Advanced escape hatch — prefer built-in tools.

    Development only: registered only when the server is started with
    CIV_MCP_ENABLE_LUA set. It is then exempt from turn gating — it works at
    any time, with or without a claimed seat.

    Args:
        code: Lua code to execute. Use print() for output, end with print("---END---").
        context: "gamecore" (default) for state queries.
                 "ingame" for commands and UI-dependent queries.

    Context differences:
      gamecore: Players[], GameInfo.*, Map.*, Game.* — simulation state.
                CANNOT use: UI.*, UnitManager.*, CityManager.*, notifications.
      ingame:   All APIs including UI.*, UnitManager.*, CityManager.*.
                Use for: moving units, setting research, diplomacy actions.

    Always use print() for output (not return).
    """
    gs = _get_game(ctx)
    return await _logged(
        ctx, "run_lua", {"context": context}, lambda: gs.execute_lua(code, context)
    )


# ---------------------------------------------------------------------------
# Save / Load
# ---------------------------------------------------------------------------


@mcp.tool(annotations={"readOnlyHint": True})
async def list_saves(ctx: Context) -> str:
    """List available save files (normal, autosave).

    Returns indexed list of saves. Use load_save(save_index=N) to load one.
    Call this before load_save to see what's available.
    """
    gs = _get_game(ctx)
    return await _logged(ctx, "list_saves", {}, gs.list_saves)


@mcp.tool(annotations={"destructiveHint": True})
async def load_save(ctx: Context, save_index: int) -> str:
    """Load a save file by index from the most recent list_saves() result.

    Args:
        save_index: Index number from list_saves output (1-based)

    The game will reload entirely. Wait ~10 seconds after calling this,
    then use get_game_overview to verify the loaded state.
    """
    gs = _get_game(ctx)
    return await _logged(
        ctx, "load_save", {"save_index": save_index}, lambda: gs.load_save(save_index)
    )


@mcp.tool(annotations={"destructiveHint": True})
async def load_game_save(ctx: Context, save_name: str) -> str:
    """Load a save file by name. No need to call list_saves first.

    Args:
        save_name: Save name without extension (e.g. "0_MCP_0079",
                   "0A_GROUND_CONTROL", "AutoSave_0221", "quicksave").

    Tries Lua-based loading first (fast, ~5s). If the save isn't found
    via Lua (common for autosaves/quicksaves), falls back to OCR menu
    navigation (~90s) after verifying the file exists on disk.
    """
    gs = _get_game(ctx)
    return await _logged(
        ctx,
        "load_game_save",
        {"save_name": save_name},
        lambda: gs.load_game_save(save_name),
    )


# ---------------------------------------------------------------------------
# Game Lifecycle (kill / launch / load from menu)
# ---------------------------------------------------------------------------
# These tools do NOT require a FireTuner connection — they manage the game
# process itself. Hardcoded to Civ 6 only (no arbitrary system commands).


@mcp.tool(annotations={"destructiveHint": True})
async def kill_game(ctx: Context) -> str:
    """Kill the Civ 6 game process and wait for Steam to deregister.

    Only kills Civ 6 processes. Waits ~10 seconds for Steam to deregister
    so the game can be relaunched cleanly.
    """
    blocked = _forbidden_in_handoff(ctx, "kill_game")
    if blocked:
        return blocked
    return await game_launcher.kill_game()


@mcp.tool(annotations={"destructiveHint": True})
async def launch_game(ctx: Context) -> str:
    """Launch Civ 6 via Steam.

    Starts the game and waits for the process to appear (~15-30 seconds).
    The game will be at the main menu after launch — use load_save or
    restart_and_load to load a specific save.

    NOTE: FireTuner connection is NOT available at the main menu.
    Only in-game MCP tools work after a save is loaded.
    """
    blocked = _forbidden_in_handoff(ctx, "launch_game")
    if blocked:
        return blocked
    return await game_launcher.launch_game()


@mcp.tool(annotations={"destructiveHint": True})
async def load_save_from_menu(ctx: Context, save_name: str | None = None) -> str:
    """Navigate the main menu to load a save via OCR-guided clicking.

    Args:
        save_name: Autosave name (e.g. "AutoSave_0221"). If not provided,
                   loads the most recent autosave.

    Requires the game to be running and at the main menu. Uses macOS Vision
    OCR to find and click menu elements. Takes 30-90 seconds.

    After loading, wait ~10 seconds then call get_game_overview to verify.

    Requires pyobjc: uv pip install 'civ6-mcp[launcher]'
    """
    blocked = _forbidden_in_handoff(ctx, "load_save_from_menu")
    if blocked:
        return blocked
    return await game_launcher.load_save_from_menu(save_name)


@mcp.tool(annotations={"destructiveHint": True})
async def restart_and_load(ctx: Context, save_name: str | None = None) -> str:
    """Full game recovery: kill, relaunch, and load a save.

    Args:
        save_name: Autosave name (e.g. "AutoSave_0221"). If not provided,
                   loads the most recent autosave.

    This is the recommended tool for recovering from game hangs (e.g. AI turn
    processing stuck in infinite loop). Takes 60-120 seconds total:
    1. Kills the game process
    2. Waits for Steam to deregister (~10s)
    3. Relaunches via Steam (~15-30s for process start + main menu)
    4. Navigates menus via OCR to load the save (~30-60s)

    After completion, wait ~10 seconds then call get_game_overview to verify.
    """
    blocked = _forbidden_in_handoff(ctx, "restart_and_load")
    if blocked:
        return blocked
    gs = _get_game(ctx)
    identity_before = gs._game_identity

    result = await game_launcher.restart_and_load(save_name)

    # Reconnect and verify correct game loaded
    conn = gs.conn
    for attempt in range(30):
        try:
            await conn.reconnect()
            if conn.gamecore_index is not None:
                break
        except ConnectionError:
            pass
        await asyncio.sleep(1)

    if conn.gamecore_index is not None and identity_before is not None:
        try:
            actual = await gs.get_game_identity()
            if actual != identity_before:
                log.warning(
                    "restart_and_load: wrong game loaded "
                    "(expected %s, got %s) — retrying",
                    identity_before,
                    actual,
                )
                result2 = await game_launcher.restart_and_load(save_name)
                for attempt in range(30):
                    try:
                        await conn.reconnect()
                        if conn.gamecore_index is not None:
                            break
                    except ConnectionError:
                        pass
                    await asyncio.sleep(1)
                try:
                    actual2 = await gs.get_game_identity()
                    if actual2 != identity_before:
                        return (
                            f"{result2} | WARNING: Wrong game loaded "
                            f"(expected {identity_before[0]}, "
                            f"got {actual2[0]}). Manual recovery needed."
                        )
                except Exception:
                    pass
                return f"{result2} | Reloaded after wrong-game detection."
        except Exception:
            log.debug("Post-load identity check failed", exc_info=True)

    return result


async def _narrate(
    query_fn: Callable[[], Awaitable[Any]], narrate_fn: Callable[..., str]
) -> str:
    """Helper: call a query function then narrate the result."""
    data = await query_fn()
    return narrate_fn(data)


# Computed once, after every @mcp.tool has been registered above.
_WRITE_TOOLS: frozenset[str] = _write_tool_names()

# Tools that only make sense when several agents share one game.
_HANDOFF_TOOLS = (
    "get_seats",
    "claim_seat",
    "release_seat",
    "get_turn_status",
    "wait_for_turn",
    "reinstall_handoff",
)


def main():
    """Entry point for the MCP server."""
    import signal

    logging.basicConfig(level=logging.INFO)

    # Remap SIGTERM → SIGINT so asyncio's existing SIGINT handler triggers a
    # graceful shutdown (cancels all tasks → lifespan finally block runs →
    # conn.disconnect() closes the FireTuner TCP connection cleanly).
    # Without this, SIGTERM kills the process immediately, leaving the game
    # with an abrupt TCP RST which can cause it to crash.
    # SIGTERM is not available on Windows, so skip the remap there.
    if hasattr(signal, "SIGTERM"):
        signal.signal(
            signal.SIGTERM, lambda sig, frame: os.kill(os.getpid(), signal.SIGINT)
        )

    # run_lua executes arbitrary Lua in the game, which bypasses every rule
    # the other tools enforce (it can grant resources, read any player's
    # state, load saves and forge the human's UI events). It is therefore off
    # unless the operator opts in; CIV_MCP_DISABLE_LUA still wins if set.
    if os.environ.get("CIV_MCP_ENABLE_LUA") and not os.environ.get(
        "CIV_MCP_DISABLE_LUA"
    ):
        log.warning(
            "run_lua is ENABLED (CIV_MCP_ENABLE_LUA): connected agents can "
            "run arbitrary Lua in the game. Use for development only."
        )
    else:
        mcp._tool_manager.remove_tool("run_lua")
        log.info("run_lua tool is disabled (set CIV_MCP_ENABLE_LUA=1 to enable)")

    if PROFILE_ENABLED:
        _install_tool_profiler()

    if not HANDOFF_CONFIG.enabled:
        for name in _HANDOFF_TOOLS:
            mcp._tool_manager.remove_tool(name)

    # stdio serves exactly one client. A human-vs-agent game needs several
    # agents on one connection to the game, so that setup runs over HTTP:
    # the FireTuner protocol broadcasts print() output to every connected
    # client, so two server processes would each parse the other's replies.
    transport = os.environ.get("CIV_MCP_TRANSPORT", "").strip() or (
        "streamable-http" if HANDOFF_CONFIG.enabled else "stdio"
    )
    if transport != "stdio":
        mcp.settings.host = os.environ.get("CIV_MCP_HTTP_HOST", "127.0.0.1")
        mcp.settings.port = int(os.environ.get("CIV_MCP_HTTP_PORT", "8765"))
        log.info(
            "Serving MCP over %s at http://%s:%d/mcp",
            transport,
            mcp.settings.host,
            mcp.settings.port,
        )

    mcp.run(transport=transport)

async def _mailbox_propose_trade(
    app, seat, target: int, params: dict
) -> str:
    """Build a PendingProposal from flat params and file it in the mailbox."""
    mailbox = app.mailbox
    if mailbox is None:
        return "Error: deal mailbox not available"

    agent_pid = seat.player_id
    offer_items, request_items = _parse_trade_params(params)

    proposer_items = [
        SerializedDealItem(
            item_type=it["type"],
            from_player_id=agent_pid,
            amount=it.get("amount", 0),
            duration=it.get("duration", 0),
            value_type=it.get("value_type", -1),
            subtype=it.get("subtype", -1),
            name=it.get("name", ""),
            alliance_type=it.get("alliance_type", ""),
        )
        for it in offer_items
    ]
    target_items = [
        SerializedDealItem(
            item_type=it["type"],
            from_player_id=target,
            amount=it.get("amount", 0),
            duration=it.get("duration", 0),
            value_type=it.get("value_type", -1),
            subtype=it.get("subtype", -1),
            name=it.get("name", ""),
            alliance_type=it.get("alliance_type", ""),
        )
        for it in request_items
    ]

    proposal = PendingProposal(
        from_player=agent_pid,
        to_player=target,
        items_from_proposer=proposer_items,
        items_from_target=target_items,
        proposed_by="agent",
    )
    proposal_id = mailbox.propose(proposal)
    return (
        f"Trade proposed to P{target} — awaiting response. "
        f"Proposal: {proposal_id}"
    )


async def _mailbox_propose_diplo(
    app, seat, target: int, action_name: str
) -> str:
    """File a response-able diplo action to a managed civ or the human in the
    diplo mailbox.

    The action is NOT sent to the engine here.  Opening a session would let the
    target's built-in AI auto-respond: during this turn only the proposer is
    human-type, so every other player (managed, human, or not) is AI to the
    engine and answers a freshly-opened session within seconds.

    Managed-agent target: the agent records accept/reject on its own turn;
    an accepted proposal is executed right then, target-local
    (``_execute_diplo_agreement`` — the accepting agent is the local player
    at that moment), and the outcome is reported in the accepting agent's
    tool output.  The session is opened from the proposer, so the action's
    direction (delegation/embassy belong to the proposer) is correct.

    Human target: the human is notified at their next slot start; the
    notification click opens a primed synthetic session (recipe steps 1–6)
    whose native dialogue the human answers — a POSITIVE answer applies the
    effect in-engine immediately and the proposer's drain only reports it
    (status ``executed``).
    """
    diplo_mb = app.diplo_mailbox
    if diplo_mb is None:
        return "Error: diplo mailbox not available"
    agent_pid = seat.player_id
    proposal = PendingDiploProposal(
        from_player=agent_pid,
        to_player=target,
        action_name=action_name,
        proposed_by="agent",
    )
    proposal_id = diplo_mb.propose(proposal)
    return (
        f"{action_name} proposed to P{target} — awaiting response. "
        f"Proposal: {proposal_id}"
    )


async def _drain_diplo_proposals(
    diplo_mb: DiploMailbox, proposer_pid: int
) -> list[str]:
    """Report diplo proposals the proposer filed that have been answered.

    Execution happens at accept time on the *target's* turn
    (``_execute_diplo_agreement`` — the old proposer-side execution via
    ``send_diplomatic_action`` silently failed and is gone), so this drain is
    report-only: ``executed`` → the effect registered (recipe verification
    flip, or the human's own click on the native leader screen);
    ``rejected`` → declined; a lingering ``accepted`` means the accept-time
    execution failed or the server restarted mid-accept — reported as
    incomplete, never retried.  Returns one message line per drained
    proposal.
    """
    lines: list[str] = []
    for proposal in diplo_mb.get_drainable_by(proposer_pid):
        if proposal.status == "executed":
            lines.append(
                f"Your {proposal.action_name} to P{proposal.to_player} "
                "took effect."
            )
        elif proposal.status == "accepted":
            lines.append(
                f"Your {proposal.action_name} to P{proposal.to_player} was "
                "accepted but did not complete (execution failed or was "
                "interrupted) — it will not be retried."
            )
        else:  # rejected
            lines.append(
                f"P{proposal.to_player} rejected your "
                f"{proposal.action_name} proposal."
            )
        diplo_mb.remove(proposal.proposal_id)
    return lines


def _parse_trade_params(params: dict) -> tuple[list[dict], list[dict]]:
    """Parse flat trade params into (offer_items, request_items) lists."""
    offer_items: list[dict] = []
    request_items: list[dict] = []

    offer_gold = params.get("offer_gold", 0)
    offer_gpt = params.get("offer_gold_per_turn", 0)
    offer_res = params.get("offer_resources", "")
    offer_favor = params.get("offer_favor", 0)
    offer_ob = params.get("offer_open_borders", False)
    offer_peace = params.get("offer_peace", False)
    offer_alliance = params.get("offer_alliance", "")
    req_gold = params.get("request_gold", 0)
    req_gpt = params.get("request_gold_per_turn", 0)
    req_res = params.get("request_resources", "")
    req_favor = params.get("request_favor", 0)
    req_ob = params.get("request_open_borders", False)
    joint_war = params.get("joint_war_target", 0)

    if offer_gold > 0:
        offer_items.append({"type": "GOLD", "amount": offer_gold, "duration": 0})
    if offer_gpt > 0:
        offer_items.append(
            {"type": "GOLD", "amount": offer_gpt, "duration": MULTI_TURN_DEAL_DURATION}
        )
    if isinstance(offer_res, str):
        for res in offer_res.split(","):
            res = res.strip()
            if res:
                offer_items.append(
                    {
                        "type": "RESOURCE",
                        "name": res,
                        "amount": 1,
                        "duration": MULTI_TURN_DEAL_DURATION,
                    }
                )
    if offer_favor > 0:
        offer_items.append({"type": "FAVOR", "amount": offer_favor})
    if offer_ob:
        offer_items.append({"type": "AGREEMENT", "subtype": "OPEN_BORDERS"})
    if offer_peace:
        offer_items.append({"type": "AGREEMENT", "subtype": "MAKE_PEACE"})
        request_items.append({"type": "AGREEMENT", "subtype": "MAKE_PEACE"})
    if offer_alliance:
        offer_items.append(
            {"type": "AGREEMENT", "subtype": "ALLIANCE", "alliance_type": offer_alliance.upper()}
        )
        request_items.append(
            {"type": "AGREEMENT", "subtype": "ALLIANCE", "alliance_type": offer_alliance.upper()}
        )
    if req_gold > 0:
        request_items.append({"type": "GOLD", "amount": req_gold, "duration": 0})
    if req_gpt > 0:
        request_items.append(
            {"type": "GOLD", "amount": req_gpt, "duration": MULTI_TURN_DEAL_DURATION}
        )
    if isinstance(req_res, str):
        for res in req_res.split(","):
            res = res.strip()
            if res:
                request_items.append(
                    {
                        "type": "RESOURCE",
                        "name": res,
                        "amount": 1,
                        "duration": MULTI_TURN_DEAL_DURATION,
                    }
                )
    if req_favor > 0:
        request_items.append({"type": "FAVOR", "amount": req_favor})
    if req_ob:
        request_items.append({"type": "AGREEMENT", "subtype": "OPEN_BORDERS"})
    if joint_war > 0:
        # ValueType on a JOINT_WAR agreement item is the TARGET player ID
        # (native UI: OnSelectAgreementOption does SetValueType(target) —
        # DiplomacyDealView.lua ~1414). No duration here: like every
        # agreement, the Lua item builders read it from the engine
        # (mcpAgreementDuration). Both sides commit to the war, so the item is
        # added on each side with the same target.  Key MUST be "value_type" —
        # that is what the mailbox filing and both Lua item builders read.
        offer_items.append(
            {
                "type": "AGREEMENT",
                "subtype": "JOINT_WAR",
                "value_type": joint_war,
            }
        )
        request_items.append(
            {
                "type": "AGREEMENT",
                "subtype": "JOINT_WAR",
                "value_type": joint_war,
            }
        )

    return offer_items, request_items


async def _check_open_borders_civics(
    gs: GameState, proposer_pid: int, target_pid: int, params: dict
) -> str | None:
    """Guard: parties granting Open Borders must have the Early Empire civic.

    Open Borders is unlocked by the Early Empire civic, and the party
    *granting* it is the one that must have it: ``offer_open_borders`` → the
    proposer grants; ``request_open_borders`` → the target grants.  Returns an
    error message for the first violating party, or *None* when the deal is
    allowed (or contains no Open Borders items).
    """
    offer_ob = bool(params.get("offer_open_borders", False))
    request_ob = bool(params.get("request_open_borders", False))
    if not offer_ob and not request_ob:
        return None

    # HasCivic is GameCore-safe, so execute_read suffices. One round-trip
    # checks both parties; output: EE|<proposer_pid>=0|<target_pid>=1
    lua = (
        'local ee = GameInfo.Civics["CIVIC_EARLY_EMPIRE"] '
        "local eeIdx = ee and ee.Index or -1 "
        "local function hasEE(pid) "
        '  if pid < 0 or not Players[pid] or not Players[pid]:IsAlive() then return false end '
        "  if eeIdx < 0 then return false end "
        "  local ok, res = pcall(function() return Players[pid]:GetCulture():HasCivic(eeIdx) end) "
        "  return ok and res == true "
        "end "
        f'print("EE|{proposer_pid}=" .. (hasEE({proposer_pid}) and "1" or "0") '
        f'  .. "|{target_pid}=" .. (hasEE({target_pid}) and "1" or "0")) '
        'print("---END---")'
    )
    try:
        lines = await gs.conn.execute_read(lua)
    except Exception as e:
        return f"Open Borders civic check failed: {e}"

    proposer_has: bool | None = None
    target_has: bool | None = None
    for line in lines:
        if line.startswith("EE|"):
            for field in line[3:].split("|"):
                if "=" in field:
                    pid_s, val = field.split("=", 1)
                    try:
                        pid = int(pid_s)
                    except ValueError:
                        continue
                    has = val == "1"
                    if pid == proposer_pid:
                        proposer_has = has
                    elif pid == target_pid:
                        target_has = has
            break

    if proposer_has is None or target_has is None:
        return (
            "Open Borders requires the Early Empire civic, but the civic "
            "status check returned no result."
        )
    if offer_ob and not proposer_has:
        return (
            "Open Borders requires the Early Empire civic, which you "
            f"(P{proposer_pid}) do not have."
        )
    if request_ob and not target_has:
        return (
            "Open Borders requires the Early Empire civic, which "
            f"P{target_pid} does not have."
        )
    return None


async def _check_diplo_action_validity(
    gs: GameState, other_player_id: int, action_name: str
) -> tuple[bool, str]:
    """Run ``IsDiplomaticActionValid`` for a response-able diplo action
    against the live game.

    Returns ``(True, "")`` if the action is valid, otherwise
    ``(False, "<reason>")`` — the ``ERR:INVALID|...`` string the Lua guard
    bailed with (or a connection error message).  Used to gate mailbox
    filing of agent→human proposals, so the human is never asked to answer
    a doomed proposal (already friends, delegation obsolete after
    Diplomatic Service, ...).
    """
    from civ_mcp.lua import diplomacy as diplo_lua

    lua = diplo_lua.build_check_diplo_action_validity(
        other_player_id, action_name
    )
    try:
        lines = await gs.conn.execute_write(lua, perspective=False)
    except Exception as e:
        return False, f"validity check failed: {e}"
    for line in lines:
        if line.startswith("OK|"):
            return True, ""
        if line.startswith("ERR:"):
            return False, line[4:]
    return False, "validity check returned no result"


async def _check_proposal_eligibility(
    gs: GameState, other_player_id: int, kind: str
) -> tuple[bool, str]:
    """Run the peace/alliance eligibility guard against the live game.

    Returns ``(True, "")`` if the proposal is allowed, otherwise
    ``(False, "<reason>")`` where ``<reason>`` is the ``ERR:REASON|...``
    string the Lua guard bailed with (or a connection error message).
    """
    from civ_mcp.lua import diplomacy as diplo_lua

    lua = diplo_lua.build_check_proposal_eligibility(other_player_id, kind)
    try:
        lines = await gs.conn.execute_write(lua, perspective=False)
    except Exception as e:
        return False, f"eligibility check failed: {e}"
    for line in lines:
        if line.startswith("OK|"):
            return True, ""
        if line.startswith("ERR:"):
            # Strip the leading "ERR:" for a cleaner message.
            return False, line[4:]
    return False, "eligibility check returned no result"


async def _execute_mailbox_deal(
    gs: GameState, mailbox: DealMailbox, proposal: PendingProposal, accepter_pid: int
) -> str:
    """Execute a mailbox proposal via the forced-deal primitive."""
    # Determine who the accepter is relative to the proposal.
    # If the accepter is the original proposer's target, the deal is
    # accepted as-is.  If the accepter is the proposer themselves...
    # that shouldn't happen (they can't accept their own proposal).
    from civ_mcp.lua import diplomacy as diplo_lua

    lua = handoff.build_execute_deal_lua(proposal, accepter_pid)
    # Take the proposal before the first await: an accept that arrives while
    # this one is executing must not run the deal a second time.
    if mailbox.begin_execution(proposal.proposal_id) is None:
        log.warning(
            "Proposal %s was accepted twice; the second accept was ignored",
            proposal.proposal_id,
        )
        return (
            f"Proposal {proposal.proposal_id} is no longer pending: it has "
            "already been answered or is being executed."
        )
    try:
        lines = await gs.conn.execute_write(lua, perspective=False)
        log_deal_duration_warnings(lines)
        result = next(
            (l for l in lines if l.startswith("DEAL_EXECUTED|")),
            "DEAL_EXECUTED|unknown",
        )
    except Exception as e:
        log.warning(
            "Execution of proposal %s failed; it stays pending",
            proposal.proposal_id,
            exc_info=True,
        )
        mailbox.abort_execution(proposal.proposal_id)
        return f"Deal execution failed: {e}"
    mailbox.accept(proposal.proposal_id)
    return (
        f"Deal accepted and executed: {result}\n"
        f"Proposal {proposal.proposal_id} resolved."
    )

def _format_mailbox_item(item: SerializedDealItem, indent: str = "  ") -> str:
    """One-line summary of a mailbox deal item."""
    t = item.item_type.upper()
    if t == "GOLD":
        if item.duration > 0:
            return f"{indent}- {item.amount} Gold per turn ({item.duration} turns)\n"
        return f"{indent}- {item.amount} Gold\n"
    elif t == "RESOURCE":
        # Label (shim-resolved name) for human-constructed items; name for
        # agent-constructed ones; raw index as last resort.
        base = item.label or item.name or f"Resource (id={item.value_type})"
        return f"{indent}- {base} x{item.amount}\n"
    elif t == "FAVOR":
        return f"{indent}- {item.amount} Diplomatic Favor\n"
    elif t == "AGREEMENT":
        # Label carries the resolved agreement kind + value payload (e.g.
        # "Peace Treaty", "Joint War vs Rome (30 turns)") from the deal shim.
        if item.label:
            return f"{indent}- {item.label}\n"
        return f"{indent}- Agreement (sub={item.subtype})\n"
    elif t == "CITY":
        return f"{indent}- City (id={item.value_type})\n"
    else:
        return f"{indent}- {t} (amount={item.amount})\n"
