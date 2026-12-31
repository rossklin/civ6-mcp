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
import time

from typing import TYPE_CHECKING

from civ_mcp import lua as lq
from civ_mcp.connection import GameConnection
from pathlib import Path

from civ_mcp import diary, game_store
from civ_mcp.lua.game_key import (
    build_civ_name_query,
    build_game_key_query,
    new_game_id,
    parse_civ_name,
    parse_game_key,
)
from civ_mcp.lua.diplomacy import (
    RESPONSEABLE_DIPLO_ACTIONS,
    build_diplo_adoption_check,
    build_diplo_close_step,
    build_diplo_effect_check,
    parse_diplo_adoption,
)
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
from civ_mcp.narrate import narrate_settle_candidates
from civ_mcp.narrate_unified import narrate_full_state

if TYPE_CHECKING:
    from civ_mcp.seats import Seat
    from civ_mcp.spatial import SpatialTracker

log = logging.getLogger(__name__)

# Placing a map tack takes separate round-trips (create, set type, read back)
# with a pause between them; see GameState.place_map_tack.
# unit_action ids that make the engine move the unit by itself. Their result
# reports the new position, as move_unit does. Add an action here once it is
# verified live.
_UNIT_MOVING_ACTIONS = frozenset({"UNITOPERATION_AUTOMATE_EXPLORE"})
# GameState._await_unit_move: position reads, 0.25 s apart. A unit still on
# its start tile after _MOVE_START_POLLS reads is taken as not moving.
_MOVE_START_POLLS = 4
_MOVE_MAX_POLLS = 12

_MAP_TACK_SETTLE_SECONDS = 0.5
_MAP_TACK_SET_ATTEMPTS = 3
# Reading a city's yield focus back after set_city_focus requested it.
_FOCUS_READ_SECONDS = 0.25
_FOCUS_READ_ATTEMPTS = 8
# What a yield can be set to in set_city_focus.
_FOCUS_STATES = ("focused", "normal", "ignored")

# Response-able diplo actions toward built-in AIs: how Python waits for the
# engine's answer after the session opens (GameState._await_diplo_ai_answer).
# The AI's answer and the effect land on later frames — same-frame reads are
# stale — so the flow needs real round-trips and delays between them.
# Module-level so tests can zero them out, mirroring server.py's _DIPLO_*
# recipe timings.
_DIPLO_AI_ANSWER_POLL_INTERVAL = 0.4
_DIPLO_AI_ANSWER_TIMEOUT = 8.0
# Once the DiplomacyActionView adopts the session (statement delivered) the
# AI has answered; this window lets a possibly same-frame-stale effect read
# catch up before a missing validity flip is classified as a rejection.
_DIPLO_AI_REJECT_SETTLE = 1.5
_DIPLO_AI_TEARDOWN_SETTLE = 0.5

# attack_unit and city_attack: the GameCore reads around the order failed.
_COMBAT_STATE_UNREADABLE = (
    "Error: COMBAT_STATE_UNREADABLE|The HP of the units involved could not be"
    " read, so the result of the attack could not be checked. Nothing was"
    " ordered; try again."
)
_OUTCOME_UNREADABLE = (
    "the attack was ordered but its outcome could not be read. Check the unit"
    " and the target in the game state."
)

# Result-message nouns for the three response-able actions.
_DIPLO_ACTION_NOUNS: dict[str, str] = {
    "DECLARE_FRIENDSHIP": "friendship declaration",
    "DIPLOMATIC_DELEGATION": "delegation",
    "RESIDENT_EMBASSY": "embassy",
}


