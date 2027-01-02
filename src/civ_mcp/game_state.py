"""High-level game state API with server-side narration.

Wraps GameConnection + lua into typed async methods that return
both structured data and human-readable narrated text. Has ZERO MCP
dependency — enabling multi-agent architectures where specialist servers
import the same GameState class but expose different tool subsets.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Unpack

from civ_mcp import deals, diary, diplo_session, game_store, handoff
from civ_mcp import lua as lq
from civ_mcp.command_runner import run_command
from civ_mcp.commands import command
from civ_mcp.connection import GameConnection
from civ_mcp.deal_mailbox import PendingProposal
from civ_mcp.deals import TradeTerms
from civ_mcp.diplo_mailbox import PendingDiploProposal
from civ_mcp.lua._helpers import FreeText
from civ_mcp.lua.game_key import (
    build_civ_name_query,
    build_game_key_query,
    new_game_id,
    parse_civ_name,
    parse_game_key,
)
from civ_mcp.lua.diplomacy import RESPONSEABLE_DIPLO_ACTIONS
from civ_mcp.lua.leader_message import LEADER_ANIMATIONS
from civ_mcp.lua.civilopedia import (
    CIVILOPEDIA_STATE,
    build_civilopedia_page,
    build_civilopedia_search,
    format_civilopedia_lines,
)
from civ_mcp.lua.map_tacks import (
    build_map_tack_create,
    build_map_tack_remove,
    build_map_tack_set,
    build_map_tacks_query,
    normalize_tack_type,
)
from civ_mcp.message_mailbox import Message
from civ_mcp.narrate_unified import narrate_full_state
from civ_mcp.shared_state import SharedState

if TYPE_CHECKING:
    from civ_mcp.seats import Seat
    from civ_mcp.spatial import SpatialTracker

log = logging.getLogger(__name__)

# Placing a map tack takes separate round-trips (create, set type, read back)
# with a pause between them; see GameState.place_map_tack.
_MAP_TACK_SETTLE_SECONDS = 0.5
_MAP_TACK_SET_ATTEMPTS = 3
# What a yield can be set to in set_city_focus.
_FOCUS_STATES = ("focused", "normal", "ignored")
_ALLIANCE_TYPES = ("MILITARY", "RESEARCH", "CULTURAL", "ECONOMIC", "RELIGIOUS")


class GameState:
    """High-level async API for Civ 6 game state + actions, for one seat.

    The methods marked ``@command`` are what agents reach through
    execute_commands; see commands.py for what that means for their parameters.
    """

    def __init__(
        self, connection: GameConnection, player_id: int, shared: SharedState
    ):
        self.conn = connection
        self.player_id = player_id
        self.shared = shared
        self.spatial: SpatialTracker | None = None
        self._game_identity: tuple[str, int] | None = None  # (civ_type, seed)
        # The turn this seat's agent is playing or last played: set when
        # wait_for_turn hands it a turn and when it ends one. update_diary
        # files entries under it, so a diary written after end_turn (even
        # once the next turn has begun) belongs to the turn just played.
        self._agent_turn: int | None = None
        self._pending_end_turn: bool = False  # ACTION_ENDTURN already in flight
        self._pending_end_turn_from: int | None = (
            None  # turn number when ACTION_ENDTURN was sent
        )
        self._last_game_over: lq.GameOverStatus | None = (
            None  # captured by execute_end_turn for server.py
        )
        # Notes for the seat's next change report that only server code can
        # produce (World Congress votes cast for it), drained by the change
        # tracker on its next read (change_tracker.py).
        self._change_notes: list[str] = []
        # World Congress (see end_turn.py).  The turn at whose end a session
        # is due, set by end_turn on that turn and cleared once the outcome
        # has gone into a change report.
        self._congress_due_turn: int | None = None
        # Fallback bookkeeping for a session that opened for this agent seat:
        # the turn it happened on and how often it was submitted.
        self._wc_auto_turn: int | None = None
        self._wc_auto_submits: int = 0

    def reset_after_save_load(self) -> None:
        """Drop everything this object remembers about the game's past.

        Called when a save was loaded (see HandoffKeeper.add_reload_callback).
        The game may be at an earlier point now, so what was seen before may
        not have happened yet, and comparing against it reports things that
        are not true of the loaded game.

        Kept: the connection, the spatial tracker and the game identity, which
        a load of the same game does not change.
        """
        # The end-turn bookkeeping.
        self._pending_end_turn = False
        self._pending_end_turn_from = None
        self._last_game_over = None
        self._agent_turn = None
        # Notes from the abandoned game. (The world watch's baseline and the
        # seat's place in the feedback log live in the game and are gone with
        # the load.)
        self._change_notes = []
        # World Congress.
        self._congress_due_turn = None
        self._wc_auto_turn = None
        self._wc_auto_submits = 0

    async def get_game_identity(self) -> tuple[str, int]:
        """Return (civ_type_lower, random_seed) for the current game.

        Always queries the game so we detect new-game loads.  When the
        identity changes, all per-game cached state is reset.
        """
        code = (
            "local me = Game.GetLocalPlayer() "
            "local cfg = PlayerConfigurations[me] "
            'print("GAMESEED|" .. cfg:GetCivilizationTypeName() '
            '.. "|" .. tostring(GameConfiguration.GetValue("GAME_SYNC_RANDOM_SEED"))) '
            'print("---END---")'
        )
        lines = await self.conn.execute_write(code)
        for line in lines:
            if line.startswith("GAMESEED|"):
                parts = line.split("|")
                civ = parts[1].replace("CIVILIZATION_", "").lower()
                seed = int(parts[2])
                new_id = (civ, seed)
                if self._game_identity is not None and new_id != self._game_identity:
                    log.info("Game changed: %s → %s", self._game_identity, new_id)
                    self._agent_turn = None
                    self._last_game_over = None
                self._game_identity = new_id
                return self._game_identity
        return ("unknown", 0)

    async def get_store_location(self) -> tuple[Path, int]:
        """Return (game store file, current game turn).

        The file name is a game id stored in the game itself (see
        lua/game_key.lua). A game without one gets a new id here; it is
        written to disk with the game's next save.
        """
        lines = await self.conn.execute_read(build_game_key_query(new_game_id()))
        key = parse_game_key(lines)
        if key.created:
            log.info("Stored new game id %s in the game", key.game_id)
        return game_store.store_path(key.game_id), key.turn

    async def get_civ_name(self) -> str:
        """This seat's civ, as the key of its diary (e.g. ``maya``)."""
        return parse_civ_name(await self.conn.execute_read(build_civ_name_query()))

    # ------------------------------------------------------------------
    # Query methods
    # ------------------------------------------------------------------

    async def check_game_over(self) -> lq.GameOverStatus | None:
        """Check if the game has ended (victory/defeat screen showing).

        Tries InGame context first (full detection with UI checks).
        Falls back to GameCore context (read-only, survives defeat screen)
        when InGame fails — this catches victories that freeze the InGame UI.
        """
        try:
            lines = await self.conn.execute_write(lq.build_gameover_check())
            return lq.parse_gameover_response(lines)
        except Exception:
            # GameCore cannot tell the victory type, so say why it is missing
            log.warning(
                "Game-over check failed in InGame, trying GameCore", exc_info=True
            )
        # Fallback: GameCore-only check (survives defeat screen)
        try:
            lines = await self.conn.execute_read(lq.build_gameover_check_gamecore())
            return lq.parse_gameover_response(lines)
        except Exception:
            log.warning("Game-over check failed in GameCore too", exc_info=True)
            return None

    # ------------------------------------------------------------------
    # Commands. Most are one call to run_command: the Lua checks and sends the
    # order and words the result (lua/command_start.lua). What an order
    # changed besides (revealed tiles, new units, rewards) is reported for the
    # whole batch by the change tracker (change_tracker.py).
    # ------------------------------------------------------------------

    @command
    async def move_unit(self, unit_id: int, target_x: int, target_y: int) -> str:
        return await run_command(
            self, lq.build_move_unit(unit_id, target_x, target_y)
        )

    @command
    async def attack_unit(self, unit_id: int, target_x: int, target_y: int) -> str:
        return await run_command(
            self, lq.build_attack_unit(unit_id, target_x, target_y)
        )

    @command
    async def city_attack(
        self,
        city_id: int,
        target_x: int,
        target_y: int,
        district_x: int | None = None,
        district_y: int | None = None,
    ) -> str:
        """Fire the ranged strike of a city center, or of the city's
        encampment on (district_x, district_y)."""
        if (district_x is None) != (district_y is None):
            return (
                "Error: BAD_PARAMS|Give both district_x and district_y (the"
                " firing district's tile), or neither to fire from the city"
                " center."
            )
        return await run_command(
            self,
            lq.build_city_attack(city_id, target_x, target_y, district_x, district_y),
        )

    @command
    async def resolve_city_capture(self, action: str) -> str:
        return await self._resolve_city_capture(action)

    async def _resolve_city_capture(self, action: str, lock_held: bool = False) -> str:
        """``lock_held``: see run_command. Not a parameter of the command, as
        agents can set those."""
        return await run_command(
            self, lq.build_resolve_city_capture(action), lock_held=lock_held
        )

    @command
    async def found_city(self, unit_id: int) -> str:
        result = await run_command(self, lq.build_found_city(unit_id))
        founded = re.fullmatch(r"FOUNDED\|.*\|city_id:(\d+)", result)
        if founded:
            result += await self._describe_new_city(int(founded.group(1)))
        elif result.startswith(("Error: CANNOT_FOUND|", "Error: FOUND_FAILED|")):
            result += "\n\n Use map tacks to check settle candidates."
        return result

    async def _describe_new_city(self, city_id: int) -> str:
        """Text to append to found_city's result: the new city with the same
        detail as the Cities section of the full game state, plus its
        distance to our other cities.
        """
        try:
            lines = await self.conn.execute_write(
                lq.build_cities_query(only_city_ids=[city_id])
            )
        except Exception:
            log.warning("Found city: new city details query failed", exc_info=True)
            return "\nNew city: details could not be read"
        body = lq.cities_text(lines).strip("\n")
        if not body:
            log.warning("Found city: no details returned for city %s", city_id)
            return "\nNew city: details could not be read"
        return "\nNew city:\n" + body

    @command
    async def unit_action(
        self,
        unit_id: int,
        unit_action: str,
        target_x: int | None = None,
        target_y: int | None = None,
        target_unit_id: int | None = None,
        improvement: str | None = None,
        promotion_type: str | None = None,
        wmd_type: str | None = None,
    ) -> str:
        """Generic unit action executor (InGame context).

        Executes any UnitCommand/UnitOperation by DB action id — the same ids
        shown in the unit's ``unit_action`` list in get_full_game_state — via
        the game UI's own generic path. See :func:`build_unit_action` for the
        per-action params and the deny-list of dedicated commands.
        """
        return await run_command(
            self,
            lq.build_unit_action(
                unit_id,
                unit_action.upper(),
                target_x=target_x,
                target_y=target_y,
                target_unit_id=target_unit_id,
                improvement=improvement,
                promotion_type=promotion_type,
                wmd_type=wmd_type,
            ),
        )

    @command(sync_after=True)
    async def skip_unit(self, unit_id: int) -> str:
        # A direct change in GameCore, not an order, so it does not go through
        # run_command: the native Skip Turn order would leave the unit its
        # movement.
        lines = await self.conn.execute_read(lq.build_skip_unit(unit_id))
        return _action_result(lines)

    @command
    async def skip_remaining_units(self) -> str:
        return await run_command(self, lq.build_skip_remaining_units())

    @command
    async def set_city_production(
        self,
        city_id: int,
        item_type: str,
        item_name: str,
        target_x: int | None = None,
        target_y: int | None = None,
    ) -> str:
        return await run_command(
            self,
            lq.build_produce_item(city_id, item_type, item_name, target_x, target_y),
        )

    @command
    async def purchase_item(
        self,
        city_id: int,
        item_type: str,
        item_name: str,
        yield_type: str = "YIELD_GOLD",
    ) -> str:
        return await run_command(
            self, lq.build_purchase_item(city_id, item_type, item_name, yield_type)
        )

    @command
    async def set_research(self, tech_name: str) -> str:
        return await run_command(self, lq.build_set_research(tech_name))

    @command
    async def set_civic(self, civic_name: str) -> str:
        return await run_command(self, lq.build_set_civic(civic_name))

    # ------------------------------------------------------------------
    # Diplomacy methods
    # ------------------------------------------------------------------

    async def get_diplomacy_sessions(self) -> list[lq.DiplomacySession]:
        """Scan for engine diplomacy sessions targeting the local player.

        Internal helper (not agent-reachable): AI-initiated sessions toward
        a managed agent are auto-resolved by end_turn — see
        ``end_turn._auto_clear_diplomacy``.  The agent has no interactive
        path for them by design.
        """
        lua = lq.build_diplomacy_session_query()
        lines = await self.conn.execute_write(lua)
        return lq.parse_diplomacy_sessions(lines)

    async def get_pending_deals(self) -> list[lq.PendingDeal]:
        """Scan for incoming trade-deal offers targeting the local player.

        Internal helper (not agent-reachable): AI-initiated deals toward a
        managed agent are auto-declined by end_turn — see
        ``end_turn._auto_clear_diplomacy``.
        """
        lua = lq.build_pending_deals_query()
        lines = await self.conn.execute_write(lua)
        return lq.parse_pending_deals_response(lines)

    # During an agent's turn every other player is an AI to the engine, the
    # managed ones too, and the built-in AI answers a proposal at once. So
    # what a managed civ has to answer goes to a mailbox (shared_state.py).

    def _is_managed(self, player_id: int) -> bool:
        """Whether an agent or the human plays this civ."""
        return player_id in self.shared.config.managed_ids

    @command(sync_after=True)
    async def send_diplomatic_action(self, other_player_id: int, action: str) -> str:
        """Propose friendship, a delegation or an embassy, denounce, or declare
        war."""
        action = action.upper()
        if action == "OPEN_BORDERS":
            # A diplomacy session for it hangs the AI turn; it is a deal.
            return await self.propose_trade(
                other_player_id, offer_open_borders=True, request_open_borders=True
            )
        if action in RESPONSEABLE_DIPLO_ACTIONS and self._is_managed(other_player_id):
            return await self._file_diplo_proposal(other_player_id, action)

        # City-states take no diplomacy session: the game sends them a plain
        # player operation, and only a surprise war exists for them.
        kind, detail = await self._player_kind(other_player_id)
        if kind == "CITY_STATE":
            if action != "DECLARE_SURPRISE_WAR":
                return (
                    f"Error: NOT_FOR_CITY_STATES|{action} cannot be used on a "
                    f"city-state ({detail}). Toward a city-state you can use "
                    "send_diplomatic_action with DECLARE_SURPRISE_WAR, "
                    "propose_peace, send_envoy and levy_military."
                )
            return await run_command(
                self, lq.build_city_state_op(other_player_id, "WAR")
            )
        if kind != "MAJOR":
            return f"Error: INVALID_TARGET|{detail}"

        lua = lq.build_send_diplo_action(other_player_id, action)
        result = _action_result(await self.conn.execute_write(lua))
        if action in RESPONSEABLE_DIPLO_ACTIONS:
            return await diplo_session.await_ai_answer(
                self.conn, other_player_id, action, result
            )
        if not result.startswith("Error"):
            if action.startswith("DECLARE_") and action.endswith("_WAR"):
                await diplo_session.end_war_declaration(
                    self.conn, self.player_id, other_player_id
                )
            else:
                await diplo_session.close_leader_screen(self.conn)
        return result

    async def _file_diplo_proposal(self, other_player_id: int, action: str) -> str:
        """Propose friendship, a delegation or an embassy to a managed civ.

        Nothing is sent to the engine here. An agent answers on its own turn
        (:meth:`respond_to_diplo_action`), the human through a notification
        and the native leader screen (the handlers in server.py).
        """
        if other_player_id == self.shared.config.human_id:
            # So that the human is never asked to answer a proposal that cannot
            # work. For an agent the same check runs when it accepts.
            refusal = await diplo_session.action_refusal(
                self.conn, self.player_id, other_player_id, action
            )
            if refusal:
                return f"Error: {action} to P{other_player_id} is not valid: {refusal}"
        proposal_id = self.shared.diplo.propose(
            PendingDiploProposal(
                from_player=self.player_id,
                to_player=other_player_id,
                action_name=action,
                proposed_by="agent",
            )
        )
        return (
            f"{action} proposed to P{other_player_id} — awaiting response. "
            f"Proposal: {proposal_id}"
        )

    @command(sync_after=True)
    async def respond_to_diplo_action(
        self, other_player_id: int, accept: bool, proposal_id: str | int | None = None
    ) -> str:
        """Answer a proposal in the diplomacy mailbox. Accepting executes it
        right here: this seat is the target and on its turn, the only moment
        the engine takes the target's response."""
        mailbox = self.shared.diplo
        proposal, error = _pick_proposal(
            mailbox.get_pending_for(self.player_id),
            other_player_id,
            proposal_id,
            kind="diplomacy",
            section="DIPLOMACY MAILBOX",
            describe=lambda p: p.action_name,
        )
        if proposal is None:
            return error
        if not accept:
            mailbox.reject(proposal.proposal_id)
            return f"Rejected P{other_player_id}'s {proposal.action_name} proposal."
        mailbox.accept(proposal.proposal_id)
        ok, message = await diplo_session.execute_agreement(
            self.conn, proposal.from_player, self.player_id, proposal.action_name
        )
        label = diplo_session.ACTION_LABELS.get(
            proposal.action_name, proposal.action_name
        )
        if ok:
            mailbox.mark_executed(proposal.proposal_id)
            return f"Accepted P{other_player_id}'s {label} proposal — took effect ({message})."
        # Not tried again: the proposer simply never hears "took effect".
        mailbox.remove(proposal.proposal_id)
        return (
            f"Error: accepted P{other_player_id}'s {label} proposal but it did not "
            f"take effect: {message}. The proposal was dropped."
        )

    @command
    async def send_message(
        self, other_player_id: int, text: FreeText, animation: str = ""
    ) -> str:
        """Send a chat message to another player.

        It is filed in the message mailbox, where an agent reads it in its next
        game state. For the human it is also shown in the game's chat panel,
        and ``animation`` is how our leader acts on the leader screen. Nobody
        reads what is sent to a built-in AI civ.
        """
        if other_player_id < 0 or not text:
            return "Error: other_player_id and a non-empty text are required"
        if animation and animation not in LEADER_ANIMATIONS:
            return (
                "Error: animation must be one of "
                + ", ".join(LEADER_ANIMATIONS)
                + " (or left out)"
            )
        try:
            turn = await current_turn(self.conn)
        except Exception:
            log.warning("send_message: could not read the game turn", exc_info=True)
            return "Error: could not read the game to file the message. Try again."

        mailbox = self.shared.messages
        to_human = other_player_id == self.shared.config.human_id
        mailbox.post(
            Message(
                from_player=self.player_id,
                to_player=other_player_id,
                text=text.raw(),
                turn=turn,
                direction="out",
                # A message to the human also gets a notification and the
                # leader screen (_chat_notify_loop and
                # _handle_chat_notification_click in server.py).
                notified=not to_human,
                presented=not to_human,
                animation=animation,
            )
        )
        preview = repr(text.raw()[:60])
        if to_human:
            try:
                await self.conn.execute_in_named_state(
                    handoff.CHAT_SHIM_STATE,
                    handoff.build_send_chat_message_lua(
                        self.player_id, other_player_id, text
                    ),
                )
            except Exception:
                log.warning("Chat message push to human failed", exc_info=True)
                return f"Posted to mailbox but UI push failed: {preview}"
            # Record last sender so the human's reply routes back to this agent.
            mailbox.set_last_inbound_sender(other_player_id, self.player_id)
            return f"Message sent to human P{other_player_id}: {preview}"
        if self._is_managed(other_player_id):
            return f"Message sent to P{other_player_id} (managed): {preview}"
        return (
            f"Message logged to P{other_player_id} (unmanaged AI — no agent reads "
            f"it): {preview}"
        )

    # ------------------------------------------------------------------
    # Deals (see deals.py)
    # ------------------------------------------------------------------

    async def respond_to_deal(self, other_player_id: int, accept: bool) -> str:
        """Answer a deal a built-in AI proposed. Not a command: end_turn
        declines them (``_auto_clear_diplomacy``)."""
        lua = lq.build_respond_to_deal(other_player_id, accept)
        lines = await self.conn.execute_write(lua)
        return _action_result(lines)

    @command(sync_after=True)
    async def respond_to_trade(
        self, other_player_id: int, accept: bool, proposal_id: str | int | None = None
    ) -> str:
        """Answer a proposal in the deal mailbox. Accepting executes the deal."""
        mailbox = self.shared.deals
        proposal, error = _pick_proposal(
            mailbox.get_pending_for(self.player_id),
            other_player_id,
            proposal_id,
            kind="trade",
            section="DEAL MAILBOX",
            describe=deals.deal_summary,
        )
        if proposal is None:
            return error
        if accept:
            return await deals.execute_mailbox_deal(
                self.conn, mailbox, proposal, self.player_id
            )
        mailbox.reject(proposal.proposal_id)
        return f"Deal from P{other_player_id} rejected."

    @command(sync_after=True)
    async def propose_trade(
        self, other_player_id: int, **terms: Unpack[TradeTerms]
    ) -> str:
        return await self._deal(
            other_player_id, terms, lq.TRADE_COMMAND, lq.build_propose_trade
        )

    async def _deal(
        self,
        other_player_id: int,
        terms: TradeTerms,
        deal_command: lq.DealCommand,
        build_lua: Callable[[int, list[dict], list[dict]], str],
        agreement: dict | None = None,
    ) -> str:
        """Propose a deal to a major civ: to a managed one through the
        mailbox, to a built-in AI civ with ``build_lua``, which takes the
        player, our items and theirs.

        ``agreement`` is the item for peace or an alliance, which both sides
        give. ``build_lua`` adds it by itself, with the checks for it.
        """
        try:
            offer, request = await deals.resolve_terms(
                self.conn, self.player_id, other_player_id, terms
            )
            if self._is_managed(other_player_id):
                if agreement is not None:
                    await deals.check_eligibility(
                        self.conn, other_player_id, agreement["subtype"]
                    )
                    offer, request = [*offer, agreement], [*request, agreement]
                return deals.file_proposal(
                    self.shared.deals, self.player_id, other_player_id, offer, request
                )
        except deals.TermsError as e:
            return f"Error: {e}"
        result = await self._propose_deal(
            build_lua(other_player_id, offer, request), other_player_id, deal_command
        )
        if not result.startswith("Error"):
            await diplo_session.close_leader_screen(self.conn)
        return result

    # ------------------------------------------------------------------
    # City-state operations. City-states take plain player operations, not
    # diplomacy sessions (see lua/city_state_op.lua).
    # ------------------------------------------------------------------

    async def _player_kind(self, player_id: int) -> tuple[str, str]:
        """Classify a player: ``("MAJOR", "")``, ``("CITY_STATE", name)`` or
        ``("OTHER", reason)`` (unknown, unmet, ourselves, free cities,
        barbarians)."""
        lines = await self.conn.execute_write(lq.build_player_kind_query(player_id))
        for line in lines:
            if line.startswith("KIND|"):
                parts = line.split("|", 2)
                return parts[1], parts[2] if len(parts) > 2 else ""
        log.warning("player kind query returned no KIND line: %r", lines)
        return "OTHER", f"could not classify player {player_id}"

    @command
    async def levy_military(self, city_state_player_id: int) -> str:
        """Levy a city-state's military: pay gold to control its military
        units for a number of turns. Only its suzerain can."""
        kind, detail = await self._player_kind(city_state_player_id)
        if kind != "CITY_STATE":
            why = detail or "it is a major civilization"
            return f"Error: NOT_A_CITY_STATE|Player {city_state_player_id}: {why}"
        return await run_command(
            self, lq.build_city_state_op(city_state_player_id, "LEVY")
        )

    @command(sync_after=True)
    async def propose_peace(
        self, other_player_id: int, **terms: Unpack[TradeTerms]
    ) -> str:
        kind, detail = await self._player_kind(other_player_id)
        if kind == "CITY_STATE":
            if terms:
                return (
                    "Error: NO_TRADE_ITEMS|Peace with a city-state takes no "
                    "trade items."
                )
            return await run_command(
                self, lq.build_city_state_op(other_player_id, "PEACE")
            )
        if kind != "MAJOR":
            return f"Error: INVALID_TARGET|{detail}"
        result = await self._deal(
            other_player_id,
            terms,
            lq.PEACE_COMMAND,
            lq.build_propose_peace,
            {"type": "AGREEMENT", "subtype": "MAKE_PEACE"},
        )
        if result.startswith("ACCEPTED|"):
            # War state updates on a later frame: check with a second round trip.
            verify_lines = await self.conn.execute_write(
                lq.build_check_war_state(other_player_id)
            )
            if not any("AT_PEACE" in line for line in verify_lines):
                log.warning(
                    "Peace with P%d accepted but still at war: %s",
                    other_player_id,
                    verify_lines,
                )
                result += "\nThe game does not show peace yet (still at war)."
        return result

    @command(sync_after=True)
    async def form_alliance(
        self, other_player_id: int, alliance_type: str, **terms: Unpack[TradeTerms]
    ) -> str:
        alliance = alliance_type.upper()
        if alliance not in _ALLIANCE_TYPES:
            return f"Error: alliance_type must be one of {', '.join(_ALLIANCE_TYPES)}"
        result = await self._deal(
            other_player_id,
            terms,
            lq.alliance_command(alliance),
            lambda target, offer, request: lq.build_form_alliance(
                target, alliance, offer, request
            ),
            {"type": "AGREEMENT", "subtype": "ALLIANCE", "alliance_type": alliance},
        )
        if result.startswith("ACCEPTED|"):
            # The alliance shows on a later frame: poll for it.
            for _ in range(self.DEAL_ANSWER_POLLS):
                await asyncio.sleep(self.DEAL_ANSWER_POLL_INTERVAL)
                check = await self.conn.execute_write(
                    lq.build_alliance_check(other_player_id)
                )
                formed = next(
                    (l for l in check if l.startswith("ALLIANCE_FORMED|")), None
                )
                if formed is not None:
                    result += f"\nAlliance formed: {formed.split('|', 1)[1]}."
                    break
            else:
                log.warning(
                    "Alliance with P%d accepted but not formed: %s",
                    other_player_id,
                    check,
                )
                result += f"\nThe alliance does not show as formed ({' '.join(check)})."
        return result

    # The AI's answer to a proposed deal arrives on a later frame: poll for
    # it this many times, this far apart, before giving up.
    DEAL_ANSWER_POLLS = 12
    DEAL_ANSWER_POLL_INTERVAL = 0.25

    async def _propose_deal(
        self,
        send_lua: str,
        other_player_id: int,
        command: lq.DealCommand,
    ) -> str:
        """Send a deal to an AI-answered player and act on its answer.

        ``send_lua`` is a ``_build_propose_deal`` script; ``command`` is the
        agent command it came from, for reporting a counter-offer. The answer comes
        with an event after that script returns, so the answer script is
        polled until it has one; the last poll closes the session whatever
        happened, so no session outlives the command.
        """
        lines = await self.conn.execute_write(send_lua)
        lq.log_deal_warnings(lines)
        if "DEAL_SENT" not in lines:
            return lq.format_deal_answer(lines, command)
        for attempt in range(self.DEAL_ANSWER_POLLS):
            await asyncio.sleep(self.DEAL_ANSWER_POLL_INTERVAL)
            final = attempt == self.DEAL_ANSWER_POLLS - 1
            lines = await self.conn.execute_write(
                lq.build_deal_answer_query(other_player_id, final)
            )
            if "DEAL_WAITING" not in lines:
                break
        for line in lines:
            if line.startswith("DEAL_TRACE|"):
                log.info("Deal statement from P%d: %s", other_player_id, line[11:])
        return lq.format_deal_answer(lines, command)

    # ------------------------------------------------------------------
    # Policy methods (InGame context)
    # ------------------------------------------------------------------

    @command
    async def set_policies(self, assignments: dict[int, str]) -> str:
        return await run_command(self, lq.build_set_policies(assignments))

    # ------------------------------------------------------------------
    # Governor methods (InGame context)
    # ------------------------------------------------------------------

    async def get_governors(self, include_unappointed: bool = False) -> str:
        """Governor status as ready-to-show text (rendered by governors.lua)."""
        lua = lq.build_governors_query(include_unappointed)
        lines = await self.conn.execute_write(lua)
        return "\n".join(lines)

    @command
    async def appoint_governor(self, governor_type: str) -> str:
        return await run_command(self, lq.build_appoint_governor(governor_type))

    @command
    async def assign_governor(
        self,
        governor_type: str,
        city_id: int | None = None,
        city_state_player_id: int | None = None,
        other_player_id: int | None = None,
    ) -> str:
        """Assign a governor to one of our cities (``city_id``), to a
        city-state or to another major civ's capital. Exactly one target."""
        targets = [
            (kind, target_id)
            for kind, target_id in (
                ("OWN_CITY", city_id),
                ("CITY_STATE", city_state_player_id),
                ("MAJOR_CIV", other_player_id),
            )
            if target_id is not None
        ]
        if len(targets) != 1:
            return (
                "Error: BAD_TARGET|Give exactly one of city_id (your own city), "
                "city_state_player_id (a city-state) or other_player_id "
                "(another civilization's capital)."
            )
        return await run_command(
            self, lq.build_assign_governor(governor_type, *targets[0])
        )

    @command
    async def promote_governor(self, governor_type: str, promotion_type: str) -> str:
        return await run_command(
            self, lq.build_promote_governor(governor_type, promotion_type)
        )

    # ------------------------------------------------------------------
    # City-state / Envoy methods (InGame context)
    # ------------------------------------------------------------------

    @command
    async def send_envoy(self, city_state_player_id: int) -> str:
        return await run_command(self, lq.build_send_envoy(city_state_player_id))

    # ------------------------------------------------------------------
    # Pantheon methods (InGame context)
    # ------------------------------------------------------------------

    async def get_pantheon_status(self) -> lq.PantheonStatus:
        lua = lq.build_pantheon_status_query()
        lines = await self.conn.execute_write(lua)
        return lq.parse_pantheon_status_response(lines)

    @command
    async def choose_pantheon(self, belief_type: str) -> str:
        return await run_command(self, lq.build_choose_pantheon(belief_type))

    # ------------------------------------------------------------------
    # Religion founding methods (InGame context)
    # ------------------------------------------------------------------

    async def get_religion_founding_status(self) -> lq.ReligionFoundingStatus:
        lua = lq.build_religion_beliefs_query()
        lines = await self.conn.execute_write(lua)
        return lq.parse_religion_beliefs_response(lines)

    @command
    async def found_religion(
        self, religion_type: str, follower_belief: str, founder_belief: str
    ) -> str:
        return await run_command(
            self,
            lq.build_found_religion(religion_type, follower_belief, founder_belief),
        )

    # ------------------------------------------------------------------
    # Dedications / Commemorations
    # ------------------------------------------------------------------

    async def get_dedications(self) -> str:
        """Era age and dedications as ready-to-show text (rendered by dedications.lua)."""
        lines = await self.conn.execute_write(lq.build_dedications_query())
        return "\n".join(lines)

    # ------------------------------------------------------------------
    # Tile purchase methods (InGame context)
    # ------------------------------------------------------------------

    @command
    async def purchase_tile(self, city_id: int, x: int, y: int) -> str:
        return await run_command(self, lq.build_purchase_tile(city_id, x, y))

    # ------------------------------------------------------------------
    # Civilopedia (CivilopediaScreen Lua state; see lua/civilopedia.py)
    # ------------------------------------------------------------------

    async def civilopedia_search(self, query: str = "", section: str = "") -> str:
        """Pages matching ``query``, a section's pages, or the sections."""
        lines = await self.conn.execute_in_named_state(
            CIVILOPEDIA_STATE, build_civilopedia_search(query, section)
        )
        return format_civilopedia_lines(lines)

    async def civilopedia_page(self, page_id: str, section: str = "") -> str:
        """One Civilopedia page as text."""
        lines = await self.conn.execute_in_named_state(
            CIVILOPEDIA_STATE, build_civilopedia_page(page_id, section)
        )
        return format_civilopedia_lines(lines)

    # ------------------------------------------------------------------
    # Map tacks (InGame context; needs the Detailed Map Tacks mod)
    # ------------------------------------------------------------------

    async def _run_map_tack_step(self, lua: str) -> tuple[bool, str]:
        """Run one map tack script; return (ok, payload or error message).

        The scripts print one ``OK:...`` or ``ERR:CODE|message`` line and
        possibly ``WARN:`` lines, which are logged.
        """
        lines = await self.conn.execute_write(lua)
        for line in lines:
            if line.startswith("WARN:"):
                log.warning("map tack script: %s", line)
        for line in lines:
            if line.startswith("OK:"):
                return True, line[3:]
            if line.startswith("ERR:"):
                code, _, message = line[4:].partition("|")
                return False, message or code
        log.warning("map tack script gave no status line: %r", lines)
        return False, "the game returned no result"

    async def _get_map_tacks(self, focus: tuple[int, int] | None = None) -> list[str]:
        """The seat's own map tacks as text lines (see lua/map_tacks.py)."""
        lines = await self.conn.execute_write(build_map_tacks_query(focus))
        for line in lines:
            if line.startswith("WARN:"):
                log.warning("map tacks query: %s", line)
        return lines

    # No sync after these two: map tacks are player configuration, and both
    # read back what they did.

    @command
    async def place_map_tack(self, x: int, y: int, tack_type: str) -> str:
        kind = normalize_tack_type(tack_type)
        ok, info = await self._run_map_tack_step(build_map_tack_create(x, y, kind))
        if not ok:
            return f"Error: {info}"

        # The pin is created in one round-trip and typed in a later one: the
        # game reverts whatever is changed on a pin in the script that
        # created it (see map_tack_create.lua). The same revert can still be
        # in flight when the type is set, so the result is read back in a
        # third round-trip and the type is set again if it did not stick.
        wanted = f"  ({x},{y}) {kind} "
        report: list[str] = []
        for attempt in range(_MAP_TACK_SET_ATTEMPTS):
            await asyncio.sleep(_MAP_TACK_SETTLE_SECONDS)
            ok, info = await self._run_map_tack_step(build_map_tack_set(x, y, kind))
            if not ok:
                return f"Error: {info}"
            await asyncio.sleep(_MAP_TACK_SETTLE_SECONDS)
            report = await self._get_map_tacks(focus=(x, y))
            placed = [line for line in report if line.startswith(wanted)]
            if placed:
                if "plain marker" in placed[0]:
                    # The pin has its type but the mod stored no result.
                    ok, info = await self._run_map_tack_step(
                        build_map_tack_remove(x, y)
                    )
                    if not ok:
                        log.warning("could not remove uncalculated tack: %s", info)
                    return (
                        "Error: the Detailed Map Tacks mod did not calculate "
                        "the tack, so it was removed again. The mod (Steam "
                        "workshop id 2428969051) must be enabled in this game."
                    )
                return (
                    f"Placed {kind} tack at ({x},{y}). Tacks on and next to "
                    "that tile:\n" + "\n".join(report)
                )
            log.warning(
                "map tack at (%d,%d) did not keep type %s (attempt %d): %r",
                x, y, kind, attempt + 1, report,
            )
        return (
            f"Error: the tack at ({x},{y}) did not keep its type after "
            f"{_MAP_TACK_SET_ATTEMPTS} attempts. Current tacks there:\n"
            + "\n".join(report)
        )

    @command
    async def remove_map_tack(self, x: int, y: int) -> str:
        ok, info = await self._run_map_tack_step(build_map_tack_remove(x, y))
        if not ok:
            return f"Error: {info}"
        _, _, kind = info.partition("|")
        await asyncio.sleep(_MAP_TACK_SETTLE_SECONDS)
        report = await self._get_map_tacks(focus=(x, y))
        gone = not any(line.startswith(f"  ({x},{y}) ") for line in report)
        if not gone:
            log.warning("map tack at (%d,%d) still listed after removal: %r", x, y, report)
            return (
                f"Error: the tack at ({x},{y}) is still there after the "
                "removal:\n" + "\n".join(report)
            )
        result = f"Removed {kind} tack at ({x},{y})."
        neighbours = [line for line in report if line.startswith("  (")]
        if neighbours:
            result += " Tacks next to that tile:\n" + "\n".join(neighbours)
        return result

    # ------------------------------------------------------------------
    # Government change (InGame context)
    # ------------------------------------------------------------------

    @command
    async def change_government(self, government_type: str) -> str:
        result = await run_command(self, lq.build_change_government(government_type))
        if not result.startswith("GOVERNMENT_CHANGED|"):
            return result
        # Report the new slot layout so the agent can build the complete
        # set_policies assignment without re-fetching the full game state.
        report = await self.conn.execute_write(lq.build_policies_query(slots_only=True))
        return result + "\n" + "\n".join(report)

    # ------------------------------------------------------------------
    # Great People (InGame context)
    # ------------------------------------------------------------------

    @command
    async def recruit_great_person(self, individual_id: int) -> str:
        return await run_command(self, lq.build_recruit_great_person(individual_id))

    @command
    async def patronize_great_person(
        self, individual_id: int, yield_type: str = "YIELD_GOLD"
    ) -> str:
        return await run_command(
            self, lq.build_patronize_great_person(individual_id, yield_type)
        )

    @command
    async def reject_great_person(self, individual_id: int) -> str:
        return await run_command(self, lq.build_reject_great_person(individual_id))

    # ------------------------------------------------------------------
    # Great works (InGame context)
    # ------------------------------------------------------------------

    @command
    async def move_great_work(
        self, great_work_id: int, city_id: int, building_type: str, slot: int
    ) -> str:
        """Move a great work to a slot of one of our buildings, swapping it
        with the work that is there."""
        return await run_command(
            self,
            lq.build_move_great_work(great_work_id, city_id, building_type, slot),
        )

    @command
    async def choose_artifact(self, civ_player_id: int) -> str:
        """Choose whose artifact a finished dig uncovers."""
        return await run_command(self, lq.build_choose_artifact(civ_player_id))

    # ------------------------------------------------------------------
    # Trade route methods (InGame context)
    # ------------------------------------------------------------------

    async def get_trade_destinations(
        self, unit_id: int
    ) -> list[lq.TradeDestination]:
        lua = lq.build_trade_destinations_query(unit_id)
        lines = await self.conn.execute_write(lua)
        return lq.parse_trade_destinations_response(lines)

    @command
    async def make_trade_route(
        self, unit_id: int, target_x: int, target_y: int
    ) -> str:
        return await run_command(
            self, lq.build_make_trade_route(unit_id, target_x, target_y)
        )

    # ------------------------------------------------------------------
    # Great Person activation (InGame context)
    # ------------------------------------------------------------------

    # activate_great_person folded into unit_action (UNITCOMMAND_
    # ACTIVATE_GREAT_PERSON); Great Prophets found religions via
    # found_religion, which now triggers the prophet operation itself.

    # ------------------------------------------------------------------
    # World Congress (InGame context)
    # ------------------------------------------------------------------

    async def get_world_congress(self) -> lq.WorldCongressStatus:
        lua = lq.build_world_congress_query()
        lines = await self.conn.execute_write(lua)
        return lq.parse_world_congress_response(lines)

    async def _vote_world_congress(
        self, resolution_hash: int, option: int, target_index: int, num_votes: int
    ) -> str:
        """Cast this seat's votes on one resolution of the open session.

        Internal, and not a command: agents do not vote (see the World
        Congress notes in end_turn.py).  end_turn() uses it for the default
        votes when a session opens for an agent seat all the same.  A second
        vote on a resolution replaces the first but is charged again, so it
        must be called once per resolution.
        """
        lua = lq.build_congress_vote(resolution_hash, option, target_index, num_votes)
        lines = await self.conn.execute_write(lua)
        voted = next((l for l in lines if l.startswith("OK:VOTED|")), None)
        if voted is None:
            return _action_result(lines)
        parts = voted.split("|")
        name, label, target, votes, cost = (parts[1:6] + [""] * 5)[:5]
        result = f"Cast {votes} vote(s) on {name}: option {label}"
        if target:
            result += f", target {target}"
        return result + f" ({cost} favor)."

    async def _submit_congress(self) -> str:
        """Submit the session's votes. Internal: end_turn() calls it."""
        lua = lq.build_congress_submit()
        lines = await self.conn.execute_write(lua)
        return _action_result(lines)

    # ------------------------------------------------------------------
    # City yield focus (InGame context)
    # ------------------------------------------------------------------

    @command
    async def set_city_focus(self, city_id: int, yields: dict[str, str]) -> str:
        """Set the city's whole yield focus, yield to focused/normal/ignored.

        A yield that is not listed becomes normal. The result has the city's
        yields before and after, its growth and the tiles it works now.
        """
        states: dict[str, str] = {}
        for name, state in yields.items():
            yield_type = f"YIELD_{name.upper().removeprefix('YIELD_')}"
            if yield_type in states:
                return f"Error: DUPLICATE_YIELD|{yield_type} is listed twice"
            if state.lower() not in _FOCUS_STATES:
                return (
                    f"Error: INVALID_STATE|{name}: {state!r}, expected one of "
                    + ", ".join(_FOCUS_STATES)
                )
            # Normal yields are sent as well, so that a misspelled one is refused.
            states[yield_type] = state.lower()
        return await run_command(self, lq.build_city_focus(city_id, states))

    # ------------------------------------------------------------------
    # Turn management
    # ------------------------------------------------------------------

    async def end_turn(self, seat: Seat, force: bool = False) -> str:
        """End the seat's turn.

        End-of-turn is detected by the seat handing off the local-player slot
        rather than by the game turn incrementing (which only happens once the
        whole round completes).

        ``force`` ends the turn despite unresolved end-turn blockers; without
        it they are returned to the caller and the turn is not ended.
        """
        from civ_mcp.end_turn import execute_end_turn

        # Hold the end-turn lock for the whole advancement so background
        # services (PopupWatcher) skip their scheduled dismisses instead of
        # interleaving InGame queries with turn processing.
        async with self.conn.end_turn_lock:
            return await execute_end_turn(self, seat, force)

    async def dismiss_popup(self) -> str:
        """Dismiss any blocking popup or UI overlay."""
        from civ_mcp.game_lifecycle import dismiss_popup

        return await dismiss_popup(self.conn)

    async def execute_lua(self, code: str, context: str = "gamecore") -> str:
        """Escape hatch: run arbitrary Lua code."""
        from civ_mcp.game_lifecycle import execute_lua

        return await execute_lua(self.conn, code, context)

    # ── Unified State Query ────────────────────────────────────────

    async def get_full_game_state(self) -> str:
        """Fetch all game state in a single Lua query.

        Returns a ``FullGameState`` dataclass with all read sections
        populated.  Use ``narrate_unified.narrate_full_state()`` to
        format for LLM consumption.
        """
        from civ_mcp.unified_state import fetch_full_state

        # The Game Overview leads the state, rendered directly by overview.lua
        lines: list[str] = await self.conn.execute_write(lq.build_overview_query())
        overview_text = "## Game Overview\n" + "\n".join(lines)

        # Then run section queries in the old format, that go through the parser/narrator roundabout
        state = await fetch_full_state(self.conn)

        # Foreign units in view, rendered directly by foreign_units.lua
        foreign_lines: list[str] = await self.conn.execute_write(
            lq.build_foreign_units_query()
        )
        for line in foreign_lines:
            if line.startswith("WARN:"):
                log.warning("foreign units query: %s", line)
        text = (
            overview_text
            + "\n"
            + narrate_full_state(state, foreign_units="\n".join(foreign_lines))
        )

        # Then run queries in the new format that output the correct format directly
        # Append the governors query output. Governors not yet appointed are
        # left out here: they are served by the get_available_governors tool.
        text = text + "\n\n## Governors\n" + await self.get_governors()

        # Append the government/policies query output
        lines: list[str] = await self.conn.execute_write(lq.build_policies_query())
        text = text + "\n\n## Policies\n" + "\n".join(lines)

        # Append the Great People timeline, rendered by great_people.lua
        lines = await self.conn.execute_write(lq.build_great_people_query())
        text = text + "\n\n## Great People\n" + lq.great_people_text(lines)

        # Append the great work slots, rendered by great_works.lua
        lines = await self.conn.execute_write(lq.build_great_works_query())
        text = text + "\n\n## Great Works\n" + lq.great_works_text(lines)

        # Append the victory progress, rendered by victory_progress.lua
        lines = await self.conn.execute_write(lq.build_victory_progress_query())
        text = text + "\n\n## Victory Progress\n" + lq.victory_progress_text(lines)

        # Append the diplomacy query output. Managed ids are baked into the
        # Lua as a lookup table: managed civs are effectively "us", so their
        # relationship state, modifiers and agendas are hidden.
        lines: list[str] = await self.conn.execute_write(
            lq.build_diplomacy_overview_query(self.shared.config.managed_ids)
        )
        text = text + "\n\n## Known Civilizations\n" + "\n".join(lines)

        # Append the previous turn's gossip, rendered by gossip.lua
        lines = await self.conn.execute_write(lq.build_gossip_query())
        text = (
            text
            + "\n\n## Gossip\nWhat you heard about other civilizations from the previous turn. "
            "Gossip about the current turn is only available next turn.\n"
            + lq.gossip_text(lines)
        )

        # Append the tech/civics query output
        lines: list[str] = await self.conn.execute_write(
            lq.build_tech_civics_query(locked_only=False)
        )
        text = text + "\n\n## Research & Civics\n" + "\n".join(lines)

        # Append the disasters in progress, rendered by disasters.lua
        lines = await self.conn.execute_write(lq.build_disasters_query())
        text = text + "\n\n## Active Disasters\n" + lq.disasters_text(lines)

        # Append the map query output
        lines: list[str] = lq.drop_tile_trace_lines(
            await self.conn.execute_write(lq.build_map_query())
        )
        text = text + """

## Map
Each row represents one tile with a number of possible fields:
  (coords): terrain [resource] (improvement) (road or railroad) [district or wonder] yields (owner) [fog] [VSL] [loyalty] [mv] [units], neighbours: DIR X,Y edge-modifiers, ...
"mv" is the movement cost for a unit to enter the tile, only marked when greater than 1.
The map consists of hexagonal tiles so each tile has six neighbours.
Neighbour edge modifiers are "RC" for river crossing (costing +2 movement points unless there is a road or railroad), and "cliffs" for impassable cliffs.
Note that moving into or out of a city center counts as moving on a road or bridge, and allows passing adjacent cliffs when embarking or disembarking.
If the tile is a valid settle location it is marked [VSL].
A [VSL] tile with [loyalty:-N] has the settler lens's loyalty warning: nearby cities would apply -N loyalty per turn to a city founded there, before a governor, garrison or other bonuses of the new city. A [VSL] tile without it has no such warning.

"""
        text = text + "\n".join(lines)

        # Append the seat's own map tacks (district planning markers)
        lines = await self._get_map_tacks()
        text = text + """

## Map Tacks
Your planning markers, placed with place_map_tack and removed with remove_map_tack.
Each shows the adjacency bonus the Detailed Map Tacks mod calculates for it, counting your other tacks.
"placement OK" is the mod's estimate; only set_city_production confirms a tile is valid for a city.

"""
        text = text + "\n".join(lines)

        # Append the cities query output
        lines: list[str] = await self.conn.execute_write(lq.build_cities_query())
        text = text + "\n\n## Cities\n" + lq.cities_text(lines)

        # Append the diary as of this game turn: entries from later turns
        # (left over from before an earlier save was loaded) are not shown.
        try:
            path, game_turn = await self.get_store_location()
            civ = await self.get_civ_name()
            plans = diary.plans_for_turn(
                game_store.load_store(path), civ, game_turn
            )
            ntp = plans.get("next_turn_plan", "").strip()
            ltp = plans.get("long_term_plans", "").strip()
            notes = plans.get("notes", "").strip()
            if ltp or ntp or notes:
                text += "\n\n## DIARY"
                if ltp:
                    text += f"\nLong-term Plans:\n{ltp}"
                else:
                    text += "\nLong-term Plans: (none)"
                if ntp:
                    text += f"\n\nPlan for This Turn (from last turn):\n{ntp}"
                else:
                    text += "\n\nPlan for This Turn: (none)"
                if notes:
                    text += f"\n\nNotes (accumulated learnings):\n{notes}"
        except Exception:
            log.warning("Failed to append diary to full game state", exc_info=True)

        return text


