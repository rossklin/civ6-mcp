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
from civ_mcp.diary import (
    game_keyed_diary_path as _diary_path,
    get_current_plans as _get_current_plans,
)
from civ_mcp.lua._helpers import load_lua_template
from civ_mcp.lua.diplomacy import (
    RESPONSEABLE_DIPLO_ACTIONS,
    build_diplo_adoption_check,
    build_diplo_close_step,
    build_diplo_effect_check,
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
from civ_mcp.narrate import narrate_settle_candidates, narrate_units
from civ_mcp.narrate_unified import narrate_full_state

if TYPE_CHECKING:
    from civ_mcp.spatial import SpatialTracker

log = logging.getLogger(__name__)

# Placing a map tack takes separate round-trips (create, set type, read back)
# with a pause between them; see GameState.place_map_tack.
# Unit actions that add production to a city and can thereby complete the
# unit it is building at once; unit_action reports the new unit for these.
_UNIT_CREATING_ACTIONS = frozenset(
    {"UNITOPERATION_HARVEST_RESOURCE", "UNITOPERATION_REMOVE_FEATURE"}
)

# unit_action ids that make the engine move the unit by itself. Their result
# reports the new position and what came into view, as move_unit does. Add
# an action here once it is verified live.
_UNIT_MOVING_ACTIONS = frozenset({"UNITOPERATION_AUTOMATE_EXPLORE"})
# GameState._await_unit_move: position reads, 0.25 s apart. A unit still on
# its start tile after _MOVE_START_POLLS reads is taken as not moving.
_MOVE_START_POLLS = 4
_MOVE_MAX_POLLS = 12

_MAP_TACK_SETTLE_SECONDS = 0.5
_MAP_TACK_SET_ATTEMPTS = 3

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
        self._last_snapshot: lq.TurnSnapshot | None = None
        self._game_identity: tuple[str, int] | None = None  # (civ_type, seed)
        self._diary_written_turn: int | None = (
            None  # guard against double-write per turn
        )
        self._end_turn_blocked: bool = False  # last end_turn hit a blocker (diplo/WC)
        self._pending_end_turn: bool = False  # ACTION_ENDTURN already in flight
        self._pending_end_turn_from: int | None = (
            None  # turn number when ACTION_ENDTURN was sent
        )
        self._high_water_turn: int = 0  # highest turn seen (for regression detection)
        self._local_player_id: int = 0  # human player (always 0 in single-player)
        self._last_game_over: lq.GameOverStatus | None = (
            None  # captured by execute_end_turn for server.py
        )
        # (ts, turn, save_name) for each successful save load — used to detect
        # save scumming in _check_save_scumming(). Bounded to last 50 entries.
        self._save_load_history: list[tuple[float, int, str]] = []
        self._run_aborted: bool = False  # set when save scumming threshold is exceeded
        # Per-turn advisor call budget — prevents compulsive advisor loops
        # (e.g. Gemini Pro's 1,567 get_wonder_advisor calls in a single turn).
        # Reset in execute_end_turn on successful turn advance.
        self._advisor_calls_this_turn: int = 0
        # One-shot warning from the most recent advisor call, consumed and
        # cleared by the server wrapper.
        self._advisor_budget_warning: str | None = None
        # Informational notes from auto-resolved diplomacy (e.g. war
        # declarations) stashed during end_turn, drained into the turn
        # report by build_post_turn_report.  Proposal sessions and pending
        # deals are auto-resolved SILENTLY — they expect a reaction the
        # agent has no path to give, and surfacing them invites hunting.
        self._diplo_auto_notes: list[str] = []
        # Last sequence number of the game feedback log (effect_log.lua)
        # already reported to this seat; None until it first asks. See
        # effect_feed.py.
        self._effect_seq: int | None = None
        # Diplomatic-state watch (pid -> last seen state name, e.g. "WAR"):
        # transitions into WAR/DENOUNCED are reported as turn-report notes
        # (end_turn._auto_clear_diplomacy).  Pre-marked by our own
        # declarations so they are not announced as foreign events.
        self._diplo_state_watch: dict[int, str] = {}
        # True once the watch query has succeeded once.  From then on a
        # player that is new to the watch is reported as a newly met civ.
        self._diplo_watch_seeded: bool = False
        # World Congress (see end_turn.py).  The turn at whose end a session
        # is due, set by end_turn on that turn and cleared once the outcome
        # has gone into a turn report.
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

        Kept: the connection, the spatial tracker, the game identity and the
        local player id, which a load of the same game does not change.
        """
        # Baselines for the turn report and the end-turn bookkeeping.
        self._last_snapshot = None
        self._end_turn_blocked = False
        self._pending_end_turn = False
        self._pending_end_turn_from = None
        self._last_game_over = None
        # The loaded turn may be lower than the highest one seen, which
        # end_turn would report as a wrong save.
        self._high_water_turn = 0
        self._diary_written_turn = None
        self._advisor_calls_this_turn = 0
        self._advisor_budget_warning = None
        # Diplomatic-state watch: a civ this seat had met, or a war it was
        # in, may be undone. The next query adopts the loaded state silently.
        self._diplo_state_watch = {}
        self._diplo_watch_seeded = False
        self._diplo_auto_notes = []
        # The feedback log lives in the game and starts again from zero, so
        # the old place in it would skip what the new log holds.
        self._effect_seq = None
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
                    self._last_snapshot = None
                    self._diary_written_turn = None
                    self._last_game_over = None
                    self._save_load_history = []
                    self._run_aborted = False
                    self._advisor_calls_this_turn = 0
                    self._advisor_budget_warning = None
                self._game_identity = new_id
                return self._game_identity
        return ("unknown", 0)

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
            log.debug("Game-over check failed in InGame, trying GameCore")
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
        # reported by the game feedback log, see effect_feed.py.
        await self._snapshot_visibility("Move")
        lua = lq.build_move_unit(unit_id, target_x, target_y)
        lines = await self.conn.execute_write(lua)
        result = _action_result(lines)
        # Post-move: read actual position from GameCore (move is async in InGame)
        if result.startswith(("MOVING_TO", "CAPTURE_MOVE", "SWAPPING")):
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
                                    r"(?:MOVING_TO|CAPTURE_MOVE|SWAPPING)\|(\d+),(\d+)",
                                    result,
                                )
                                if tgt_match:
                                    tx, ty = (
                                        int(tgt_match.group(1)),
                                        int(tgt_match.group(2)),
                                    )
                                    if (now_x, now_y) != (tx, ty):
                                        result += f"|STOPPED_MID_PATH (moves exhausted)"
                        break
            except Exception:
                log.warning("Post-move position read failed", exc_info=True)
        now_match = re.search(r"now_at:(\d+),(\d+)", result)
        if "|BLOCKED" not in result and now_match:
            result += await self._report_visibility(
                (int(now_match.group(1)), int(now_match.group(2))), "Move"
            )
        return result

    async def _snapshot_visibility(self, what: str) -> None:
        """Record what is revealed/visible before a unit moves.

        The snapshot is kept in the game's Lua state and compared by
        :meth:`_report_visibility` after the move. Best-effort: a failure is
        logged and never blocks the action.
        """
        try:
            await self.conn.execute_read(lq.build_pre_move_snapshot_query())
        except Exception:
            log.warning("%s: visibility snapshot failed", what, exc_info=True)

    async def _report_visibility(self, now_xy: tuple[int, int], what: str) -> str:
        """Text for what a unit's move made visible, to append to its result.

        The game itself diffs visibility against the snapshot taken by
        :meth:`_snapshot_visibility` (GameCore, which is fresh right after a
        move), so no sight range has to be assumed. Only when something
        changed do we spend a second query to describe those tiles, using
        the same describer as the map dump (InGame). The snapshot is
        single-use, so call this once the unit has stopped moving.

        *now_xy* is where the unit ended up, for the discovery record.
        Returns "" when nothing came into view or the report failed (logged).
        """
        try:
            text = ""
            diff_lines = await self.conn.execute_read(lq.build_visibility_diff_query())
            new_tiles, unit_tiles = lq.parse_visibility_diff(diff_lines)
            if new_tiles or unit_tiles:
                desc_lines = await self.conn.execute_write(
                    lq.build_describe_tiles_query(new_tiles + unit_tiles)
                )
                described = lq.parse_described_tiles(desc_lines)
                # The diff runs in GameCore, which has no IsUnitVisible,
                # so it also reports tiles whose only foreign unit is one
                # we cannot see (stealth). The describing query does
                # filter those; drop a tile it shows no foreign unit on.
                unit_tiles = [
                    xy
                    for xy in unit_tiles
                    if xy not in described or "**[" in described[xy]
                ]
                text = _format_move_visibility(new_tiles, unit_tiles, described)
            if new_tiles and self.spatial is not None:
                await self.spatial.record_discovery(
                    "unit_action", now_xy, set(new_tiles), 0
                )
            return text
        except Exception:
            log.warning("%s: visibility report failed", what, exc_info=True)
            return ""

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

    async def attack_unit(self, unit_id: int, target_x: int, target_y: int) -> str:
        lua = lq.build_attack_unit(unit_id, target_x, target_y)
        lines = await self.conn.execute_write(lua)
        result = _action_result(lines)
        # Combat estimates now live in the game state (units section), not here.
        # Post-combat HP is unreadable from InGame within the same turn (async
        # combat resolution), but GameCore (execute_read) reflects the true
        # state once resolved. Poll GameCore for the actual outcome. Every
        # attack kind has a GameCore-verifiable effect: damage changes at
        # least one combatant's HP, and a civilian capture changes the
        # civilian's ownership (OURS| lines) — no damage lands for a capture.
        is_melee = result.startswith("MELEE_ATTACK")
        is_ranged = result.startswith("RANGE_ATTACK")
        is_air = result.startswith("AIR_ATTACK")
        is_theological = result.startswith("THEOLOGICAL_ATTACK")
        is_capture = result.startswith("CAPTURE")
        if not (
            is_melee or is_ranged or is_air or is_theological or is_capture
        ):
            return result
        pre_enemy_hp = _extract_pre_hp(result)
        pre_att_hp = _extract_attacker_pre_hp(result)
        outcome: lq.AttackOutcome | None = None
        resolved = False
        if is_capture:
            # No damage lands — verify by ownership: the captured unit joins
            # the local player and appears in the OURS| lines at the tile.
            captured_type = _extract_captured_type(result)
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
            return result + (
                f"\n  Post-combat: capture did NOT complete — {captured_type} shows no"
                f" ownership change at ({target_x},{target_y}); the order may have been"
                " silently blocked (popup/diplomacy) or movement rules prevented"
                " entering the tile."
            )
        # Which occupancy class the attack engaged — the outcome query reads
        # that unit (not whatever else shares the tile) as the enemy.
        if is_theological:
            target_class = "RELIGIOUS"
        elif "|target_class:SUPPORT" in result:
            target_class = "SUPPORT"
        else:
            target_class = "MILITARY"
        for _ in range(4):
            await asyncio.sleep(0.4)
            try:
                out_lines = await self.conn.execute_read(
                    lq.build_attack_outcome_query(
                        unit_id, target_x, target_y, target_class=target_class
                    )
                )
            except Exception as e:
                log.debug("Attack outcome read failed: %s", e)
                continue
            query_err = next((l for l in out_lines if l.startswith("ERR:")), None)
            if query_err is not None:
                # The outcome query itself failed (not the attack) — say so
                # instead of guessing an outcome.
                log.warning("Attack outcome query failed: %s", query_err)
                return (
                    result
                    + "\n  Post-combat: outcome could not be read — "
                    + query_err
                )
            outcome = lq.parse_attack_outcome(out_lines)
            if outcome is None:
                continue
            if not outcome.enemy_present:
                resolved = True
                break  # enemy gone -> killed
            if pre_enemy_hp is not None and outcome.enemy_hp != pre_enemy_hp:
                resolved = True
                break  # enemy took damage
            if (
                pre_att_hp is not None
                and outcome.attacker_hp >= 0
                and outcome.attacker_hp != pre_att_hp
            ):
                resolved = True
                break  # attacker took damage
        if resolved:
            outcome_str = _format_attack_outcome(
                outcome, pre_enemy_hp, pre_att_hp
            )
        elif (
            (is_melee or is_theological)
            and outcome is not None
            and outcome.attacker_dist > 1
        ):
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
            outcome_str = "Combat could not resolve, probably insufficient movement to reach the target."
        return result + "\n  Post-combat: " + outcome_str

    async def city_attack(self, city_id: int, target_x: int, target_y: int) -> str:
        lua = lq.build_city_attack(city_id, target_x, target_y)
        lines = await self.conn.execute_write(lua)
        result = _action_result(lines)
        if result.startswith("CITY_RANGE_ATTACK"):
            pre_hp = _extract_pre_hp(result)
            await asyncio.sleep(0.3)
            followup: list[str] = []
            try:
                followup = await self.conn.execute_write(
                    lq.build_attack_followup_query(target_x, target_y)
                )
            except Exception:
                followup = []
            try:
                followup_str = _format_attack_followup(followup)
                post_hp = _extract_post_hp(followup)
                damage_info = ""
                if pre_hp is not None and post_hp is not None and post_hp < pre_hp:
                    damage_info = f"|damage dealt:{pre_hp - post_hp}"
                elif not any(l.startswith("UNIT|") for l in followup):
                    if pre_hp is not None:
                        damage_info = f"|damage dealt:{pre_hp} (killed)"
                    followup_str = "Target eliminated"

                result += damage_info + "\n  Post-combat: " + followup_str
            except Exception as e:
                log.debug("City attack followup failed: %s", e)
        return result

    async def resolve_city_capture(self, action: str) -> str:
        lua = lq.build_resolve_city_capture(action)
        lines = await self.conn.execute_write(lua)
        return _action_result(lines)

    async def found_city(self, unit_id: int) -> str:
        lua = lq.build_found_city(unit_id)
        # Founding can grant units (the Maya get a Builder in a city near
        # their capital), so the new units are reported with the city.
        units_before = await self._snapshot_own_unit_ids("Found city")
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
                result += await self._report_new_units(
                    units_before, what="Found city", polls=3, none_text=None
                )

        # On settle failure, run the settle advisor to suggest alternatives
        if result.startswith("Error: CANNOT_FOUND") or result.startswith(
            "Error: FOUND_FAILED"
        ):
            try:
                advisor_result = await self.get_settle_advisor(unit_id)
                result += "\n\n" + advisor_result
            except Exception as e:
                log.debug("Settle advisor failed: %s", e)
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
        body = "\n".join(lines).strip("\n")
        if not body:
            log.warning("Found city: no details returned for city %s", city_id)
            return "\nNew city: details could not be read"
        return "\nNew city:\n" + body

    async def get_settle_advisor(self, unit_id: int) -> str:
        lua = lq.build_settle_advisor_query(unit_id)
        lines = await self.conn.execute_read(lua)
        candidates = lq.parse_settle_advisor_response(lines)
        if candidates:
            return narrate_settle_candidates(candidates)
        # Auto-fallback to global scan when no local candidates
        try:
            global_candidates = await self.get_global_settle_scan()
            if global_candidates:
                header = "No valid settle locations within 5 tiles. Best sites on revealed map:\n"
                return header + narrate_settle_candidates(global_candidates[:5])
        except Exception:
            log.debug("Global settle fallback failed", exc_info=True)
        return "No valid settle locations found within 5 tiles or on revealed map."

    async def get_global_settle_scan(self) -> list[lq.SettleCandidate]:
        lua = lq.build_global_settle_scan()
        lines = await self.conn.execute_read(lua)
        return lq.parse_settle_advisor_response(lines)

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
        # A harvest or feature removal adds production to the city, which
        # can complete the unit it is building at once.
        may_create = unit_action.upper() in _UNIT_CREATING_ACTIONS
        before = (
            await self._snapshot_own_unit_ids("Unit action") if may_create else None
        )
        # An order the engine carries out by moving the unit: report where
        # it went and what came into view, as move_unit does.
        may_move = unit_action.upper() in _UNIT_MOVING_ACTIONS
        from_xy = None
        if may_move:
            await self._snapshot_visibility("Unit action")
            from_xy = await self._read_unit_position(unit_id, "Unit action")
        lines = await self.conn.execute_write(lua)
        result = _action_result(lines)
        ok = any(l.startswith("OK:") for l in lines)
        if may_create and ok:
            result += await self._report_new_units(
                before, what="Unit action", polls=3, none_text=None
            )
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
                result += await self._report_visibility(now_xy, "Unit action")
        return result

    async def _snapshot_own_unit_ids(
        self, what: str
    ) -> dict[int, tuple[str, int, int]] | None:
        """Our unit ids before an action that may create a unit.

        None (with a logged warning) when the list could not be read.
        """
        try:
            return lq.parse_own_unit_ids(
                await self.conn.execute_read(lq.build_own_unit_ids_query())
            )
        except Exception:
            log.warning("%s: unit snapshot failed", what, exc_info=True)
            return None

    async def _report_new_units(
        self,
        before: dict[int, tuple[str, int, int]] | None,
        *,
        what: str,
        polls: int,
        none_text: str | None,
    ) -> str:
        """Describe the units created since ``before`` was taken.

        Returns text to append to the action's result: the new units with
        the same detail as the Units section of the full game state, so the
        agent does not have to fetch the state to learn about them.

        The effects of a request land asynchronously (see
        docs/engine-and-project-notes.md, "Player and city operations land
        asynchronously"), so the unit ids are re-read up to ``polls`` times,
        0.25 s apart, and compared with ``before`` (from
        :meth:`_snapshot_own_unit_ids`).

        ``none_text`` is what to say when no unit appears. Pass None for an
        action that only sometimes creates a unit: then nothing is appended
        when none appears or when ``before`` could not be read.
        """
        if before is None:
            if none_text is None:
                return ""
            return "\nNew unit: unknown (unit list could not be read)"

        new: dict[int, tuple[str, int, int]] = {}
        for _ in range(polls):
            await asyncio.sleep(0.25)
            try:
                after = lq.parse_own_unit_ids(
                    await self.conn.execute_read(lq.build_own_unit_ids_query())
                )
            except Exception:
                log.warning("%s: unit readback failed", what, exc_info=True)
                continue
            new = {uid: info for uid, info in after.items() if uid not in before}
            if new:
                break
        if not new:
            if none_text is None:
                return ""
            log.warning("%s: no new unit appeared", what)
            return "\n" + none_text

        # Full details from the Units query, limited to the new units. It
        # runs in InGame, which can learn of the unit a moment after
        # GameCore, hence the second attempt.
        units: list[lq.UnitInfo] = []
        for attempt in range(2):
            if attempt:
                await asyncio.sleep(0.25)
            try:
                unit_lines = await self.conn.execute_write(
                    lq.build_units_query(only_unit_ids=sorted(new))
                )
                units = [
                    u for u in lq.parse_units_response(unit_lines) if u.unit_id in new
                ]
            except Exception:
                log.warning("%s: new unit details query failed", what, exc_info=True)
                continue
            if len(units) == len(new):
                break

        text = ""
        if units:
            heading = "New unit:" if len(new) == 1 else "New units:"
            text += "\n" + narrate_units(units, heading=heading)
        described = {u.unit_id for u in units}
        for uid, (utype, x, y) in new.items():
            if uid not in described:
                log.warning("%s: no details for new unit %s (%s)", what, uid, utype)
                text += (
                    f"\nNew unit: {utype} [id:{uid}] at ({x},{y})"
                    " (details could not be read)"
                )
        return text

    async def skip_unit(self, unit_id: int) -> str:
        lua = lq.build_skip_unit(unit_id)
        lines = await self.conn.execute_read(lua)
        return _action_result(lines)

    async def skip_remaining_units(self) -> str:
        # First try to fortify/heal combat units (InGame context)
        fortify_result = ""
        try:
            lua_fort = lq.build_fortify_remaining_units()
            fort_lines = await self.conn.execute_write(lua_fort)
            fortify_result = _action_result(fort_lines)
        except Exception as e:
            log.debug("Fortify remaining failed: %s", e)
        # Then skip anything still with moves (GameCore context)
        lua = lq.build_skip_remaining_units()
        lines = await self.conn.execute_read(lua)
        skip_result = _action_result(lines)
        if fortify_result and not fortify_result.startswith("Error"):
            return f"{fortify_result}\n{skip_result}"
        return skip_result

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

        # If CanStartOperation failed but CanProduce passed, verify via readback
        if any("MAYBE:" in l for l in lines):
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
                    if itype == "DISTRICT":
                        hint = f" Tried ({target_x},{target_y})."
                        try:
                            placements = await self.get_district_advisor(
                                city_id, item_name
                            )
                            if isinstance(placements, list) and placements:
                                alts = ", ".join(
                                    f"({p.x},{p.y}) Adj +{p.total_adjacency}"
                                    for p in placements[:5]
                                )
                                hint += f" Valid tiles: {alts}."
                        except Exception:
                            pass
                        hint += " Use place_map_tack to check a tile."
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
                                " with the district's target_x/target_y)."
                            )
                        else:
                            bld_info = item_name.replace("BUILDING_", "")
                            hint = (
                                f" Hint: {bld_info} may require a completed"
                                " district or prerequisite building."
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
                return (
                    f"Error: SILENT_FAILURE|{item_name} appeared to set but "
                    f"the game engine did not persist it ({not_set}). Retry "
                    f"the same call, or use purchase_item to force-commit "
                    f"with gold/faith."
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
        lua = lq.build_purchase_item(city_id, item_type, item_name, yield_type)
        is_unit = item_type.upper() == "UNIT"
        before = await self._snapshot_own_unit_ids("Purchase") if is_unit else None
        lines = await self.conn.execute_write(lua)
        result = _action_result(lines)
        if is_unit and any(l.startswith("OK:") for l in lines):
            result += await self._report_new_units(
                before,
                what="Purchase",
                polls=8,
                none_text=(
                    "New unit: none appeared yet — check the Units section"
                    " of get_full_game_state"
                ),
            )
        return result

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
                # Pre-mark the state watch so end_turn's diff does not
                # announce OUR declaration as a foreign war event.
                self._diplo_state_watch[other_player_id] = "WAR"
            else:
                # One-way statement (denounce): the builder closes the
                # session and restores the UI in the same chunk, but the
                # statement events pop DiplomacyActionView asynchronously —
                # the same-frame hide runs before the view processes them,
                # leaving the leader screen up. Dismiss in a separate,
                # delayed round-trip.
                asyncio.create_task(self._cleanup_diplo_screen())
                if action.upper() == "DENOUNCE":
                    # Their state toward us may sour after we denounce them —
                    # pre-mark so the watcher does not report it as their
                    # denouncement of us.
                    self._diplo_state_watch[other_player_id] = "DENOUNCED"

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
                adopted = await self._check_diplo_adoption(sid)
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

    async def _check_diplo_adoption(self, sid: int) -> bool:
        """Has the DiplomacyActionView adopted this session yet? (Statement
        delivered = the AI's answer arrived.)"""
        from civ_mcp import handoff

        try:
            lines = await self.conn.execute_in_named_state(
                handoff.DIPLO_SHIM_STATE, build_diplo_adoption_check(sid)
            )
        except Exception:
            log.debug("Diplo AI-answer adoption check failed", exc_info=True)
            return False
        return any(line == "ADOPTED|true" for line in lines)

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
        lines = await self.conn.execute_write(lua)
        lq.log_deal_duration_warnings(lines)
        result = _action_result(lines)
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
        units = "".join(
            f"\n  {utype} [id:{uid}] at ({x},{y})"
            for uid, utype, x, y in state.levied_units
        )
        return (
            f"LEVIED|{name}'s military is yours for {turns} turns, for {cost} "
            f"gold (gold now {state.gold}). The units cannot move this turn. "
            f"{len(state.levied_units)} unit(s):{units}"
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

    async def propose_peace(self, other_player_id: int) -> str:
        kind, detail = await self._player_kind(other_player_id)
        if kind == "CITY_STATE":
            return await self._city_state_peace(other_player_id)
        if kind != "MAJOR":
            return f"Error: INVALID_TARGET|{detail}"
        lua = lq.build_propose_peace(other_player_id)
        lines = await self.conn.execute_write(lua)
        result = _action_result(lines)
        if result.startswith("Error"):
            return result
        # War state is async — verify with a second round-trip
        verify_lines = await self.conn.execute_write(
            lq.build_check_war_state(other_player_id)
        )
        at_peace = any("AT_PEACE" in l for l in verify_lines)
        name = result.split("|", 1)[1] if "|" in result else f"player {other_player_id}"
        if at_peace:
            return f"ACCEPTED|Peace established with {name}"
        else:
            return f"REJECTED|{name} rejected your peace offer"

    async def form_alliance(self, other_player_id: int, alliance_type: str) -> str:
        lua = lq.build_form_alliance(other_player_id, alliance_type.upper())
        lines = await self.conn.execute_write(lua)
        return _action_result(lines)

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

    async def assign_governor(self, governor_type: str, city_id: int) -> str:
        lua = lq.build_assign_governor(governor_type, city_id)
        lines = await self.conn.execute_write(lua)
        return _action_result(lines)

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
        return await self._run_with_new_units_report(
            lua = lq.build_choose_pantheon(belief_type),
            what = "Choose pantheon belief",
            none_text = None
        )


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

    async def get_dedications(self) -> lq.DedicationStatus:
        lua = lq.build_dedications_query()
        lines = await self.conn.execute_write(lua)
        return lq.parse_dedications_response(lines)

    async def choose_dedication(self, dedication_index: int) -> str:
        lua = lq.build_choose_dedication(dedication_index)
        lines = await self.conn.execute_write(lua)
        return _action_result(lines)

    # ------------------------------------------------------------------
    # District / wonder advisor (with per-turn budget)
    # ------------------------------------------------------------------

    # Pathological loops (Gemini Pro's 1,567 calls in one turn) motivate a
    # per-turn budget. Opus averages 2-4 advisor calls/turn so 20 leaves
    # 5x headroom for legitimate exploration.
    ADVISOR_BUDGET_SOFT = 10
    ADVISOR_BUDGET_HARD = 20

    def _advisor_budget_check(self) -> tuple[str | None, str | None]:
        """Check advisor budget. Returns (hard_error, soft_warning).

        - hard_error: short-circuit string if budget exceeded (caller returns it)
        - soft_warning: string to prepend to the result, or None
        """
        # Increment unconditionally — the hard-cap path stays sticky until
        # the end-of-turn reset, and reporting the true call count is more
        # honest for logs and telemetry.
        self._advisor_calls_this_turn += 1
        n = self._advisor_calls_this_turn
        if n > self.ADVISOR_BUDGET_HARD:
            return (
                f"ERR:ADVISOR_BUDGET_EXCEEDED|You have made {n} advisor calls "
                f"this turn (limit {self.ADVISOR_BUDGET_HARD}). The advisors "
                f"rank placements; they are not for brute-forcing every "
                f"wonder or district. Make a decision with the information "
                f"you already have, skip this step, or end your turn. Budget "
                f"resets next turn.",
                None,
            )
        if n >= self.ADVISOR_BUDGET_SOFT:
            return (
                None,
                f"ADVISOR BUDGET WARNING: {n}/{self.ADVISOR_BUDGET_HARD} "
                f"advisor calls this turn. Consolidate your queries — the "
                f"advisors rank placements, not iterate through options.",
            )
        return None, None

    async def get_district_advisor(
        self, city_id: int, district_type: str
    ) -> list[lq.DistrictPlacement] | str:
        """Returns placements list, or an error string if placement is impossible."""
        hard_err, soft_warn = self._advisor_budget_check()
        if hard_err:
            return hard_err
        lua = lq.build_district_advisor_query(city_id, district_type)
        lines = await self.conn.execute_write(lua)
        # Check for error bail lines (parser only looks for DPLOT| and silently
        # discards errors, losing the actual reason for failure)
        for line in lines:
            if line.startswith("ERR:"):
                return line  # propagate the specific error to the agent
        # Warning only attaches to the success path — error-string returns
        # bypass the server wrapper's narration branch and would otherwise
        # leave a stale warning for the next advisor call.
        self._advisor_budget_warning = soft_warn
        return lq.parse_district_advisor_response(lines)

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

    async def _run_with_new_units_report(
        self, 
        lua: str, 
        what: str,
        none_text: str
    ) -> str:
        """Run lua code in InGame context and report the unit it maybe created.
        Set the none_text to a string if unit creation is assumed.
        """
        before = await self._snapshot_own_unit_ids(what)
        lines = await self.conn.execute_write(lua)
        result = _action_result(lines)
        if result.startswith("Error:"):
            return result
        return result + await self._report_new_units(
            before,
            what = what,
            polls = 3 if none_text is None else 8,
            none_text = none_text,
        )

    # ------------------------------------------------------------------
    # Great People (InGame context)
    # ------------------------------------------------------------------

    async def recruit_great_person(self, individual_id: int) -> str:
        return await self._run_with_new_units_report(
            lua = lq.build_recruit_great_person(individual_id),
            what = "Great person",
            none_text = (
                "New unit: none appeared yet — some Great People take effect"
                " immediately without a unit; otherwise check the Units section"
                " of get_full_game_state"
            )
        )

    async def patronize_great_person(
        self, individual_id: int, yield_type: str = "YIELD_GOLD"
    ) -> str:
        return await self._run_with_new_units_report(
            lua = lq.build_patronize_great_person(individual_id, yield_type),
            what = "Great person",
            none_text = (
                "New unit: none appeared yet — some Great People take effect"
                " immediately without a unit; otherwise check the Units section"
                " of get_full_game_state"
            )
        )

    async def reject_great_person(self, individual_id: int) -> str:
        lua = lq.build_reject_great_person(individual_id)
        lines = await self.conn.execute_write(lua)
        return lines[0] if lines else "No response"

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

    async def set_city_focus(self, city_id: int, focus: str) -> str:
        lua = lq.build_set_yield_focus(city_id, focus)
        lines = await self.conn.execute_write(lua)
        return _action_result(lines)

    # ------------------------------------------------------------------
    # Snapshot-diff for turn event detection
    # ------------------------------------------------------------------

    async def _take_snapshot(
        self, overview: lq.GameOverview | None = None
    ) -> lq.TurnSnapshot:
        """Capture current game state for diffing."""
        if overview is None:
            ov_lines = await self.conn.execute_write(lq.build_overview_query())
            overview = lq.parse_overview_response(ov_lines)

        unit_lines = await self.conn.execute_write(lq.build_units_query())
        units = lq.parse_units_response(unit_lines)

        city_lines = await self.conn.execute_write(
            load_lua_template("cities_snapshot.lua").replace(
                "__MCP_SENTINEL_TAG__", lq.SENTINEL
            )
        )
        cities = lq.parse_city_snapshot_response(city_lines)

        try:
            stk_lines = await self.conn.execute_write(lq.build_stockpile_query())
            stockpiles = lq.parse_stockpile_response(stk_lines)
        except Exception:
            log.debug("Stockpile query failed", exc_info=True)
            stockpiles = []

        return lq.TurnSnapshot(
            turn=overview.turn,
            units={u.unit_id: u for u in units},
            cities={c.city_id: c for c in cities},
            current_research=overview.current_research,
            current_civic=overview.current_civic,
            stockpiles=stockpiles,
        )

    @staticmethod
    def _diff_snapshots(
        before: lq.TurnSnapshot, after: lq.TurnSnapshot
    ) -> list[lq.TurnEvent]:
        """Compare two snapshots and generate events."""
        events: list[lq.TurnEvent] = []

        # --- Unit events ---
        for uid, ub in before.units.items():
            if uid not in after.units:
                events.append(
                    lq.TurnEvent(
                        priority=1,
                        category="unit",
                        message=f"Your {ub.name} ({ub.unit_type}) was killed! Last seen at ({ub.x},{ub.y}).",
                    )
                )
            else:
                ua = after.units[uid]
                dmg = ub.health - ua.health
                if dmg > 0:
                    events.append(
                        lq.TurnEvent(
                            priority=2,
                            category="unit",
                            message=f"Your {ua.name} ({ua.unit_type}) took {dmg} damage! HP: {ua.health}/{ua.max_health} at ({ua.x},{ua.y}).",
                        )
                    )
                elif dmg < 0:
                    events.append(
                        lq.TurnEvent(
                            priority=3,
                            category="unit",
                            message=f"Your {ua.name} ({ua.unit_type}) healed {-dmg} HP. HP: {ua.health}/{ua.max_health}.",
                        )
                    )

        for uid, ua in after.units.items():
            if uid not in before.units:
                events.append(
                    lq.TurnEvent(
                        priority=3,
                        category="unit",
                        message=f"New unit: {ua.name} ({ua.unit_type}) at ({ua.x},{ua.y}).",
                    )
                )

        # --- City events ---
        for cid, cb in before.cities.items():
            if cid not in after.cities:
                events.append(
                    lq.TurnEvent(
                        priority=1,
                        category="city",
                        message=f"City {cb.name} was lost!",
                    )
                )
            else:
                ca = after.cities[cid]
                if ca.population > cb.population:
                    events.append(
                        lq.TurnEvent(
                            priority=3,
                            category="city",
                            message=f"{ca.name} grew to population {ca.population}.",
                        )
                    )
                if (
                    cb.currently_building != "nothing"
                    and ca.currently_building != cb.currently_building
                ):
                    events.append(
                        lq.TurnEvent(
                            priority=2,
                            category="city",
                            message=f"{ca.name} finished building {cb.currently_building}. Now: {ca.currently_building}.",
                        )
                    )

        for cid, ca in after.cities.items():
            if cid not in before.cities:
                events.append(
                    lq.TurnEvent(
                        priority=2,
                        category="city",
                        message=f"New city founded: {ca.name}!",
                    )
                )

        # --- Research/civic events ---
        if (
            before.current_research != "None"
            and after.current_research != before.current_research
        ):
            events.append(
                lq.TurnEvent(
                    priority=2,
                    category="research",
                    message=f"Research complete: {before.current_research}! Now: {after.current_research}.",
                )
            )

        if (
            before.current_civic != "None"
            and after.current_civic != before.current_civic
        ):
            events.append(
                lq.TurnEvent(
                    priority=2,
                    category="civic",
                    message=f"Civic complete: {before.current_civic}! Now: {after.current_civic}.",
                )
            )

        # --- Stockpile events ---
        before_stk = {s.name: s for s in before.stockpiles}
        after_stk = {s.name: s for s in after.stockpiles}
        for name, sa in after_stk.items():
            sb = before_stk.get(name)
            if sb and sb.amount > 0 and sa.amount == 0:
                net = sa.per_turn - sa.demand + sa.imported
                events.append(
                    lq.TurnEvent(
                        priority=2,
                        category="resources",
                        message=f"DEPLETED: {name} stockpile hit 0 ({net:+d}/t) — units requiring {name} may be disbanded.",
                    )
                )

        events.sort(key=lambda e: e.priority)
        return events

    @staticmethod
    def _build_turn_report(
        turn_before: int,
        turn_after: int,
        events: list[lq.TurnEvent],
        stockpiles: list[lq.ResourceStockpile] | None = None,
        score: int | None = None,
    ) -> str:
        """Format turn events and notifications into a scannable report."""
        header = f"Turn {turn_before} -> {turn_after}"
        if score is not None:
            header += f" | Score: {score}"
        lines = [header]

        if stockpiles:
            visible = [
                s for s in stockpiles if s.amount > 0 or s.per_turn > 0 or s.demand > 0
            ]
            if visible:
                parts = []
                for s in visible:
                    net = s.per_turn - s.demand + s.imported
                    parts.append(f"{s.name} {s.amount}/{s.cap} ({net:+d}/t)")
                lines.append(f"Resources: {', '.join(parts)}")

        if events:
            lines.append("")
            lines.append("== Events ==")
            icons = {1: "!!!", 2: ">>", 3: "--"}
            for e in events:
                icon = icons.get(e.priority, "--")
                lines.append(f"  {icon} {e.message}")

        return "\n".join(lines)

    # ------------------------------------------------------------------
    # Turn management
    # ------------------------------------------------------------------

    async def end_turn(self, seat=None, force: bool = False) -> str:
        """End the turn with snapshot-diff event detection.

        ``seat`` is supplied in human-vs-agent handoff mode so end-of-turn is
        detected by handing off the local-player slot rather than by the game
        turn incrementing (which only happens once the whole round completes).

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

    async def list_saves(self) -> str:
        """List available save files."""
        from civ_mcp.game_lifecycle import list_saves

        return await list_saves(self.conn)

    async def load_save(self, save_index: int) -> str:
        """Load a save file by index."""
        import time
        from civ_mcp.game_lifecycle import load_save

        result = await load_save(self.conn, save_index)
        if not result.startswith(("Error", "ERR", "FAILED")):
            self._record_save_load(f"index:{save_index}")
        return result

    async def load_game_save(self, save_name: str) -> str:
        """Load a save file by name (no list_saves prerequisite)."""
        from civ_mcp.game_lifecycle import load_game_save

        result = await load_game_save(self.conn, save_name)
        if not result.startswith(("Error", "ERR", "FAILED")):
            self._record_save_load(save_name)
        return result

    def _record_save_load(self, save_name: str) -> None:
        """Record a successful save load for scumming detection."""
        import time

        ts = time.time()
        turn = self._high_water_turn
        self._save_load_history.append((ts, turn, save_name))
        # Keep bounded
        if len(self._save_load_history) > 50:
            self._save_load_history = self._save_load_history[-50:]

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

        # First run section queries in the old format, that go through the parser/narrator roundabout
        state = await fetch_full_state(self.conn)

        # Foreign units in view, rendered directly by foreign_units.lua
        foreign_lines: list[str] = await self.conn.execute_write(
            lq.build_foreign_units_query()
        )
        for line in foreign_lines:
            if line.startswith("WARN:"):
                log.warning("foreign units query: %s", line)
        text = narrate_full_state(state, foreign_units="\n".join(foreign_lines))

        # Then run queries in the new format that output the correct format directly
        # Append the governors query output. Governors not yet appointed are
        # left out here: they are served by the get_available_governors tool.
        text = text + "\n\n## Governors\n" + await self.get_governors()

        # Append the government/policies query output
        lines: list[str] = await self.conn.execute_write(lq.build_policies_query())
        text = text + "\n\n## Policies\n" + "\n".join(lines)

        # Append the diplomacy query output. Managed ids are baked into the
        # Lua as a lookup table: managed civs are effectively "us", so their
        # relationship state, modifiers and agendas are hidden.
        managed_lua = "{" + ",".join(f"[{pid}]=true" for pid in managed_ids) + "}"
        lines: list[str] = await self.conn.execute_write(
            load_lua_template("diplomacy.lua")
            .replace("__MCP_MANAGED_IDS_TAG__", managed_lua)
            .replace("__MCP_SENTINEL_TAG__", lq.SENTINEL)
        )
        text = text + "\n\n## Known Civilizations\n" + "\n".join(lines)

        # Append the tech/civics query output
        lines: list[str] = await self.conn.execute_write(
            load_lua_template("tech_civics.lua").replace(
                "__MCP_SENTINEL_TAG__", lq.SENTINEL
            )
        )
        text = text + "\n\n## Research & Civics\n" + "\n".join(lines)

        # Append the map query output
        lines: list[str] = await self.conn.execute_write(lq.build_map_query())
        text = text + """

## Map
The map consists of hexagonal tiles so each tile has six neighbours.
If the tile is a valid settle location it is marked [VSL].
Note: neighbours with "RC" have a river crossing.
Note: neighbours with "cliffs" have a cliff crossing, which is impassable.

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
        text = text + "\n\n## Cities\n" + "\n".join(lines)

        # Append diary plans (long-term + next-turn) from the JSONL file
        try:
            civ_type, seed = await self.get_game_identity()
            path = _diary_path(civ_type, seed)
            plans = _get_current_plans(path)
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


def _format_move_visibility(
    new_tiles: list[tuple[int, int]],
    unit_tiles: list[tuple[int, int]],
    described: dict[tuple[int, int], str],
) -> str:
    """Text appended to a move result for what the move made visible.

    *new_tiles* were revealed for the first time; *unit_tiles* were already
    explored but just came into view with a foreign unit on them.
    *described* maps a tile to its map-dump line (already indented). A tile
    with no description (the describing query ran a frame early, or failed)
    is still listed by coordinate so the count stays truthful.
    """

    def block(header: str, tiles: list[tuple[int, int]]) -> str:
        if not tiles:
            return ""
        lines = [header]
        for xy in tiles:
            lines.append(described.get(xy, f"  ({xy[0]},{xy[1]}): (no detail)"))
        return "\n" + "\n".join(lines)

    return block(
        f"Revealed {len(new_tiles)} new tile(s):", new_tiles
    ) + block("Foreign units now in view:", unit_tiles)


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


def _format_attack_followup(lines: list[str], attacker_owner: int = 0) -> str:
    """Format the GameCore follow-up read after an attack.

    Filters out units belonging to ``attacker_owner`` so that after a melee
    kill (where the attacker moves onto the target tile) we don't misreport
    our own unit's HP as the defender's.

    Also includes city wall/garrison HP when attacking a walled city.
    """
    parts = []
    for line in lines:
        if line.startswith("UNIT|"):
            fields = line.split("|")
            if len(fields) >= 4:
                # fields: UNIT|TYPE|hp/max|owner:N
                owner_str = fields[3]  # "owner:N"
                try:
                    owner_id = int(owner_str.split(":")[1])
                except (IndexError, ValueError):
                    owner_id = -1
                label = "(yours) " if owner_id == attacker_owner else ""
                parts.append(f"{label}{fields[1]} {fields[2]}")
            elif len(fields) >= 3:
                parts.append(f"{fields[1]} {fields[2]}")
    if not parts:
        return "Target eliminated"
    return ", ".join(parts)


def _extract_pre_hp(result: str) -> int | None:
    """Extract pre-attack enemy HP from the attack result line (``pre_hp:N/``)."""
    import re

    m = re.search(r"pre_hp:(\d+)/", result)
    if m:
        return int(m.group(1))
    return None


def _extract_attacker_pre_hp(result: str) -> int | None:
    """Extract pre-attack attacker HP from the ``your HP:N`` field."""
    import re

    m = re.search(r"your HP:(\d+)", result)
    if m:
        return int(m.group(1))
    return None


def _extract_captured_type(result: str) -> str:
    """Extract the captured civilian's unit type from a CAPTURE result.

    The Lua line is ``CAPTURE|unit:UNIT_SETTLER at (x,y)``; the type is the
    ownership key checked against the GameCore OURS| lines.
    """
    import re

    m = re.search(r"unit:([A-Za-z0-9_]+)", result)
    return m.group(1) if m else ""


def _format_attack_outcome(
    outcome: lq.AttackOutcome | None,
    pre_enemy_hp: int | None,
    pre_att_hp: int | None,
) -> str:
    """Build the human-readable post-combat line from a GameCore outcome read."""
    if outcome is None:
        return "outcome unavailable (GameCore read failed)"
    parts: list[str] = []
    if not outcome.enemy_present:
        if outcome.enemy_type == "CAPTURED_CITY":
            parts.append("city CAPTURED — it is yours")
        elif pre_enemy_hp is not None:
            parts.append(f"enemy HP: {pre_enemy_hp} -> KILLED")
        else:
            parts.append("enemy KILLED")
    else:
        if pre_enemy_hp is not None:
            parts.append(
                f"enemy HP: {pre_enemy_hp} -> {outcome.enemy_hp}/{outcome.enemy_max}"
            )
        else:
            parts.append(f"enemy HP: {outcome.enemy_hp}/{outcome.enemy_max}")
    if outcome.attacker_hp >= 0:
        if pre_att_hp is not None:
            parts.append(f"your HP: {pre_att_hp} -> {outcome.attacker_hp}")
        else:
            parts.append(f"your HP: {outcome.attacker_hp}/{outcome.attacker_max}")
    return " | ".join(parts)


def _extract_post_hp(followup_lines: list[str], attacker_owner: int = 0) -> int | None:
    """Extract post-combat *enemy* HP from followup query lines.

    Followup format: UNIT|UNIT_TYPE|hp/max|owner:N
    Skips units belonging to ``attacker_owner`` (after melee kill, attacker
    occupies the target tile and would otherwise be misread as defender).
    Returns HP of first enemy unit found (None if eliminated).
    """
    for line in followup_lines:
        if line.startswith("UNIT|"):
            parts = line.split("|")
            if len(parts) >= 4:
                try:
                    owner_id = int(parts[3].split(":")[1])
                except (IndexError, ValueError):
                    owner_id = -1
                if owner_id == attacker_owner:
                    continue  # our unit, not the target
            if len(parts) >= 3:
                hp_part = parts[2].split("/")[0]
                try:
                    return int(hp_part)
                except ValueError:
                    pass
    return None