class GameState:
    """High-level async API for Civ 6 game state + actions."""

    def __init__(self, connection: GameConnection):
        self.conn = connection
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
        # The civs played through this server (agents and the human). Set by
        # whoever creates the seat; the diplomacy text hides the attitude of
        # these civs (see build_diplomacy_overview_query).
        self.managed_ids: tuple[int, ...] = ()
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
    # Action methods (run in InGame context for UnitManager access)
    # ------------------------------------------------------------------

    async def move_unit(self, unit_id: int, target_x: int, target_y: int) -> str:
        # What the move earned (tribal village rewards and the like) is
        # reported by the game feedback log (effect_feed.py); what it
        # revealed and any unit it gained by the batch-wide world watch
        # (world_watch.py).
        lua = lq.build_move_unit(unit_id, target_x, target_y)
        lines = await self.conn.execute_write(lua)
        result = _action_result(lines)
        # Post-move: read actual position from GameCore (move is async in InGame)
        if result.startswith(
            ("MOVING_TO", "CAPTURE_MOVE", "DISPLACE_MOVE", "SWAPPING")
        ):
            try:
                pos_lines = await self.conn.execute_read(
                    lq.build_unit_position_query(
                        unit_id,
                        move_target_x=target_x,
                        move_target_y=target_y,
                    )
                )
                for line in pos_lines:
                    if line.startswith("POS|") and "GONE" not in line:
                        parts = line.split("|")
                        now_x, now_y = int(parts[1]), int(parts[2])
                        result += f"|now_at:{now_x},{now_y}"
                        from_match = re.search(r"\|from:(\d+),(\d+)", result)
                        if from_match:
                            from_x = int(from_match.group(1))
                            from_y = int(from_match.group(2))
                            if now_x == from_x and now_y == from_y:
                                reason = lq.parse_blocked_diagnostic(pos_lines)
                                result += f"|BLOCKED ({reason})"
                            else:
                                dx = now_x - from_x
                                dy = (
                                    now_y - from_y
                                )  # positive dy = south (higher Y = south in Civ 6)
                                result += f"|(moved dx:{dx:+d} dy:{dy:+d})"
                                tgt_match = re.search(
                                    r"(?:MOVING_TO|CAPTURE_MOVE|DISPLACE_MOVE|SWAPPING)\|(\d+),(\d+)",
                                    result,
                                )
                                if tgt_match:
                                    tx, ty = (
                                        int(tgt_match.group(1)),
                                        int(tgt_match.group(2)),
                                    )
                                    if (now_x, now_y) != (tx, ty):
                                        result += f"|STOPPED_MID_PATH (moves exhausted)"
                        try:
                            moves_left = float(parts[3])
                            result += f"|moves_left:{moves_left:g}"
                        except (IndexError, ValueError):
                            log.warning(
                                "move_unit: no movement points in position reply %r",
                                line,
                            )
                        break
            except Exception:
                log.warning("Post-move position read failed", exc_info=True)
        return result

    async def _read_unit_position(
        self, unit_id: int, what: str
    ) -> tuple[int, int] | None:
        """A unit's position from GameCore; None if it is gone or unreadable."""
        try:
            lines = await self.conn.execute_read(lq.build_unit_position_query(unit_id))
        except Exception:
            log.warning("%s: position read failed", what, exc_info=True)
            return None
        for line in lines:
            if line.startswith("POS|"):
                parts = line.split("|")
                if len(parts) >= 3 and parts[1] != "GONE":
                    return int(parts[1]), int(parts[2])
                log.warning("%s: unit %s not found for position read", what, unit_id)
                return None
        log.warning("%s: no position in reply %r", what, lines)
        return None

    async def _await_unit_move(
        self, unit_id: int, from_xy: tuple[int, int] | None, what: str
    ) -> tuple[int, int] | None:
        """Where a unit is once a move the engine makes by itself has settled.

        An order such as auto-explore moves the unit over the next frames,
        possibly several tiles one after the other. The position is read
        every 0.25 s until two reads in a row agree. While it still equals
        *from_xy* the move may not have started, so that is only accepted
        after ``_MOVE_START_POLLS`` reads. Gives up after ``_MOVE_MAX_POLLS``
        reads and returns the last position (logged).
        """
        prev: tuple[int, int] | None = None
        for poll in range(1, _MOVE_MAX_POLLS + 1):
            await asyncio.sleep(0.25)
            now = await self._read_unit_position(unit_id, what)
            if now is None:
                return None
            if now == prev and (now != from_xy or poll >= _MOVE_START_POLLS):
                return now
            prev = now
        log.warning(
            "%s: unit %s still moving after %d polls", what, unit_id, _MOVE_MAX_POLLS
        )
        return prev

    async def _cancel_pending_attack(
        self, unit_id: int, target_x: int, target_y: int
    ) -> str | None:
        """Cancel an attack order that is still queued, and say why it was.

        For an attack that moves onto an adjacent tile and had no effect. The
        engine keeps the order queued when the unit has too few movement
        points to enter the tile, and would carry it out on a later turn.
        Returns the text for the agent, or None when nothing is queued (the
        cause is then something else) or the order could not be read
        (logged).
        """
        pending: lq.PendingAttack | None = None
        cancelled = False
        # The first round finds the order and requests the cancel, the next
        # ones verify that it is gone.
        for _ in range(4):
            try:
                now = lq.parse_pending_attack(
                    await self.conn.execute_write(
                        lq.build_pending_attack_cancel(unit_id, target_x, target_y)
                    )
                )
            except Exception:
                log.warning(
                    "attack_unit: pending order of unit %s could not be read",
                    unit_id, exc_info=True,
                )
                break
            if now is None:
                cancelled = True
                break
            pending = pending or now
            await asyncio.sleep(0.3)
        if pending is None:
            return None
        text = _format_pending_attack(pending, target_x, target_y)
        if cancelled:
            return text + (
                " The order was cancelled: attack again next turn, or choose"
                " another target."
            )
        log.warning(
            "attack_unit: queued order of unit %s to (%d,%d) not confirmed cancelled",
            unit_id, target_x, target_y,
        )
        return text + (
            " The order could not be confirmed as cancelled, so the unit may"
            " still carry it out on a later turn; cancel it with"
            " UNITCOMMAND_CANCEL if you do not want that."
        )

    async def _read_combat_state(
        self, unit_id: int | None, target_x: int, target_y: int, what: str
    ) -> lq.AttackOutcome | None:
        """The HP of an attacker and of what is on a tile, from GameCore.

        ``unit_id`` is None for a city or district strike. None when the read
        failed (logged).
        """
        try:
            return lq.parse_attack_outcome(
                await self.conn.execute_read(
                    lq.build_attack_outcome_query(unit_id, target_x, target_y)
                )
            )
        except Exception:
            log.warning("%s: combat state read failed", what, exc_info=True)
            return None

    async def _await_combat(
        self,
        before: lq.AttackOutcome,
        target_class: str,
        unit_id: int | None,
        target_x: int,
        target_y: int,
        what: str,
    ) -> tuple[lq.AttackOutcome | None, bool]:
        """Poll GameCore until an ordered attack has changed something.

        Returns the last state read (None when every read failed) and whether
        the attack landed: a combat changes the HP of the target or of the
        attacker, or removes one of them, compared to *before*.
        """
        after: lq.AttackOutcome | None = None
        for _ in range(4):
            await asyncio.sleep(0.4)
            state = await self._read_combat_state(unit_id, target_x, target_y, what)
            if state is None:
                continue
            after = state
            if (
                after.target(target_class) != before.target(target_class)
                or after.attacker_hp != before.attacker_hp
            ):
                return after, True
        return after, False

    async def attack_unit(self, unit_id: int, target_x: int, target_y: int) -> str:
        # The state before the attack comes from GameCore, like the state
        # after it. InGame shows a combat's result a moment late, so after
        # another attack in the same batch its HP would differ from GameCore
        # although this attack has done nothing.
        before = await self._read_combat_state(
            unit_id, target_x, target_y, "attack_unit"
        )
        if before is None:
            return _COMBAT_STATE_UNREADABLE
        lua = lq.build_attack_unit(
            unit_id, target_x, target_y, before.foreign_keys()
        )
        lines = await self.conn.execute_write(lua)
        for line in lines:
            if line.startswith("MCP_TRACE|"):
                # A lookup that failed in the attack rules (it says which)
                log.warning("attack_unit: %s", line[len("MCP_TRACE|") :])
        result = _action_result(lines)
        # Combat estimates now live in the game state (units section), not here.
        # The order resolves asynchronously, so GameCore is polled for the
        # actual outcome. Every attack kind has a GameCore-verifiable effect:
        # damage changes at least one combatant's HP, and a civilian capture
        # changes the civilian's ownership (OURS| lines) — no damage lands
        # for a capture. A civilian that retreats instead of being captured
        # (great people) changes nothing but the attacker's position: it
        # takes the tile.
        if result.startswith("DISPLACE"):
            displaced_type = _extract_captured_type(result)
            now: tuple[int, int] | None = None
            for _ in range(4):
                await asyncio.sleep(0.4)
                now = await self._read_unit_position(unit_id, "attack_unit displace")
                if now == (target_x, target_y):
                    return (
                        result
                        + f"\n  Post-combat: {displaced_type} was not captured — it"
                        " retreated to its owner's nearest city. Your unit now"
                        f" holds ({target_x},{target_y})."
                    )
            pending_text = await self._cancel_pending_attack(
                unit_id, target_x, target_y
            )
            if pending_text is not None:
                return result + "\n  Post-combat: " + pending_text
            where = f"is at ({now[0]},{now[1]})" if now else "could not be located"
            log.warning(
                "attack_unit: displace of %s at (%d,%d) not confirmed, unit %s %s",
                displaced_type, target_x, target_y, unit_id, where,
            )
            return result + (
                f"\n  Post-combat: the move did NOT complete — your unit {where},"
                f" not on ({target_x},{target_y}); the order may have been silently"
                " blocked (popup/diplomacy) or movement rules prevented entering"
                " the tile."
            )
        is_melee = result.startswith("MELEE_ATTACK")
        is_ranged = result.startswith("RANGE_ATTACK")
        is_air = result.startswith("AIR_ATTACK")
        is_theological = result.startswith("THEOLOGICAL_ATTACK")
        is_capture = result.startswith("CAPTURE")
        if not (
            is_melee or is_ranged or is_air or is_theological or is_capture
        ):
            return result
        if is_capture:
            # No damage lands — verify by ownership: the captured unit joins
            # the local player and appears in the OURS| lines at the tile.
            captured_type = _extract_captured_type(result)
            resolved = False
            for _ in range(4):
                await asyncio.sleep(0.4)
                try:
                    out_lines = await self.conn.execute_read(
                        lq.build_capture_outcome_query(target_x, target_y)
                    )
                except Exception as e:
                    log.debug("Capture outcome read failed: %s", e)
                    continue
                if captured_type in lq.parse_capture_outcome(out_lines):
                    resolved = True
                    break
            if resolved:
                return (
                    result
                    + "\n  Post-combat: captured — the unit is yours"
                )
            pending_text = await self._cancel_pending_attack(
                unit_id, target_x, target_y
            )
            if pending_text is not None:
                return result + "\n  Post-combat: " + pending_text
            return result + (
                f"\n  Post-combat: capture did NOT complete — {captured_type} shows no"
                f" ownership change at ({target_x},{target_y}); the order may have been"
                " silently blocked (popup/diplomacy) or movement rules prevented"
                " entering the tile."
            )
        # Which target on the tile the attack engaged; whatever else shares
        # the tile is not compared.
        class_match = re.search(r"\|target_class:([A-Z]+)", result)
        target_class = class_match.group(1) if class_match else ""
        if before.target(target_class) is None:
            # The attack rules and the GameCore query sort units by the same
            # occupancy classes, so this should not happen.
            log.warning(
                "attack_unit: no %r target at (%d,%d) in the state before the"
                " attack %r: %s",
                target_class, target_x, target_y, before, result,
            )
        outcome, resolved = await self._await_combat(
            before, target_class, unit_id, target_x, target_y, "attack_unit"
        )
        if outcome is None:
            return result + "\n  Post-combat: " + _OUTCOME_UNREADABLE
        pending_text = None
        if (
            not resolved
            and (is_melee or is_theological)
            and outcome.attacker_dist == 1
        ):
            # Next to the target and nothing happened: usually too few
            # movement points to enter the target's tile.
            pending_text = await self._cancel_pending_attack(
                unit_id, target_x, target_y
            )
        if resolved:
            outcome_str = _format_attack_outcome(before, outcome, target_class)
        elif pending_text is not None:
            outcome_str = pending_text
        elif (is_melee or is_theological) and outcome.attacker_dist > 1:
            # A charge that ran out of movement before reaching the target.
            # Reported from the GameCore position: the attack Lua cannot
            # tell, its own position read is stale right after the order.
            outcome_str = (
                f"attack did NOT land — your unit stopped at"
                f" ({outcome.attacker_x},{outcome.attacker_y}),"
                f" {outcome.attacker_dist} tiles from the target at"
                f" ({target_x},{target_y}), out of movement. The attack-move"
                " order stays queued and the unit will continue toward the"
                " target next turn; cancel it with UNITCOMMAND_CANCEL if you"
                " do not want that."
            )
        else:
            # The order was accepted and nothing changed. The cause is not
            # known here, so none is guessed (this used to say "probably
            # insufficient movement", also for a unit next to its target).
            where = ""
            if outcome.attacker_dist >= 0:
                where = (
                    f" Your unit is at ({outcome.attacker_x},{outcome.attacker_y}),"
                    f" {outcome.attacker_dist} tile(s) from the target."
                )
            log.warning(
                "attack_unit: order accepted but no combat seen, unit %s -> (%d,%d): %s",
                unit_id, target_x, target_y, result,
            )
            outcome_str = (
                "Combat could not resolve: the game accepted the order but no"
                " damage landed on either side." + where + " The game may have"
                " dropped the order (an attack it does not allow, or a popup),"
                " or the result was not readable yet. Check the unit and the"
                " target in the game state before attacking again."
            )
        return result + "\n  Post-combat: " + outcome_str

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
        # Before and after are both read from GameCore, as in attack_unit.
        # There is no attacking unit, and a strike takes no damage back, so
        # only the target is compared; it is always a military unit.
        before = await self._read_combat_state(None, target_x, target_y, "city_attack")
        if before is None:
            return _COMBAT_STATE_UNREADABLE
        lua = lq.build_city_attack(
            city_id, target_x, target_y, district_x, district_y, before.foreign_keys()
        )
        lines = await self.conn.execute_write(lua)
        for line in lines:
            if line.startswith("MCP_TRACE|"):
                # A lookup that failed in the attack rules (it says which)
                log.warning("city_attack: %s", line[len("MCP_TRACE|") :])
        result = _action_result(lines)
        if not result.startswith("CITY_RANGE_ATTACK"):
            return result
        outcome, resolved = await self._await_combat(
            before, "MILITARY", None, target_x, target_y, "city_attack"
        )
        if outcome is None:
            outcome_str = _OUTCOME_UNREADABLE
        elif resolved:
            outcome_str = _format_attack_outcome(before, outcome, "MILITARY")
        else:
            target = outcome.target("MILITARY")
            hp = f" ({target.hp}/{target.hp_max})" if target else ""
            log.warning("city_attack: order accepted but no damage seen: %s", result)
            outcome_str = (
                f"the target's HP has not changed{hp}, so the strike may not"
                " have landed."
            )
        return result + "\n  Post-combat: " + outcome_str

    async def resolve_city_capture(self, action: str) -> str:
        lua = lq.build_resolve_city_capture(action)
        lines = await self.conn.execute_write(lua)
        return _action_result(lines)

    async def found_city(self, unit_id: int) -> str:
        lua = lq.build_found_city(unit_id)
        # Founding can grant units (the Maya get a Builder in a city near
        # their capital); the batch-wide world watch reports them.
        lines = await self.conn.execute_write(lua)
        result = _action_result(lines)
        city_id: int | None = None

        if result.startswith("FOUNDED|"):
            # Extract coordinates from "FOUNDED|x,y"
            parts = result.split("|")[1].split(",")
            x, y = int(parts[0]), int(parts[1])
            # Verify city was actually created (RequestOperation is async)
            verify_lua = lq.build_verify_city_at(x, y)
            verify_lines = await self.conn.execute_read(verify_lua)
            # City IDs can be 0 (e.g. the capital), so check `is None`
            # rather than truthiness.
            city_id = lq.parse_verify_city_at(verify_lines)
            if city_id is None:
                # Retry once — popup may have blocked the async operation
                try:
                    await self.dismiss_popup()
                    lines = await self.conn.execute_write(lua)
                    retry_result = _action_result(lines)
                    if retry_result.startswith("FOUNDED|"):
                        verify_lines = await self.conn.execute_read(verify_lua)
                        city_id = lq.parse_verify_city_at(verify_lines)
                        if city_id is not None:
                            result = retry_result
                except Exception:
                    log.debug(
                        "found_city retry after popup dismiss failed", exc_info=True
                    )
                if city_id is None:
                    result = (
                        f"Error: FOUND_FAILED|Founding at {x},{y} was requested but "
                        "city did not appear despite popup dismissal."
                    )
            if city_id is not None:
                result += f"|city_id:{city_id}"
                result += await self._describe_new_city(city_id)

        # On settle failure, run the settle advisor to suggest alternatives
        if result.startswith("Error: CANNOT_FOUND") or result.startswith(
            "Error: FOUND_FAILED"
        ):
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
        lua = lq.build_unit_action(
            unit_id,
            unit_action,
            target_x=target_x,
            target_y=target_y,
            target_unit_id=target_unit_id,
            improvement=improvement,
            promotion_type=promotion_type,
            wmd_type=wmd_type,
        )
        # An order the engine carries out by moving the unit: report where
        # it went, as move_unit does. Waiting for the move also lets the
        # batch-wide world watch see what it revealed.
        may_move = unit_action.upper() in _UNIT_MOVING_ACTIONS
        from_xy = None
        if may_move:
            from_xy = await self._read_unit_position(unit_id, "Unit action")
        lines = await self.conn.execute_write(lua)
        result = _action_result(lines)
        ok = any(l.startswith("OK:") for l in lines)
        if may_move and ok:
            now_xy = await self._await_unit_move(unit_id, from_xy, "Unit action")
            if now_xy is None:
                result += "|position unknown (could not be read)"
            elif now_xy == from_xy:
                result += f"|at:{now_xy[0]},{now_xy[1]}|has not moved yet"
            else:
                if from_xy is not None:
                    result += f"|from:{from_xy[0]},{from_xy[1]}"
                result += f"|now_at:{now_xy[0]},{now_xy[1]}"
        return result

    async def skip_unit(self, unit_id: int) -> str:
        lua = lq.build_skip_unit(unit_id)
        lines = await self.conn.execute_read(lua)
        return _action_result(lines)

    async def skip_remaining_units(self) -> str:
        lines = await self.conn.execute_write(lq.build_skip_remaining_units())
        for line in lines:
            if line.startswith("WARN:"):
                log.warning("skip_remaining_units: %s", line[5:])
        return _action_result(lines)

    async def set_city_production(
        self,
        city_id: int,
        item_type: str,
        item_name: str,
        target_x: int | None = None,
        target_y: int | None = None,
    ) -> str:
        itype = item_type.upper()

        lua = lq.build_produce_item(city_id, item_type, item_name, target_x, target_y)
        lines = await self.conn.execute_write(lua)
        result = _action_result(lines)

        # An item the shared start check refuses comes back as
        # ERR:CANNOT_START with the game's reasons (see produce_item.lua)
        # and is returned as is. MAYBE: the start check passed but the BUILD
        # operation test failed; the request was sent, so verify via readback.
        if any("MAYBE:" in l for l in lines):
            # Fields of the MAYBE line; their texts contain no "|".
            op_reasons = ""
            placed_at = ""
            valid_tiles = ""
            for ml in lines:
                if "MAYBE:" not in ml:
                    continue
                for part in ml.split("|"):
                    if part.startswith("REASONS:"):
                        op_reasons = part[len("REASONS:") :]
                    elif part.startswith("PLACED:"):
                        placed_at = part[len("PLACED:") :]
                    elif part.startswith("TILES:"):
                        valid_tiles = part[len("TILES:") :]
                break
            tiles_hint = ""
            if placed_at:
                tiles_hint = f" It is already placed at {placed_at}."
            elif valid_tiles:
                tiles_hint = (
                    f" Tried ({target_x},{target_y}). Tiles it can go on:"
                    f" {valid_tiles}. Use place_map_tack to check another tile."
                )
            try:
                verify_lines = await self.conn.execute_read(
                    lq.build_verify_production(city_id, item_name)
                )
                if any("CONFIRMED" in l for l in verify_lines):
                    return (
                        f"PRODUCING|{item_name} (bypassed stale "
                        "CanStartOperation)"
                    )
                else:
                    hint = ""
                    if tiles_hint:
                        hint = tiles_hint
                    elif itype == "DISTRICT":
                        hint = f" Tried ({target_x},{target_y}). Use place_map_tack to check a tile."
                    elif itype == "BUILDING":
                        # Check if Lua reported pillaged districts
                        pillaged_dists = ""
                        for ml in lines:
                            if "PILLAGED:" in ml:
                                pillaged_dists = ml.split("PILLAGED:", 1)[1]
                                break
                        if pillaged_dists:
                            hint = (
                                f" Prerequisite district is pillaged:"
                                f" {pillaged_dists}. Repair it first via"
                                " set_city_production (item_type DISTRICT,"
                                " without target_x/target_y)."
                            )
                        else:
                            bld_info = item_name.replace("BUILDING_", "")
                            hint = (
                                f" Hint: {bld_info} may require a completed"
                                " district or prerequisite building."
                            )
                    if op_reasons:
                        return (
                            f"Error: CANNOT_START|{item_name} cannot start: "
                            f"{op_reasons}.{hint}"
                        )
                    return f"Error: CANNOT_START|{item_name} cannot start.{hint}"
            except Exception:
                log.warning("Production readback failed", exc_info=True)
                return f"Error: CANNOT_START|{item_name} (readback failed)"

        # OK-path verification. RequestOperation is fire-and-forget; even
        # when CanStartOperation returned true it can silently no-op if the
        # queue is in a degenerate state. Round-trip read to confirm.
        if result.startswith("PRODUCING|"):
            try:
                verify_lines = await self.conn.execute_read(
                    lq.build_verify_production(city_id, item_name)
                )
                if any("CONFIRMED" in vl for vl in verify_lines):
                    return result
                not_set = next(
                    (vl for vl in verify_lines if vl.startswith("NOT_SET|")),
                    "NOT_SET|unknown",
                )
                log.warning(
                    "set_city_production: the engine dropped %s in city %s (%s)",
                    item_name,
                    city_id,
                    not_set,
                )
                # The request uses the EXCLUSIVE insert mode, which clears
                # the queue even when the engine then drops the item.
                return (
                    f"Error: SILENT_FAILURE|{item_name} appeared to set but "
                    f"the game engine did not persist it ({not_set}). The "
                    f"request also clears the city's previous production, so "
                    f"if current is NONE the city now produces nothing: set "
                    f"another item."
                )
            except Exception:
                log.warning("OK-path production verify failed", exc_info=True)

        return result

    async def purchase_item(
        self,
        city_id: int,
        item_type: str,
        item_name: str,
        yield_type: str = "YIELD_GOLD",
    ) -> str:
        # A purchased unit is reported by the batch-wide world watch.
        lua = lq.build_purchase_item(city_id, item_type, item_name, yield_type)
        lines = await self.conn.execute_write(lua)
        return _action_result(lines)

    async def set_research(self, tech_name: str) -> str:
        lua = lq.build_set_research(tech_name)
        lines = await self.conn.execute_write(lua)
        result = _action_result(lines)
        if "RESEARCHING" in result:
            # Verify InGame actually accepted it by comparing tech INDEX.
            # RequestPlayerOperation is fire-and-forget — it can silently no-op
            # while GetResearchingTech() still returns the OLD tech's index (!= -1).
            verify = await self.conn.execute_read(
                f"local me = Game.GetLocalPlayer(); "
                f"local idx = nil; "
                f"for row in GameInfo.Technologies() do "
                f'if row.TechnologyType == "{tech_name}" then idx = row.Index; break end '
                f"end; "
                f"local cur = Players[me]:GetTechs():GetResearchingTech(); "
                f"print(cur == idx and 'MATCH' or 'MISMATCH:'..tostring(cur)..'~='..tostring(idx)); "
                f'print("{lq.SENTINEL}")'
            )
            matched = verify and verify[0] == "MATCH"
            if not matched:
                # InGame silently failed — fall back to GameCore
                gc_lua = lq.build_set_research_gamecore(tech_name)
                gc_lines = await self.conn.execute_read(gc_lua)
                return _action_result(gc_lines)
        return result

    async def set_civic(self, civic_name: str) -> str:
        lua = lq.build_set_civic(civic_name)
        lines = await self.conn.execute_write(lua)
        result = _action_result(lines)
        if "PROGRESSING" in result:
            # Verify InGame actually accepted it by comparing civic INDEX.
            verify = await self.conn.execute_read(
                f"local me = Game.GetLocalPlayer(); "
                f"local idx = nil; "
                f"for row in GameInfo.Civics() do "
                f'if row.CivicType == "{civic_name}" then idx = row.Index; break end '
                f"end; "
                f"local cur = Players[me]:GetCulture():GetProgressingCivic(); "
                f"print(cur == idx and 'MATCH' or 'MISMATCH:'..tostring(cur)..'~='..tostring(idx)); "
                f'print("{lq.SENTINEL}")'
            )
            matched = verify and verify[0] == "MATCH"
            if not matched:
                # InGame silently failed — fall back to GameCore
                lua_gc = lq.build_set_civic_gamecore(civic_name)
                gc_lines = await self.conn.execute_read(lua_gc)
                return _action_result(gc_lines)
        return result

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

    async def send_diplomatic_action(
        self, other_player_id: int, action: str = "", action_name: str = ""
    ) -> str:
        """Send a proactive diplomatic action.

        ``action_name`` is accepted as an alias for ``action`` (the mailbox
        routing convention vs. the documented engine kwarg) so either form
        reaches the engine path regardless of routing.
        """
        action = (action or action_name or "").upper()
        if not action:
            return "Error: send_diplomatic_action requires an action name"
        if action == "OPEN_BORDERS":
            # Session-based OPEN_BORDERS causes AI turn hang.
            # Route through the trade deal API instead (mutual open borders).
            return await self.propose_trade(
                other_player_id,
                offer_items=[{"type": "AGREEMENT", "subtype": "OPEN_BORDERS"}],
                request_items=[{"type": "AGREEMENT", "subtype": "OPEN_BORDERS"}],
            )
        is_war = action.endswith("_WAR") and action.startswith("DECLARE_")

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
            return await self._city_state_war(other_player_id)
        if kind != "MAJOR":
            return f"Error: INVALID_TARGET|{detail}"

        lua = lq.build_send_diplo_action(other_player_id, action)
        lines = await self.conn.execute_write(lua)
        result = _action_result(lines)

        if action in RESPONSEABLE_DIPLO_ACTIONS:
            # Response-able action toward a built-in AI: the chunk above only
            # validated and opened the session (the native button equivalent
            # — the engine's AI answers on later frames and applies the
            # effect from its own response). Wait for that answer, then tear
            # the session and the popped leader screen down.
            return await self._await_diplo_ai_answer(
                other_player_id, action, result
            )

        if not result.startswith("Error"):
            # _action_result renders Lua ERR: lines as "Error: ..." — never
            # compare against the raw "ERR:" prefix.
            if is_war:
                # War session left open for ~8s so the leader animation
                # plays. Background task will close session + dismiss
                # DiplomacyActionView.
                asyncio.create_task(
                    self._cleanup_war_diplomacy(other_player_id)
                )
            else:
                # One-way statement (denounce): the builder closes the
                # session and restores the UI in the same chunk, but the
                # statement events pop DiplomacyActionView asynchronously —
                # the same-frame hide runs before the view processes them,
                # leaving the leader screen up. Dismiss in a separate,
                # delayed round-trip.
                asyncio.create_task(self._cleanup_diplo_screen())

        return result

    async def _await_diplo_ai_answer(
        self, other_player_id: int, action: str, open_result: str
    ) -> str:
        """Wait for the built-in AI's answer to a just-opened response-able
        diplo session, then tear the session and leader screen down.

        The proposer-side chunk (``build_send_diplo_action`` with the
        response-able tag) is the native UI's button: a bare
        ``RequestSession`` whose answer the engine computes on later frames —
        there is no Lua-side moment to read it (``GetSessionInfo`` exposes
        only From/To). So the flow polls two oracles from separate
        round-trips:

        - ``build_diplo_effect_check`` — the validity flip. Valid-before +
          invalid-after means the effect registered (the established oracle;
          delegations additionally require ``HasDelegationAt`` in the
          direction the action creates).
        - ``build_diplo_adoption_check`` — once the DiplomacyActionView has
          adopted the session, the statement (the AI's answer) HAS been
          delivered. A missing flip after the settle window then means the
          answer was negative; no adoption within the timeout means the
          engine never answered.

        Teardown on every path (bare ``CloseSession``, settle, then the
        DAV-context ``Close()`` dismiss) mirrors the target-local recipe
        (DIPLO_EXECUTION_PLAN.md §3 step 9): the statement delivery pops the
        leader screen on the human's monitor, and closing + hiding in the
        same instant leaves a stale ``ms_ActiveSessionID`` that swallows the
        next session's statement event.
        """
        if not open_result.startswith("SESSION_OPENED"):
            # Validation or session-open failure — already an honest error.
            return open_result
        parts = open_result.split("|")
        try:
            sid = int(parts[1])
            me = int(parts[2])
        except (IndexError, ValueError):
            return f"Error: malformed session-open result: {open_result}"
        name = parts[3] if len(parts) > 3 else f"P{other_player_id}"
        noun = _DIPLO_ACTION_NOUNS.get(action, action)

        applied = False
        adopted = False
        view_state = ""
        deadline = time.monotonic() + _DIPLO_AI_ANSWER_TIMEOUT
        while True:
            valid, has_del = await self._read_diplo_effect(
                me, other_player_id, action
            )
            if valid is False and (
                action != "DIPLOMATIC_DELEGATION" or has_del is True
            ):
                applied = True
                break
            if not adopted:
                adopted, view_state = await self._check_diplo_adoption(sid)
                if adopted:
                    # The AI has answered; the settle window lets a possibly
                    # same-frame-stale effect read catch up before the
                    # missing flip is read as a rejection.
                    deadline = min(
                        deadline,
                        time.monotonic() + _DIPLO_AI_REJECT_SETTLE,
                    )
            if time.monotonic() >= deadline:
                break
            await asyncio.sleep(_DIPLO_AI_ANSWER_POLL_INTERVAL)

        note = await self._teardown_proposed_diplo_session(me, other_player_id)
        if applied:
            return f"OK:ACCEPTED|{name} accepted your {noun}{note}"
        if adopted:
            return (
                f"OK:REJECTED|{name} declined your {noun} proposal"
                f" (no effect registered){note}"
            )
        # One line for the whole attempt; the polls themselves are silent.
        log.warning(
            "%s to P%d (session %s) got no answer within %.0fs; diplomacy "
            "view state at the last poll: %s",
            action,
            other_player_id,
            sid,
            _DIPLO_AI_ANSWER_TIMEOUT,
            view_state or "not reported",
        )
        return (
            f"OK:NO_ANSWER|{name} did not answer within "
            f"{_DIPLO_AI_ANSWER_TIMEOUT:.0f}s — the session was closed and "
            f"no effect registered{note}"
        )

    async def _read_diplo_effect(
        self, from_player: int, to_player: int, action: str
    ) -> tuple[bool | None, bool | None]:
        """One validity-flip read: ``(valid, has_delegation)`` — either may
        be ``None`` when the read fails or the line is absent."""
        try:
            lines = await self.conn.execute_write(
                build_diplo_effect_check(from_player, to_player, action)
            )
        except Exception:
            log.debug("Diplo AI-answer effect check failed", exc_info=True)
            return None, None
        valid: bool | None = None
        has_del: bool | None = None
        for line in lines:
            if line.startswith("VALID|"):
                valid = line.split("|", 1)[1] == "true"
            elif line.startswith("HAS_DELEGATION|"):
                has_del = line.split("|", 1)[1] == "true"
        return valid, has_del

    async def _check_diplo_adoption(self, sid: int) -> tuple[bool, str]:
        """Has the DiplomacyActionView adopted this session yet? (Statement
        delivered = the AI's answer arrived.) Returns ``(adopted, state)``,
        the state being the view's session state as text for the log."""
        from civ_mcp import handoff

        try:
            lines = await self.conn.execute_in_named_state(
                handoff.DIPLO_SHIM_STATE, build_diplo_adoption_check(sid)
            )
        except Exception as e:
            log.debug("Diplo AI-answer adoption check failed", exc_info=True)
            return False, f"check failed: {e}"
        return parse_diplo_adoption(lines)

    async def _teardown_proposed_diplo_session(
        self, from_player: int, to_player: int
    ) -> str:
        """Teardown after a proposer-local response-able session: bare
        ``CloseSession``, a pause, then dismiss the leader screen — strictly
        separate round-trips (the recipe's live-observed requirement).

        Best effort — returns a note describing anything that failed (""
        when clean), appended to the caller's result message.
        """
        from civ_mcp import handoff

        notes: list[str] = []
        try:
            await self.conn.execute_write(
                build_diplo_close_step(from_player, to_player)
            )
        except Exception:
            notes.append("session close failed")
        if _DIPLO_AI_TEARDOWN_SETTLE > 0:
            await asyncio.sleep(_DIPLO_AI_TEARDOWN_SETTLE)
        try:
            # DAV context on purpose: the dismiss must go through the view's
            # own Close() — raw hide events skip the teardown and froze the
            # UI live (unbalanced bulk-hide bookkeeping).
            lines = await self.conn.execute_in_named_state(
                handoff.DIPLO_SHIM_STATE,
                handoff.build_dismiss_leader_screen_lua(),
            )
            if not any(line.startswith("DIPLO_VIEW_DISMISSED") for line in lines):
                notes.append("leader screen dismiss failed")
        except Exception:
            notes.append("leader screen dismiss failed")
        return "" if not notes else f" (teardown issues: {', '.join(notes)})"

    async def _cleanup_diplo_screen(self) -> None:
        """Background: dismiss the leader screen after a one-way statement.

        Same idiom as :meth:`_cleanup_war_diplomacy` and the diplo recipe
        teardown (DIPLO_EXECUTION_PLAN.md §2): engine-driven session events
        reach the view on later frames, so the dismiss must be its own
        delayed round-trip, never same-frame with the statement. It must
        run in the DiplomacyActionView context so it goes through the
        view's own ``Close()`` — raw hide events skip the teardown and
        froze the UI live (unbalanced bulk-hide bookkeeping).
        """
        await asyncio.sleep(2)
        try:
            from civ_mcp import handoff

            lines = await self.conn.execute_in_named_state(
                handoff.DIPLO_SHIM_STATE,
                handoff.build_dismiss_leader_screen_lua(),
            )
            if not any(l.startswith("DIPLO_VIEW_DISMISSED") for l in lines):
                # Close() failed — the screen is left open on purpose (raw
                # hide events would risk freezing the UI); the human can
                # close it manually.
                err = next(
                    (l[4:] for l in lines if l.startswith("ERR:")), "no result"
                )
                log.warning(
                    "Diplo screen dismiss failed (left open for manual "
                    "close): %s",
                    err,
                )
        except Exception as e:
            log.warning("Diplo screen cleanup failed: %s", e)

    async def _cleanup_war_diplomacy(self, other_player_id: int) -> None:
        """Background: dismiss war declaration diplomacy view after animation.

        Two-phase cleanup (must be separate Lua calls — the engine fires
        OnDiplomacySessionClosed asynchronously so the view needs a frame
        to transition from CONVERSATION_MODE to OVERVIEW_MODE):
        1. CloseSession — view transitions to OVERVIEW_MODE
        2. The view's own Close(), executed in the DiplomacyActionView
           context (handoff.build_dismiss_leader_screen_lua).  The old
           NaturalWonderPopup trick + raw hide events were unreliable and
           could leave the UI input-blocked.
        """
        await asyncio.sleep(8)
        try:
            from civ_mcp import handoff

            # Phase 1: close session → view goes to OVERVIEW_MODE
            await self.conn.execute_write(
                lq.build_war_close_session(other_player_id)
            )

            # Let engine process OnDiplomacySessionClosed
            await asyncio.sleep(1)

            # Phase 2: dismiss the view through its own Close()
            await self.conn.execute_in_named_state(
                handoff.DIPLO_SHIM_STATE,
                handoff.build_dismiss_leader_screen_lua(),
            )
        except Exception as e:
            log.warning("War diplomacy cleanup failed: %s", e)

    # ------------------------------------------------------------------
    # Trade deal methods (InGame context)
    # ------------------------------------------------------------------

    async def respond_to_deal(self, other_player_id: int, accept: bool) -> str:
        lua = lq.build_respond_to_deal(other_player_id, accept)
        lines = await self.conn.execute_write(lua)
        return _action_result(lines)

    async def propose_trade(
        self,
        other_player_id: int,
        offer_items: list[dict],
        request_items: list[dict],
    ) -> str:
        lua = lq.build_propose_trade(other_player_id, offer_items, request_items)
        result = await self._propose_deal(lua, other_player_id, lq.TRADE_COMMAND)
        # Dismiss the diplomacy UI the trade session popped.  Same idiom as
        # send_diplomatic_action: the session events reach the view on later
        # frames, so the dismiss is a separate delayed round-trip through the
        # view's own Close() (DiplomacyActionView context) — raw hide events
        # skip the view's teardown and can freeze the UI (see
        # handoff.build_dismiss_leader_screen_lua).
        asyncio.create_task(self._cleanup_diplo_screen())
        return result

    # ------------------------------------------------------------------
    # City-state operations (InGame context). City-states take plain player
    # operations, not diplomacy sessions; a request's effect only shows on a
    # later round-trip, so each one is confirmed by polling the state.
    # ------------------------------------------------------------------

    async def _player_kind(self, player_id: int) -> tuple[str, str]:
        """Classify a player: ``("MAJOR", "")``, ``("CITY_STATE", name)`` or
        ``("OTHER", reason)`` (unknown, unmet, ourselves, free cities,
        barbarians)."""
        lines = await self.conn.execute_write(
            lq.build_city_state_op(player_id, "KIND")
        )
        for line in lines:
            if line.startswith("KIND|"):
                parts = line.split("|", 2)
                return parts[1], parts[2] if len(parts) > 2 else ""
            if line.startswith("ERR:"):
                log.warning("player kind query failed: %s", line)
                return "OTHER", line[4:]
        log.warning("player kind query returned no KIND line: %r", lines)
        return "OTHER", f"could not classify player {player_id}"

    async def _city_state_request(self, player_id: int, op: str) -> str:
        """Send one city-state operation; returns the rendered result line
        (``"..._REQUESTED|name|..."`` or ``"Error: ..."``)."""
        lines = await self.conn.execute_write(
            lq.build_city_state_op(player_id, op)
        )
        for line in lines:
            if line.startswith("KIND|"):
                # The op was sent for a player that is not a city-state.
                parts = line.split("|", 2)
                why = parts[2] if len(parts) > 2 else "it is a major civilization"
                return f"Error: NOT_A_CITY_STATE|Player {player_id}: {why}"
        return _action_result(lines)

    async def _await_city_state(self, player_id: int, done) -> "lq.CityStateState | None":
        """Poll the city-state's state until ``done(state)`` holds.

        Returns the last state read (check it again with ``done``), or None
        when no read succeeded.
        """
        last = None
        for _ in range(8):
            await asyncio.sleep(0.25)
            try:
                lines = await self.conn.execute_write(
                    lq.build_city_state_status(player_id)
                )
            except Exception:
                log.warning("city-state status read failed", exc_info=True)
                continue
            state = lq.parse_city_state_status(lines)
            if state.error or not state.seen:
                log.warning("city-state status query: %s", state.error or lines)
                continue
            last = state
            if done(state):
                break
        return last

    async def levy_military(self, city_state_player_id: int) -> str:
        """Levy a city-state's military: pay gold to control its military
        units for a number of turns. Only its suzerain can."""
        result = await self._city_state_request(city_state_player_id, "LEVY")
        if not result.startswith("LEVY_REQUESTED|"):
            return result
        parts = result.split("|")
        name = parts[1]
        cost = parts[2] if len(parts) > 2 else "?"
        turns = parts[3] if len(parts) > 3 else "?"
        state = await self._await_city_state(
            city_state_player_id, lambda s: s.levy_counter >= 0
        )
        if state is None:
            return (
                f"Error: LEVY_UNCONFIRMED|The levy of {name} was requested "
                "but its state could not be read back. Check the City-States "
                "section of get_full_game_state."
            )
        if state.levy_counter < 0:
            log.warning("levy of player %d did not take effect", city_state_player_id)
            return (
                f"Error: LEVY_FAILED|The game did not start the levy of "
                f"{name}; no gold was spent as far as the game reports "
                f"(gold now {state.gold})."
            )
        # The units themselves are listed by the batch-wide world watch
        # (world_watch.py): they get new ids when they change hands.
        return (
            f"LEVIED|{name}'s military is yours for {turns} turns, for {cost} "
            f"gold (gold now {state.gold}). The {len(state.levied_units)} "
            "unit(s) cannot move this turn."
        )

    async def _city_state_war(self, city_state_player_id: int) -> str:
        result = await self._city_state_request(city_state_player_id, "WAR")
        if not result.startswith("WAR_REQUESTED|"):
            return result
        name = result.split("|", 1)[1]
        state = await self._await_city_state(
            city_state_player_id, lambda s: s.at_war
        )
        if state is not None and state.at_war:
            return f"WAR_DECLARED|Surprise war on the city-state {name} — now at war"
        log.warning("war on city-state %d did not take effect", city_state_player_id)
        return (
            f"Error: WAR_NOT_DECLARED|War on {name} was requested but the "
            "game does not report a state of war."
        )

    async def _city_state_peace(self, city_state_player_id: int) -> str:
        result = await self._city_state_request(city_state_player_id, "PEACE")
        if not result.startswith("PEACE_REQUESTED|"):
            return result
        name = result.split("|", 1)[1]
        state = await self._await_city_state(
            city_state_player_id, lambda s: not s.at_war
        )
        if state is not None and not state.at_war:
            return f"ACCEPTED|Peace established with the city-state {name}"
        log.warning("peace with city-state %d did not take effect", city_state_player_id)
        return (
            f"Error: PEACE_NOT_MADE|Peace with {name} was requested but the "
            "game still reports a state of war."
        )

    async def propose_peace(
        self,
        other_player_id: int,
        offer_items: list[dict] | None = None,
        request_items: list[dict] | None = None,
    ) -> str:
        """Propose peace to an AI civ, with optional trade items (built from
        flat params by the server, as for propose_trade)."""
        kind, detail = await self._player_kind(other_player_id)
        if kind == "CITY_STATE":
            if offer_items or request_items:
                return (
                    "Error: NO_TRADE_ITEMS|Peace with a city-state takes no "
                    "trade items."
                )
            return await self._city_state_peace(other_player_id)
        if kind != "MAJOR":
            return f"Error: INVALID_TARGET|{detail}"
        lua = lq.build_propose_peace(
            other_player_id, offer_items or [], request_items or []
        )
        result = await self._propose_deal(lua, other_player_id, lq.PEACE_COMMAND)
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
        asyncio.create_task(self._cleanup_diplo_screen())
        return result

    async def form_alliance(
        self,
        other_player_id: int,
        alliance_type: str,
        offer_items: list[dict] | None = None,
        request_items: list[dict] | None = None,
    ) -> str:
        """Propose an alliance to an AI civ, with optional trade items (built
        from flat params by the server, as for propose_trade)."""
        lua = lq.build_form_alliance(
            other_player_id, alliance_type.upper(), offer_items or [], request_items or []
        )
        result = await self._propose_deal(
            lua, other_player_id, lq.alliance_command(alliance_type)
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
        # The deal session may have popped the leader screen (see propose_trade).
        asyncio.create_task(self._cleanup_diplo_screen())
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

    async def set_policies(self, assignments: dict[int, str]) -> str:
        lua = lq.build_set_policies(assignments)
        lines = await self.conn.execute_write(lua)
        result = _action_result(lines)

        # The verification does not work, for some reason get_policies always returns
        # empty in this context. Sleeping for several seconds does not help. 
        # Have verified that the policies go through. If they fail the
        # agent will see it in the game state next turn. Leaving this here so
        # we can try to fix it later.

        # if not result.startswith("Error"):
        #     # Post-verify: RequestPolicyChanges can silently no-op (e.g. during era transitions)
        #     status = await self.get_policies()
        #     slot_map = {s.slot_index: s.current_policy for s in status.slots}
        #     mismatches = []
        #     for idx, pol in assignments.items():
        #         expected = None if pol.upper() == "NONE" else pol
        #         actual = slot_map.get(idx)
        #         if actual != expected:
        #             wanted = "EMPTY" if expected is None else pol
        #             got = actual or "EMPTY"
        #             mismatches.append(f"slot {idx} (wanted {wanted}, got {got})")
        #     if mismatches:
        #         result += (
        #             f"\nWARN:SILENT_FAILURE — engine rejected: {', '.join(mismatches)}. "
        #             "Try a different policy or retry next turn."
        #         )
        return result

    # ------------------------------------------------------------------
    # Governor methods (InGame context)
    # ------------------------------------------------------------------

    async def get_governors(self, include_unappointed: bool = False) -> str:
        """Governor status as ready-to-show text (rendered by governors.lua)."""
        lua = lq.build_governors_query(include_unappointed)
        lines = await self.conn.execute_write(lua)
        return "\n".join(lines)

    async def appoint_governor(self, governor_type: str) -> str:
        lua = lq.build_appoint_governor(governor_type)
        lines = await self.conn.execute_write(lua)
        return _action_result(lines)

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
        lines = await self.conn.execute_write(
            lq.build_assign_governor(governor_type, *targets[0])
        )
        result = _action_result(lines)
        if not result.startswith("ASSIGN_REQUESTED|"):
            log.warning("assign_governor %s to %s: %s", governor_type, targets[0], result)
            return result
        _, owner, target_city_id, governor, target, replaced = result.split("|")

        # The request lands on a later frame, so confirm it with new reads.
        status = lq.build_governor_assignment_status(
            governor_type, int(owner), int(target_city_id)
        )
        last = "its assignment could not be read back"
        for _ in range(8):
            await asyncio.sleep(0.25)
            try:
                lines = await self.conn.execute_write(status)
            except Exception:
                log.warning("governor assignment read failed", exc_info=True)
                continue
            there = next((l for l in lines if l.startswith("GOV_THERE|")), None)
            if there is not None:
                turns = there.split("|")[1]
                text = f"ASSIGNED|{governor} to {target}, "
                text += "established" if turns == "0" else f"{turns} turn(s) to establish"
                if replaced:
                    text += f". {replaced} was governor there and has been replaced"
                return text + "."
            elsewhere = next((l for l in lines if l.startswith("GOV_ELSEWHERE|")), None)
            if elsewhere is not None:
                last = f"the game still shows the governor in {elsewhere.split('|', 1)[1]}"
            else:
                log.warning("governor assignment status query: %r", lines)
        log.warning("assign_governor %s to %s not confirmed: %s", governor_type, target, last)
        return (
            f"Error: ASSIGN_UNCONFIRMED|{governor} was ordered to {target}, but {last}. "
            "Check the Governors section of get_full_game_state."
        )

    async def promote_governor(self, governor_type: str, promotion_type: str) -> str:
        lua = lq.build_promote_governor(governor_type, promotion_type)
        lines = await self.conn.execute_write(lua)
        result = _action_result(lines)
        if "PROMOTED" in result:
            # Verify promotion actually applied (RequestPlayerOperation is async)
            verify = await self.conn.execute_write(
                f"local me = Game.GetLocalPlayer(); "
                f"local pGovs = Players[me]:GetGovernors(); "
                f'local gov = GameInfo.Governors["{governor_type}"]; '
                f'local promo = GameInfo.GovernorPromotions["{promotion_type}"]; '
                f"if gov and promo then "
                f"  local g = pGovs:GetGovernor(gov.Hash); "
                f"  if g and g:HasPromotion(promo.Index) then "
                f'    print("VERIFIED") '
                f"  else "
                f'    print("ERR:PROMOTION_FAILED|{promotion_type} was not applied") '
                f"  end "
                f"else "
                f'  print("ERR:LOOKUP_FAILED") '
                f"end; "
                f'print("{lq.SENTINEL}")'
            )
            if any("ERR:" in l for l in verify):
                return _action_result(verify)
        return result

    # ------------------------------------------------------------------
    # City-state / Envoy methods (InGame context)
    # ------------------------------------------------------------------

    async def send_envoy(self, city_state_player_id: int) -> str:
        lua = lq.build_send_envoy(city_state_player_id)
        lines = await self.conn.execute_write(lua)
        result = _action_result(lines)
        if result.startswith("OK:ENVOY_SENT"):
            # Verify token actually decremented (async race condition workaround)
            await asyncio.sleep(0.1)
            try:
                verify_lines = await self.conn.execute_write(
                    f"local me = Game.GetLocalPlayer(); "
                    f"print(Players[me]:GetInfluence():GetTokensToGive()); "
                    f'print("{lq.SENTINEL}")'
                )
                if verify_lines and verify_lines[0].strip().lstrip("-").isdigit():
                    actual = int(verify_lines[0].strip())
                    result += f" (verified remaining: {actual})"
            except Exception:
                log.debug("Envoy verification failed", exc_info=True)
        return result

    # ------------------------------------------------------------------
    # Pantheon methods (InGame context)
    # ------------------------------------------------------------------

    async def get_pantheon_status(self) -> lq.PantheonStatus:
        lua = lq.build_pantheon_status_query()
        lines = await self.conn.execute_write(lua)
        return lq.parse_pantheon_status_response(lines)

    async def choose_pantheon(self, belief_type: str) -> str:
        # A belief can grant a unit; the batch-wide world watch reports it.
        lines = await self.conn.execute_write(lq.build_choose_pantheon(belief_type))
        return _action_result(lines)


    # ------------------------------------------------------------------
    # Religion founding methods (InGame context)
    # ------------------------------------------------------------------

    async def get_religion_founding_status(self) -> lq.ReligionFoundingStatus:
        lua = lq.build_religion_beliefs_query()
        lines = await self.conn.execute_write(lua)
        return lq.parse_religion_beliefs_response(lines)

    async def found_religion(
        self, religion_type: str, follower_belief: str, founder_belief: str
    ) -> str:
        lua = lq.build_found_religion(religion_type, follower_belief, founder_belief)
        lines = await self.conn.execute_write(lua)
        return _action_result(lines)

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

    async def purchase_tile(self, city_id: int, x: int, y: int) -> str:
        lua = lq.build_purchase_tile(city_id, x, y)
        lines = await self.conn.execute_write(lua)
        return _action_result(lines)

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

    async def change_government(self, government_type: str) -> str:
        lua = lq.build_change_government(government_type)
        lines = await self.conn.execute_write(lua)
        result = _action_result(lines)
        if result.startswith("Error"):
            return result

        # Report the new slot layout so the agent can build the complete
        # set_policies assignment without re-fetching the full game state.
        # RequestChangeGovernment is asynchronous, so the new government may
        # take a few frames to become readable: retry briefly until the
        # report shows the requested government.
        wanted = f"({government_type.upper()})"
        report: list[str] = []
        for _ in range(5):
            report = await self.conn.execute_write(
                lq.build_policies_query(slots_only=True)
            )
            # First text line is "Government: <name> (<type>)"; the response
            # may arrive as one multi-line string, so split before checking.
            if report and wanted in "\n".join(report).split("\n", 1)[0]:
                break
            await asyncio.sleep(0.3)
        else:
            result += (
                "\nWARN: the new government is not readable yet — the layout "
                "below may still show the previous government."
            )
        return result + "\n" + "\n".join(report)

    # ------------------------------------------------------------------
    # Great People (InGame context)
    # ------------------------------------------------------------------

    # The Great Person's unit is reported by the batch-wide world watch
    # (some take effect at once and have no unit).

    async def recruit_great_person(self, individual_id: int) -> str:
        lines = await self.conn.execute_write(
            lq.build_recruit_great_person(individual_id)
        )
        return _action_result(lines)

    async def patronize_great_person(
        self, individual_id: int, yield_type: str = "YIELD_GOLD"
    ) -> str:
        lines = await self.conn.execute_write(
            lq.build_patronize_great_person(individual_id, yield_type)
        )
        return _action_result(lines)

    async def reject_great_person(self, individual_id: int) -> str:
        lua = lq.build_reject_great_person(individual_id)
        lines = await self.conn.execute_write(lua)
        return lines[0] if lines else "No response"

    # ------------------------------------------------------------------
    # Great works (InGame context)
    # ------------------------------------------------------------------

    async def move_great_work(
        self, great_work_id: int, city_id: int, building_type: str, slot: int
    ) -> str:
        """Move a great work to a slot of one of our buildings, swapping it
        with the work that is there."""
        result = _action_result(
            await self.conn.execute_write(
                lq.build_move_great_work(great_work_id, city_id, building_type, slot)
            )
        )
        if not result.startswith("MOVE_REQUESTED|"):
            log.warning("move_great_work %s: %s", great_work_id, result)
            return result
        (_, work, src_city, src_building, src_slot, src_label, dst_label,
         swapped_id, swapped) = result.split("|")

        # The request lands on a later frame, so confirm it with new reads.
        status = lq.build_great_work_move_status(
            (int(src_city), src_building, int(src_slot)),
            (city_id, building_type, slot),
        )
        wanted = f"SLOTS|{swapped_id}|{great_work_id}"
        lines: list[str] = []
        for _ in range(8):
            await asyncio.sleep(0.25)
            try:
                lines = await self.conn.execute_write(status)
            except Exception:
                log.warning("great work move read failed", exc_info=True)
                continue
            if wanted in lines:
                text = f"MOVED|{work} is now in {dst_label}"
                if swapped:
                    text += f", and {swapped} is in {src_label}"
                themes = [l.split("|", 1)[1] for l in lines if l.startswith("THEME|")]
                return "\n".join([text + ".", *themes])
        log.warning(
            "move_great_work %s to %s not confirmed, wanted %r: %r",
            great_work_id, dst_label, wanted, lines,
        )
        return (
            f"Error: MOVE_UNCONFIRMED|{work} was ordered to {dst_label}, but the game "
            "does not show it there. Check the Great Works section of "
            "get_full_game_state."
        )

    async def choose_artifact(self, civ_player_id: int) -> str:
        """Choose whose artifact a finished dig uncovers."""
        result = _action_result(
            await self.conn.execute_write(lq.build_choose_artifact(civ_player_id))
        )
        if not result.startswith("ARTIFACT_REQUESTED|"):
            log.warning("choose_artifact %s: %s", civ_player_id, result)
            return result
        _, unit_id, artifact_index, civ, before = result.split("|")
        known = set(before.split(","))

        # The request lands on a later frame, so confirm it with new reads.
        status = lq.build_artifact_status()
        this_dig = f"PENDING|{unit_id}|{artifact_index}|"
        lines: list[str] = []
        chosen = False
        for _ in range(8):
            await asyncio.sleep(0.25)
            try:
                lines = await self.conn.execute_write(status)
            except Exception:
                log.warning("artifact status read failed", exc_info=True)
                continue
            pending = next((l for l in lines if l.startswith("PENDING|")), None)
            if pending is None and "NONE" not in lines:
                log.warning("artifact status query: %r", lines)
                continue
            if pending is not None and pending.startswith(this_dig):
                continue
            chosen = True
            new = [
                l.split("|", 2)[2]
                for l in lines
                if l.startswith("ARTIFACT|") and l.split("|")[1] not in known
            ]
            if new:
                text = f"ARTIFACT_CHOSEN|{'; '.join(new)}."
                if pending is not None:
                    text += (
                        " Another dig waits for a choice, civ_player_id one of: "
                        + pending.split("|", 3)[3]
                    )
                return text
        if chosen:
            log.warning("choose_artifact %s: no new artifact in a slot: %r", civ, lines)
            return (
                f"ARTIFACT_CHOSEN|The game took the choice of {civ}, but shows no new "
                "artifact in your slots yet. Check the Great Works section of "
                "get_full_game_state."
            )
        log.warning("choose_artifact %s not confirmed: %r", civ, lines)
        return (
            f"Error: CHOICE_UNCONFIRMED|{civ} was chosen, but the game still waits for "
            "the choice."
        )

    # ------------------------------------------------------------------
    # Trade route methods (InGame context)
    # ------------------------------------------------------------------

    async def get_trade_destinations(
        self, unit_id: int
    ) -> list[lq.TradeDestination]:
        lua = lq.build_trade_destinations_query(unit_id)
        lines = await self.conn.execute_write(lua)
        return lq.parse_trade_destinations_response(lines)

    async def make_trade_route(
        self, unit_id: int, target_x: int, target_y: int
    ) -> str:
        lua = lq.build_make_trade_route(unit_id, target_x, target_y)
        lines = await self.conn.execute_write(lua)
        return _action_result(lines)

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

    async def set_city_focus(self, city_id: int, yields: dict[str, str]) -> str:
        """Set the city's whole yield focus, yield to focused/normal/ignored.

        A yield that is not listed becomes normal. The game applies the
        request on a later frame, so the city is read back until its focus is
        the requested one and two reads in a row agree, in case the citizens
        move after the focus changes. The result has the city's yields before
        and after, its growth and the tiles it works now.
        """
        states: dict[str, str] = {}
        for name, state in yields.items():
            yield_type = f"YIELD_{name.upper().removeprefix('YIELD_')}"
            if yield_type in states:
                return f"Error: DUPLICATE_YIELD|{yield_type} is listed twice"
            if not isinstance(state, str) or state.lower() not in _FOCUS_STATES:
                return (
                    f"Error: INVALID_STATE|{name}: {state!r}, expected one of "
                    + ", ".join(_FOCUS_STATES)
                )
            states[yield_type] = state.lower()
        wanted = {y: s for y, s in states.items() if s != "normal"}

        # Normal yields are sent as well, so that a misspelled one is refused.
        before = await self.conn.execute_write(
            lq.build_city_yield_focus(city_id, states)
        )
        if any(line.startswith("ERR:") for line in before):
            return _action_result(before)

        lines: list[str] = []
        settled = False
        for _ in range(_FOCUS_READ_ATTEMPTS):
            await asyncio.sleep(_FOCUS_READ_SECONDS)
            previous = lines
            lines = await self.conn.execute_write(lq.build_city_yield_focus(city_id))
            if _parse_city_focus(lines) == wanted and lines == previous:
                settled = True
                break
        if _parse_city_focus(lines) != wanted:
            log.warning(
                "city %s: focus %r was requested but reads %r", city_id, wanted, lines
            )
            return (
                f"Error: FOCUS_NOT_APPLIED|requested {_describe_city_focus(wanted)}, "
                f"but the city's focus (FOCUS|focused|ignored) reads {lines}"
            )
        report = _city_yield_report(before, lines)
        if not settled:
            report.append(
                "WARNING: the city was still changing at the last read, so its "
                "yields and tiles may not be final."
            )
        for text in report:
            if text.startswith("WARNING"):
                log.warning("set_city_focus, city %s: %s", city_id, text)
        return "\n".join([f"FOCUS_SET|{_describe_city_focus(wanted)}", *report])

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

    async def get_full_game_state(self, managed_ids: tuple[int, ...]) -> str:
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
            lq.build_diplomacy_overview_query(managed_ids)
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


def _action_result(lines: list[str]) -> str:
    """Parse OK:/ERR: prefixed action responses.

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


def _parse_city_focus(lines: list[str]) -> dict[str, str] | None:
    """The focus in a ``FOCUS|<favored>|<ignored>`` line, yield type to
    "focused" or "ignored"; None when there is no such line."""
    for line in lines:
        parts = line.split("|")
        if parts[0] == "FOCUS" and len(parts) == 3:
            focus = {y: "focused" for y in parts[1].split(",") if y}
            focus.update({y: "ignored" for y in parts[2].split(",") if y})
            return focus
    return None


def _describe_city_focus(focus: dict[str, str]) -> str:
    """``FOOD focused, GOLD ignored``, or ``all yields normal``."""
    return (
        ", ".join(f"{y.removeprefix('YIELD_')} {state}" for y, state in focus.items())
        or "all yields normal"
    )


def _city_yield_report(before: list[str], after: list[str]) -> list[str]:
    """The lines on a city's yields, growth and worked tiles for the reader.

    Both arguments are replies of ``build_city_yield_focus``. A yield that
    differs between them is shown as ``Food 20.0 -> 16.0``.
    """

    def yields(lines: list[str]) -> dict[str, str]:
        for line in lines:
            if line.startswith("YIELDS|"):
                return dict(part.split(" ", 1) for part in line.split("|")[1:])
        return {}

    old = yields(before)
    shown = [
        f"{name} {value}"
        if old.get(name, value) == value
        else f"{name} {old[name]} -> {value}"
        for name, value in yields(after).items()
    ]
    report = [f"Yields: {', '.join(shown)}"] if shown else []
    return report + [line[4:] for line in after if line.startswith("TXT|")]


def _extract_captured_type(result: str) -> str:
    """Extract the civilian's unit type from a CAPTURE or DISPLACE result.

    The Lua line is ``CAPTURE|unit:UNIT_SETTLER at (x,y)``; the type is the
    ownership key checked against the GameCore OURS| lines. A DISPLACE line
    has the same form and the type is only used in the report.
    """
    import re

    m = re.search(r"unit:([A-Za-z0-9_]+)", result)
    return m.group(1) if m else ""


def _format_pending_attack(
    pending: lq.PendingAttack, target_x: int, target_y: int
) -> str:
    """Why an attack order from an adjacent tile was not carried out.

    The engine does not tell what entering the tile costs the unit, so only
    the facts that explain the failure are named, never a total: the terrain
    cost when it alone is more than the unit has left, and a river crossing.
    """
    where = f"Your unit is at ({pending.x},{pending.y}) with"
    moves = f"{pending.moves:g} of {pending.max_moves:g} movement points left"
    if pending.moves >= pending.max_moves:
        # A unit that has not moved can always enter an adjacent tile, so
        # movement is not the cause.
        log.warning(
            "attack_unit: order to (%d,%d) still queued at full movement: %r",
            target_x, target_y, pending,
        )
        return (
            "the attack did NOT happen: the game kept the order waiting for an"
            f" unknown reason. {where} {moves}."
        )
    why = ""
    if pending.river_crossing:
        why = (
            f" The tile's terrain costs {pending.terrain_cost}, and crossing the"
            " river to it costs extra."
        )
    elif pending.terrain_cost > pending.moves:
        why = f" The tile's terrain costs {pending.terrain_cost}."
    return (
        f"the attack did NOT happen: not enough movement. {where} {moves}, too"
        f" few to enter ({target_x},{target_y}) this turn.{why}"
    )


def _format_attack_outcome(
    before: lq.AttackOutcome, after: lq.AttackOutcome, target_class: str
) -> str:
    """The human-readable post-combat line, from the GameCore state before and
    after an attack that landed."""
    parts: list[str] = []
    old, new = before.target(target_class), after.target(target_class)
    if new is not None and new.mine:
        parts.append("city CAPTURED — it is yours")
    elif old is not None:
        if new is None or new.key != old.key:
            # Another unit in its place (a different key) counts as gone too
            gone = "GONE" if target_class == "DISTRICT" else "KILLED"
            parts.append(f"enemy HP: {old.hp} -> {gone}")
        else:
            parts.append(f"enemy HP: {old.hp} -> {new.hp}/{new.hp_max}")
            if old.wall_max > 0:
                parts.append(
                    f"enemy walls: {old.wall_hp} -> {new.wall_hp}/{new.wall_max}"
                )
    if before.attacker_hp >= 0:
        now = after.attacker_hp if after.attacker_hp >= 0 else "KILLED"
        parts.append(f"your HP: {before.attacker_hp} -> {now}")
    return " | ".join(parts)