async def current_turn(conn: GameConnection) -> int:
    """The current game turn (one round-trip).

    Raises if the game cannot be read: a message filed under a made-up turn
    would be dropped or shown at the wrong time.
    """
    lines = await conn.execute_read(
        "print(tostring(Game.GetCurrentGameTurn())) print('---END---')",
        perspective=False,
    )
    for line in lines:
        try:
            return int(float(line))
        except ValueError:
            continue
    raise RuntimeError(f"current turn query: no turn in {lines!r}")


def _pick_proposal[P: (PendingProposal, PendingDiploProposal)](
    pending: list[P],
    from_player: int,
    proposal_id: str | int | None,
    *,
    kind: str,
    section: str,
    describe: Callable[[P], str],
) -> tuple[P | None, str]:
    """The proposal from *from_player* that an agent is answering, or None
    and the reason there is no single match.

    ``pending`` is what awaits the agent's answer in either mailbox. Without
    a ``proposal_id`` the player's only proposal is meant; with several, none
    is picked, because answering the wrong one cannot be undone.
    """
    candidates = [p for p in pending if p.from_player == from_player]
    if not candidates:
        return None, (
            f"Error: No pending {kind} proposal from P{from_player}. Pending "
            f"proposals are listed under {section} in get_full_game_state; "
            "one that was already answered cannot be answered again."
        )
    if proposal_id in (None, ""):
        if len(candidates) == 1:
            return candidates[0], ""
        problem = (
            f"P{from_player} has {len(candidates)} pending {kind} proposals, "
            "so proposal_id is required"
        )
    else:
        # An ID made only of digits may arrive as a JSON number.
        wanted = str(proposal_id)
        for p in candidates:
            if p.proposal_id == wanted:
                return p, ""
        problem = f"No pending {kind} proposal {wanted} from P{from_player}"
    log.warning("Proposal not answered: %s", problem)
    listing = "".join(
        f"\n  - proposal_id {p.proposal_id}: {describe(p)}" for p in candidates
    )
    return None, (
        f"Error: {problem}. Nothing was answered. Pending from "
        f"P{from_player}:{listing}"
    )


def _action_result(lines: list[str]) -> str:
    """Parse the OK:/ERR: prefixed reply of a script that is not a command of
    the command runner (diplomacy, deals, skip_unit, the World Congress).

    Scans all lines for the first OK:/ERR: prefix, since LuaEvent
    callbacks (e.g. ShowIngameUI → BulkHide debug prints) can inject
    spurious output before the actual result line.
    """
    if not lines:
        return "Action completed (no response)."
    for line in lines:
        if line.startswith("OK:"):
            return line[3:]
        if line.startswith("ERR:"):
            return f"Error: {line[4:]}"
    # No OK/ERR found — return all lines for debugging
    return "\n".join(lines)
