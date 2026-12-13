"""Units domain — Lua builders and parsers."""

from __future__ import annotations
import logging
from dataclasses import dataclass, field

from civ_mcp.lua._helpers import (
    _LUA_OCCUPANCY_CLASS,
    _LUA_RES_VISIBLE,
    SENTINEL,
    _lua_get_unit_gamecore,
    load_lua_template,
    lua_attack_rules,
    lua_quote,
)
from civ_mcp.lua.models import (
    AttackOutcome,
    AttackTarget,
    BuilderInfo,
    BuilderTask,
    CombatEstimate,
    PromotionOption,
    ThreatInfo,
    UnitActionInfo,
    UnitInfo,
)

log = logging.getLogger(__name__)

def build_units_query(only_unit_ids: list[int] | None = None) -> str:
    """InGame context: lists all units with upgrade and builder improvement info.

    ``only_unit_ids`` limits the reply to those units (used to describe a
    unit an action just created without scanning every unit); None lists
    all of them. With a filter, formation links are only reported between
    units in the filter.

    The Lua lives in ``units.lua`` (loaded via ``load_lua_template``) and emits
    pipe-delimited lines for :func:`parse_units_response` — not narrated prose
    — because the structured :class:`UnitInfo` is consumed by the turn-snapshot
    functions in ``game_state.py``. Attack targets follow the shared attack
    rules (``attack_rules.lua``, also used by ``attack_unit.lua``): only tiles
    and units in view, classified by effective occupancy class, and gated by
    the engine's own ``CanStartOperation`` (the same op the UI's move chain
    uses; units with ranged or bombard strength fire with RANGE_ATTACK):
    military targets carry an engine damage estimate
    (``CombatManager.SimulateAttackInto`` — the UI combat preview call),
    unescorted civilians are listed as melee capture targets, and religious
    targets appear only for religious attackers — theological combat needs no
    war, only apostles/inquisitors may initiate it, and the target must
    resolve as ``CombatTypes.RELIGIOUS`` in the simulation.

    Available actions are emitted as ``UACTION|unit_id|action_id|category|
    needs|disabled|detail[|reasons]`` lines, mirroring the UI's
    UnitPanel.GetUnitActionsTable: the loose check lists every action the
    unit could ever perform, the strict check marks it disabled with the
    engine's failure reasons (the greyed-button tooltip) when it can't be
    done yet — so conditional possibilities and their prerequisites are
    visible to the agent (see the template's header for exceptions and the
    deny-list of actions owned by dedicated commands). Parsed into
    :attr:`UnitInfo.available_actions`.
    """
    if only_unit_ids is None:
        id_filter = "nil"
    else:
        id_filter = "{" + ",".join(f"[{int(i)}]=true" for i in only_unit_ids) + "}"
    return (
        load_lua_template("units.lua")
        .replace("__LUA_ATTACK_RULES__", lua_attack_rules())
        .replace("__ONLY_UNIT_IDS__", id_filter)
        .replace("__MCP_SENTINEL_TAG__", SENTINEL)
    )


def build_foreign_units_query() -> str:
    """InGame context: every foreign unit currently in view, as text.

    The Lua lives in ``foreign_units.lua`` (loaded via ``load_lua_template``)
    and prints the lines of the "Foreign Units" section of the full game
    state directly: one header per owner with its relation to us, then one
    line per visible unit (all unit kinds, nearest to our cities first).
    """
    return load_lua_template("foreign_units.lua").replace(
        "__MCP_SENTINEL_TAG__", SENTINEL
    )


def build_unit_action(
    unit_id: int,
    unit_action: str,
    target_x: int | None = None,
    target_y: int | None = None,
    target_unit_id: int | None = None,
    improvement: str | None = None,
    promotion_type: str | None = None,
    wmd_type: str | None = None,
) -> str:
    """InGame context: execute any unit command/operation by DB action id.

    The Lua lives in ``unit_action.lua`` (loaded via ``load_lua_template``)
    and mirrors the game UI's generic execution path
    (UnitPanel.OnUnitActionClicked -> ``UnitManager.RequestCommand`` /
    ``RequestOperation``). ``unit_action`` is a full DB id of the kind shown
    in the unit's ``unit_action`` list in game state, e.g.
    ``"UNITCOMMAND_CONDEMN_HERETIC"`` or ``"UNITCOMMAND_PLUNDER_TRADE_ROUTE"``.

    Optional params supply the action's target (see the template's header
    for the per-kind parameter keys):

    * ``target_x``/``target_y`` — target plot (both or neither). Spy
      operations route these through PARAM_X0/PARAM_Y0 internally.
    * ``target_unit_id`` — partner unit (ENTER_FORMATION, FORM_CORPS,
      FORM_ARMY).
    * ``improvement`` — IMPROVEMENT_* type (BUILD_IMPROVEMENT); always
      applied to the unit's own tile.
    * ``promotion_type`` — PROMOTION_* (PROMOTE); validated against the
      unit's takeable list before requesting.
    * ``wmd_type`` — WMD_* type (WMD_STRIKE); requires target_x/target_y.

    Actions owned by dedicated commands (MOVE_TO, RANGE_ATTACK,
    AIR_ATTACK, FOUND_CITY, FOUND_RELIGION, EVANGELIZE_BELIEF,
    MAKE_TRADE_ROUTE, SKIP_TURN, NAME_UNIT) are refused by the template.
    """
    if (target_x is None) != (target_y is None):
        raise ValueError("target_x and target_y must be given together")
    if wmd_type is not None and (target_x is None or target_y is None):
        raise ValueError("wmd_type requires target_x and target_y")
    # Target exclusivity: plot coords, improvement (always the unit's own
    # tile), and partner unit are three "what am I targeting" dimensions that
    # never combine for any action — and unit_action.lua's improvement branch
    # overwrites PARAM_X/PARAM_Y with the unit's position, so a combined call
    # would silently change meaning. Typed params (promotion, wmd) only pair
    # with their own action's target shape.
    if (
        sum(
            (
                target_x is not None,
                improvement is not None,
                target_unit_id is not None,
            )
        )
        > 1
    ):
        raise ValueError(
            "target_x/y, improvement, and target_unit_id are mutually exclusive"
        )
    if promotion_type is not None and (
        target_x is not None
        or improvement is not None
        or target_unit_id is not None
        or wmd_type is not None
    ):
        raise ValueError("promotion_type cannot be combined with other params")
    if wmd_type is not None and (
        improvement is not None or target_unit_id is not None
    ):
        raise ValueError("wmd_type combines only with target_x/target_y")
    return (
        load_lua_template("unit_action.lua")
        .replace("__UNIT_ID__", str(unit_id))
        .replace("__ACTION_ID__", lua_quote(unit_action))
        .replace(
            "__HAS_PLOT__", "true" if target_x is not None else "false"
        )
        .replace("__P_X__", str(target_x if target_x is not None else 0))
        .replace("__P_Y__", str(target_y if target_y is not None else 0))
        .replace(
            "__HAS_TARGET_UNIT__",
            "true" if target_unit_id is not None else "false",
        )
        .replace(
            "__TARGET_UNIT_ID__",
            str(target_unit_id if target_unit_id is not None else -1),
        )
        .replace(
            "__HAS_IMPROVEMENT__", "true" if improvement else "false"
        )
        .replace("__IMPROVEMENT__", lua_quote(improvement or ""))
        .replace(
            "__HAS_PROMOTION__", "true" if promotion_type else "false"
        )
        .replace("__PROMOTION_TYPE__", lua_quote(promotion_type or ""))
        .replace("__HAS_WMD__", "true" if wmd_type else "false")
        .replace("__WMD_TYPE__", lua_quote(wmd_type or ""))
        .replace("__MCP_SENTINEL_TAG__", SENTINEL)
    )



def build_move_unit(unit_id: int, target_x: int, target_y: int) -> str:
    """InGame context: move a unit to a tile, mirroring the UI's move pipeline.

    The Lua lives in ``build_move_unit.lua`` (loaded via ``load_lua_template``)
    and ports Civ6Common.RequestMoveOperation — the code behind a human
    click/drag move:

    * ``PARAM_MODIFIERS = ATTACK + MOVE_IGNORE_UNEXPLORED_DESTINATION`` is
      always set. The UI never issues ``MOVE_TO`` with a bare ``{X, Y}``
      table, and a bare-params ``CanStartOperation(MOVE_TO)`` immediately
      before an equally bare ``RequestOperation`` left the engine rejecting
      the op while still charging movement (devlog game_004 signature).
    * Swapping places with another owned unit is the dedicated
      ``SWAP_UNITS`` operation, attempted when the destination's occupant
      blocks the mover — the engine is the authority on the other unit's
      movement.
    * Stacking rule (no engine query exists; the UI never checks): the
      effective occupancy class is ``RELIGIOUS`` for religious units
      (``ReligiousStrength > 0`` — same test the game's UI uses), otherwise
      the ``FormationClass``; an occupant blocks the mover iff effective
      classes match. Religious units co-locate with civilians and military
      but conflict with each other (religious behavior unverified — flagged
      in the template for live confirmation).
    * ``MOVE_TO`` itself is fire-and-forget like the UI; move_unit's GameCore
      position readback verifies (a rejected request charges no movement,
      verified live).
    """
    return (
        load_lua_template("build_move_unit.lua")
        .replace("__LUA_OCCUPANCY_CLASS__", _LUA_OCCUPANCY_CLASS)
        .replace("__UNIT_ID__", str(unit_id))
        .replace("__TARGET_X__", str(target_x))
        .replace("__TARGET_Y__", str(target_y))
        .replace("__MCP_SENTINEL_TAG__", SENTINEL)
    )


def build_unit_position_query(
    unit_id: int,
    move_target_x: int | None = None,
    move_target_y: int | None = None,
) -> str:
    """GameCore: read a unit's current position and movement points left
    (``POS|x|y|moves``).

    When *move_target_x/y* are provided, also diagnoses why a blocked move
    failed (water, mountain, foreign border) so the caller doesn't need a
    second round-trip.
    """
    diag_block = ""
    if move_target_x is not None and move_target_y is not None:
        diag_block = f"""
-- Diagnose blocked move target
pcall(function()
    local plot = Map.GetPlot({move_target_x}, {move_target_y})
    if not plot then print("DIAG|UNKNOWN|tile does not exist"); return end
    if plot:IsWater() then
        local hasShip = false
        pcall(function()
            local tech = GameInfo.Technologies["TECH_SHIPBUILDING"]
            if tech then hasShip = Players[me]:GetTechs():HasTech(tech.Index) end
        end)
        if hasShip then print("DIAG|WATER_OK|water tile (can embark)")
        else print("DIAG|WATER|water tile - land units need Shipbuilding tech to embark") end
    elseif plot:IsMountain() then
        print("DIAG|MOUNTAIN|impassable mountain")
    elseif plot:IsImpassable() then
        print("DIAG|IMPASSABLE|impassable terrain (ice or natural wonder)")
    else
        local owner = plot:GetOwner()
        if owner >= 0 and owner ~= me then
            local atWar = false
            pcall(function() atWar = Players[me]:GetDiplomacy():IsAtWarWith(owner) end)
            if atWar then
                print("DIAG|UNKNOWN|tile is enemy territory but movement still blocked - check path")
            else
                local civName = "player " .. owner
                pcall(function()
                    local cfg = PlayerConfigurations[owner]
                    civName = cfg and Locale.Lookup(cfg:GetCivilizationShortDescription()) or civName
                end)
                local isMajor = true
                pcall(function() isMajor = Players[owner]:IsMajor() end)
                if isMajor then
                    print("DIAG|BORDER|foreign territory (" .. civName .. ") - need Open Borders via propose_trade")
                else
                    print("DIAG|BORDER_CS|city-state territory (" .. civName .. ") - need suzerainty or Open Borders")
                end
            end
        else
            print("DIAG|UNKNOWN|tile appears passable - path may be blocked by intermediate tiles")
        end
    end
end)
"""
    return f"""
local me = Game.GetLocalPlayer()
local u = Players[me]:GetUnits():FindID({unit_id})
if u and u:GetID() == {unit_id} then
    -- 4th field: movement points left, "?" plus the error if the read fails
    local okMv, mv = pcall(function() return u:GetMovesRemaining() end)
    local mvField = okMv and tostring(mv) or ("?|" .. tostring(mv):gsub("|", "/"))
    print("POS|" .. u:GetX() .. "|" .. u:GetY() .. "|" .. mvField)
else print("POS|GONE") end
{diag_block}print("{SENTINEL}")
"""


def build_attack_unit(unit_id: int, target_x: int, target_y: int) -> str:
    """InGame context: attack the hostile unit on a tile, or capture an
    unescorted civilian there.

    The Lua lives in ``attack_unit.lua`` (loaded via ``load_lua_template``)
    and uses the shared attack rules (``attack_rules.lua``, see
    ``lua_attack_rules``) that the game-state listing (``units.lua``) presents
    attack options by:

    * only a tile in view, and units on it the player can see, can be
      targeted (``ERR:NOT_VISIBLE`` otherwise);
    * hostility = barbarian/free-city owner (>= 62), at war, or religious
      attacker vs religious target — theological combat needs no war (the
      old inline builder wrongly required war for every attack);
    * occupancy-class tile classification: combat targets the military
      defender; an adjacent melee-capable attacker captures an unescorted
      civilian (a move onto the tile, no damage), or displaces one that
      retreats to its owner's nearest city instead (great people and the
      other ``CanRetreatWhenCaptured`` units); religious attackers engage
      only the religious unit — military units cannot attack religious units
      (that path is UNITCOMMAND_CONDEMN_HERETIC or theological combat);
    * operation routing mirrors the UI (Civ6Common.RequestMoveOperation):
      DOMAIN_AIR -> AIR_ATTACK, ranged or bombard fire (so siege units too)
      at any distance in range — adjacent included — -> RANGE_ATTACK, everything
      else (melee, capture, theological — no dedicated theological
      operation exists) -> MOVE_TO attack-move, each gated by the engine's
      CanStartOperation with the target params.

    Emits ``OK:RANGE_ATTACK`` / ``OK:AIR_ATTACK`` / ``OK:MELEE_ATTACK`` /
    ``OK:THEOLOGICAL_ATTACK`` / ``OK:CAPTURE`` / ``OK:DISPLACE`` (the ``pre_hp:``/``your HP:``
    fields feed game_state.attack_unit's post-combat GameCore poll; for a
    defensible-district target ``pre_hp`` is the defense layer that takes
    damage — walls first, else district HP) or ``ERR:*`` with a specific
    reason. Whether a strike landed is not provable in Lua state; the
    GameCore poll gives the concrete outcome (combat HP deltas, district
    defense HP, the ownership change of a capture, or the attacker standing
    on the tile after a displacement).
    """
    return (
        load_lua_template("attack_unit.lua")
        .replace("__LUA_ATTACK_RULES__", lua_attack_rules())
        .replace("__UNIT_ID__", str(unit_id))
        .replace("__TARGET_X__", str(target_x))
        .replace("__TARGET_Y__", str(target_y))
        .replace("__MCP_SENTINEL_TAG__", SENTINEL)
    )


def build_attack_outcome_query(
    attacker_unit_id: int | None,
    target_x: int,
    target_y: int,
    target_class: str = "MILITARY",
) -> str:
    """GameCore context: read true post-combat state after an attack.

    ``attacker_unit_id`` is None when the attacker is not a unit (a city or
    district strike): the attacker fields of the reply are then -1.

    The Lua lives in ``attack_outcome_query.lua`` (loaded via
    ``load_lua_template``). InGame state does not reflect post-combat HP
    within the same turn, but GameCore (authoritative sim state) does. Reads
    the attacker's real HP and the enemy at the target tile; a defensible
    district outranks units on its tile, and its defense layer (walls first,
    else district HP) becomes the enemy stats — matching the pre_hp the
    attack Lua reports for district targets. Otherwise the enemy is the unit
    of the occupancy class the attack engaged, given by ``target_class``:
    ``MILITARY`` (the defender — never a civilian, support or religious unit
    stacked with it), ``RELIGIOUS`` (theological combat) or ``SUPPORT`` (a
    lone support unit, tagged ``target_class:SUPPORT`` by the attack Lua).

    Emits ``OUTCOME|att_hp:N|att_max:N|att_pos:X,Y|att_dist:N|enemy:TYPE|
    enemy_hp:N|enemy_max:N`` (``att_pos``/``att_dist``: the attacker's real
    position and distance to the target — the attack Lua cannot read them,
    the position is stale in InGame right after an attack-move order),
    ``...|enemy:CAPTURED_CITY`` after a city capture, ``...|enemy:KILLED``
    when no enemy remains, or ``ERR:DISTRICT_LOOKUP|reason`` when the
    district defense read fails. (Civilian-capture verification lives in
    build_capture_outcome_query instead — ownership, not damage.)
    """
    if target_class not in ("MILITARY", "RELIGIOUS", "SUPPORT"):
        raise ValueError(f"Unknown target_class: {target_class!r}")
    return (
        load_lua_template("attack_outcome_query.lua")
        .replace("__LUA_OCCUPANCY_CLASS__", _LUA_OCCUPANCY_CLASS)
        .replace(
            "__ATTACKER_UNIT_ID__",
            "nil" if attacker_unit_id is None else str(int(attacker_unit_id)),
        )
        .replace("__TARGET_X__", str(target_x))
        .replace("__TARGET_Y__", str(target_y))
        .replace("__TARGET_CLASS__", target_class)
        .replace("__MCP_SENTINEL_TAG__", SENTINEL)
    )


def build_capture_outcome_query(target_x: int, target_y: int) -> str:
    """GameCore context: list local-player units on a tile (capture check).

    A civilian capture lands no damage, so it is verified by ownership: the
    captured unit joins the local player and shows up here together with the
    capturing unit. Emits one ``OURS|TYPE`` line per local-player unit at
    the tile.

    The Lua lives in ``capture_outcome_query.lua`` (loaded via
    ``load_lua_template``) and reads the units straight from the tile.
    """
    return (
        load_lua_template("capture_outcome_query.lua")
        .replace("__TARGET_X__", str(target_x))
        .replace("__TARGET_Y__", str(target_y))
        .replace("__MCP_SENTINEL_TAG__", SENTINEL)
    )


def parse_attack_outcome(lines: list[str]) -> AttackOutcome | None:
    """Parse OUTCOME| line from build_attack_outcome_query."""
    outcome: AttackOutcome | None = None
    for line in lines:
        if line.startswith("OUTCOME|"):
            # OUTCOME|att_hp:N|att_max:N|enemy:TYPE|enemy_hp:N|enemy_max:N
            # OUTCOME|att_hp:N|att_max:N|enemy:KILLED
            # OUTCOME|att_hp:N|att_max:N|enemy:CAPTURED_CITY
            parts = line.split("|")
            fields: dict[str, str] = {}
            for p in parts[1:]:
                if ":" in p:
                    k, _, v = p.partition(":")
                    fields[k] = v
            att_hp = int(fields.get("att_hp", "-1") or "-1")
            att_max = int(fields.get("att_max", "-1") or "-1")
            enemy = fields.get("enemy", "KILLED")
            # att_pos:X,Y / att_dist:N — absent in older lines, -1 = unknown
            att_x, att_y = -1, -1
            pos_x, sep, pos_y = fields.get("att_pos", "").partition(",")
            if sep:
                try:
                    att_x, att_y = int(pos_x), int(pos_y)
                except ValueError:
                    att_x, att_y = -1, -1
            att_dist = int(fields.get("att_dist", "-1") or "-1")
            if enemy == "KILLED" or enemy == "CAPTURED_CITY" or "enemy_hp" not in fields:
                outcome = AttackOutcome(
                    attacker_hp=att_hp,
                    attacker_max=att_max,
                    enemy_present=False,
                    enemy_type=enemy,
                    attacker_x=att_x,
                    attacker_y=att_y,
                    attacker_dist=att_dist,
                )
            else:
                outcome = AttackOutcome(
                    attacker_hp=att_hp,
                    attacker_max=att_max,
                    enemy_present=True,
                    enemy_type=enemy,
                    enemy_hp=int(fields["enemy_hp"] or "0"),
                    enemy_max=int(fields.get("enemy_max", "0") or "0"),
                    attacker_x=att_x,
                    attacker_y=att_y,
                    attacker_dist=att_dist,
                )
        else:
            log.warning("parse_attack_outcome: ignoring unexpected line: %s", line)
    return outcome


def parse_capture_outcome(lines: list[str]) -> list[str]:
    """Parse OURS| lines from build_capture_outcome_query.

    Local-player unit types standing on the tile; a civilian capture is
    verified when the captured unit's type appears among them.
    """
    return [line[5:] for line in lines if line.startswith("OURS|")]


def parse_blocked_diagnostic(lines: list[str]) -> str:
    """Extract human-readable block reason from diagnostic Lua output."""
    for line in lines:
        if line.startswith("DIAG|"):
            parts = line.split("|", 2)
            if len(parts) >= 3:
                return parts[2]
    return "unit did not move — impassable terrain, border, or no path"


def build_threat_scan_query() -> str:
    """GameCore: scan for foreign military units visible to the player.

    Scans all players (not just barbarians) but only reports units on tiles
    the player can currently see (PlayersVisibility:IsVisible). No arbitrary
    distance limits — fog of war is the natural filter.

    Uses GameCore context but filters by fog of war — only reports units
    on tiles the player can currently see (PlayersVisibility:IsVisible).
    Reports owner, HP, combat strength, and distance from nearest friendly position.
    """
    return """
local me = Game.GetLocalPlayer()
local pDiplo = Players[me]:GetDiplomacy()
local pVis = PlayersVisibility[me]
local myPos = {}
for _, c in Players[me]:GetCities():Members() do
    table.insert(myPos, {c:GetX(), c:GetY()})
end
for _, u in Players[me]:GetUnits():Members() do
    local ux, uy = u:GetX(), u:GetY()
    if ux ~= -9999 then table.insert(myPos, {ux, uy}) end
end
local found = false
for pid = 0, 63 do
    if pid ~= me and Players[pid] and Players[pid]:IsAlive() then
        local isMajor = Players[pid]:IsMajor()
        local isBarbarian = (pid == 63)
        -- Skip city-state units unless we're at war with them
        if not isMajor and not isBarbarian and not pDiplo:IsAtWarWith(pid) then
            -- City-state, not at war — not a threat
        else
        local ownerName = "Barbarian"
        if pid ~= 63 then
            local cfg = PlayerConfigurations[pid]
            if cfg then ownerName = Locale.Lookup(cfg:GetCivilizationShortDescription()) end
        end
        for _, bu in Players[pid]:GetUnits():Members() do
            local bx, by = bu:GetX(), bu:GetY()
            if bx ~= -9999 and pVis:IsVisible(bx, by) then
                local uType = bu:GetType()
                if uType then
                    local entry = GameInfo.Units[uType]
                    local bcs = entry and entry.Combat or 0
                    if bcs > 0 or (entry and entry.RangedCombat and entry.RangedCombat > 0) then
                        local minDist = 999
                        for _, pos in ipairs(myPos) do
                            local d = Map.GetPlotDistance(pos[1], pos[2], bx, by)
                            if d < minDist then minDist = d end
                        end
                        local name = entry and entry.UnitType or "UNKNOWN"
                        local hp = bu:GetMaxDamage() - bu:GetDamage()
                        local brs = entry and entry.RangedCombat or 0
                        local isCS = Players[pid]:IsMajor() and "0" or "1"
                        print("THREAT|" .. pid .. "|" .. ownerName:gsub("|","/") .. "|" .. name .. "|" .. bx .. "," .. by .. "|" .. hp .. "/" .. bu:GetMaxDamage() .. "|CS:" .. bcs .. "|RS:" .. brs .. "|dist:" .. minDist .. "|cs:" .. isCS .. "|uid:" .. bu:GetID())
                        found = true
                    end
                end
            end
        end
        end -- close city-state skip if/else
    end -- close if pid alive
end -- close for pid
if not found then print("NO_THREATS") end
print("{SENTINEL}")
""".replace("{SENTINEL}", SENTINEL)


def build_skip_unit(unit_id: int) -> str:
    """Skip a unit's turn (GameCore context — uses FinishMoves)."""
    return f"""
{_lua_get_unit_gamecore(unit_id)}
UnitManager.FinishMoves(unit)
print("OK:SKIPPED")
print("{SENTINEL}")
"""


def build_fortify_remaining_units() -> str:
    """Fortify/heal combat units with remaining moves (InGame context).

    Tries to fortify (or heal if damaged) combat units. Non-combat units
    and units that can't fortify are left for skip_remaining_units to handle.
    """
    return """
local me = Game.GetLocalPlayer()
local fortified = 0
local healed = 0
local healHash = GameInfo.UnitOperations["UNITOPERATION_HEAL"] and GameInfo.UnitOperations["UNITOPERATION_HEAL"].Hash
for _, unit in Players[me]:GetUnits():Members() do
    local x = unit:GetX()
    if x ~= -9999 and unit:GetMovesRemaining() > 0 then
        local info = GameInfo.Units[unit:GetType()]
        local isCombat = info and info.Combat > 0
        if isCombat then
            if unit:GetDamage() > 0 and healHash then
                local ok = pcall(function()
                    if UnitManager.CanStartOperation(unit, healHash, nil, true) then
                        UnitManager.RequestOperation(unit, healHash)
                        healed = healed + 1
                    end
                end)
            else
                local ok = pcall(function()
                    if UnitManager.CanStartOperation(unit, UnitOperationTypes.FORTIFY, nil, true) then
                        UnitManager.RequestOperation(unit, UnitOperationTypes.FORTIFY)
                        fortified = fortified + 1
                    end
                end)
            end
        end
    end
end
print("OK:FORTIFIED|" .. fortified .. " fortified, " .. healed .. " healing")
print("{SENTINEL}")
""".replace("{SENTINEL}", SENTINEL)


def build_skip_remaining_units() -> str:
    """Skip all units with moves remaining (GameCore context — FinishMoves for each)."""
    return """
local me = Game.GetLocalPlayer()
local count = 0
for _, unit in Players[me]:GetUnits():Members() do
    local x = unit:GetX()
    if x ~= -9999 and unit:GetMovesRemaining() > 0 then
        UnitManager.FinishMoves(unit)
        count = count + 1
    end
end
print("OK:SKIPPED|" .. count .. " units")
print("{SENTINEL}")
""".replace("{SENTINEL}", SENTINEL)


def _parse_attack_target(token: str) -> AttackTarget:
    """Parse one target token from the units query into an AttackTarget.

    Formats (most-derived first):
      new:   ``eName@tx,ty~hp:EHP~dd:N~da:N~r:0~kind:K~wd:N~captures:NAME~class:C~as:N~ds:N~ma:mod1,mod2~md:mod3``
             (built by ``attackTargetToken`` in attack_rules.lua: as/ds are
             the attacker's/defender's strength in the fight, ma/md their
             modifier texts, wd the damage to a district's walls; an older
             ``~m:`` carries the modifiers of both sides in one list)
             dd/da are the engine's predicted damage to the defender/attacker
             (from CombatManager.SimulateAttackInto), carried verbatim.
             kind: attack (default) | capture (unescorted civilian — move
             onto the tile; no damage fields) | displace (unescorted
             civilian that retreats to its owner's nearest city instead
             of being captured, e.g. a great person) | theological (religious
             combat; dd/da are theological damage) | district (hostile
             defensible district: eName is the DISTRICT_* type, with
             ``~max:N`` the defense layer's max HP and ``~city:NAME`` the
             owning city). captures names a civilian escorted by the
             defender (melee kill captures it), displaces one that
             retreats instead. class is the target unit's
             promotion class without the PROMOTION_CLASS_ prefix.
      old:   ``eName@tx,ty(EHP hp)``
      legacy:``tx,ty``  (bare — tests only; no estimate)
    """
    # New format: carries the engine's damage estimates after '~'
    if "~" in token:
        head, *rest = token.split("~")
        # head = "eName@tx,ty"
        e_name, _, coord = head.partition("@")
        coords = coord.split(",")
        if len(coords) != 2:
            return AttackTarget(unit_type="", x=0, y=0)
        tx, ty = int(coords[0]), int(coords[1])
        fields: dict[str, str] = {}
        mods: list[str] = []
        att_mods: list[str] = []
        def_mods: list[str] = []
        for part in rest:
            if ":" not in part:
                continue
            k, _, v = part.partition(":")
            if k == "m":
                mods = [m for m in v.split(",") if m]
            elif k == "ma":
                att_mods = [m for m in v.split(",") if m]
            elif k == "md":
                def_mods = [m for m in v.split(",") if m]
            else:
                fields[k] = v
        if att_mods or def_mods:
            mods = att_mods + def_mods

        def _opt_int(key: str) -> int | None:
            raw = fields.get(key, "")
            if not raw:
                return None
            try:
                return int(float(raw))
            except ValueError:
                log.warning("bad %s in attack target %r", key, token)
                return None

        hp = int(fields.get("hp", "0") or "0")
        dmg_def = int(fields.get("dd", "0") or "0")
        dmg_att = int(fields.get("da", "0") or "0")
        is_ranged = fields.get("r", "0") == "1"
        return AttackTarget(
            unit_type=e_name,
            x=tx,
            y=ty,
            hp=hp,
            est_damage_to_defender=dmg_def,
            est_damage_to_attacker=dmg_att,
            is_ranged=is_ranged,
            is_kill=dmg_def >= hp if hp > 0 else False,
            modifiers=mods,
            attacker_modifiers=att_mods,
            defender_modifiers=def_mods,
            attacker_strength=_opt_int("as"),
            defender_strength=_opt_int("ds"),
            wall_damage=_opt_int("wd"),
            kind=fields.get("kind", "attack") or "attack",
            captures=fields.get("captures", "") or "",
            displaces=fields.get("displaces", "") or "",
            hp_max=int(fields.get("max", "0") or "0"),
            city=(fields.get("city", "") or "").strip(),
            promotion_class=fields.get("class", "") or "",
        )
    # Old format: eName@tx,ty(EHP hp)
    if "@" in token:
        e_name, _, coord = token.partition("@")
        # coord like "23,11(53hp)"
        coord = coord.replace("(hp)", "")
        hp = 0
        if "(" in coord:
            coord, _, hp_part = coord.partition("(")
            digits = "".join(c for c in hp_part if c.isdigit())
            if digits:
                hp = int(digits)
        coords = coord.split(",")
        if len(coords) != 2:
            return AttackTarget(unit_type=e_name, x=0, y=0)
        return AttackTarget(unit_type=e_name, x=int(coords[0]), y=int(coords[1]), hp=hp)
    # Legacy bare: tx,ty
    coords = token.split(",")
    if len(coords) == 2:
        try:
            return AttackTarget(unit_type="", x=int(coords[0]), y=int(coords[1]))
        except ValueError:
            pass
    return AttackTarget(unit_type=token, x=0, y=0)


def _parse_promotions(raw: str) -> list[PromotionOption]:
    """Parse a ``TYPE~Name~Description;...`` column of a units.lua line."""
    promotions: list[PromotionOption] = []
    if not raw or raw == "0":
        return promotions
    for token in raw.split(";"):
        if not token:
            continue
        f = token.split("~")
        if len(f) >= 3:
            promotions.append(
                PromotionOption(promotion_type=f[0], name=f[1], description=f[2])
            )
        else:
            log.warning("bad promotion token in units reply: %r", token)
    return promotions


def parse_units_response(lines: list[str]) -> list[UnitInfo]:
    units = []
    # Pass 1: collect FORMATION| and UACTION| lines first (they appear after
    # unit lines in output)
    formations: dict[int, tuple[int, str]] = {}
    actions: dict[int, list[UnitActionInfo]] = {}
    for line in lines:
        if line.startswith("FORMATION|"):
            parts = line.split("|")
            if len(parts) >= 4:
                src_id = int(parts[1])
                tgt_id = int(parts[2])
                tgt_type = parts[3]
                formations[src_id] = (tgt_id, tgt_type)
        elif line.startswith("UACTION|"):
            # UACTION|unit_id|action_id|category|needs|disabled|detail[|reasons]
            parts = line.split("|")
            if len(parts) >= 6:
                try:
                    uid = int(parts[1])
                except ValueError:
                    continue
                actions.setdefault(uid, []).append(
                    UnitActionInfo(
                        action_id=parts[2],
                        category=parts[3],
                        needs=parts[4],
                        disabled=parts[5] == "1",
                        detail=parts[6] if len(parts) > 6 else "",
                        reasons=(
                            [r for r in parts[7].split("; ") if r]
                            if len(parts) > 7 and parts[7]
                            else []
                        ),
                    )
                )
    # Pass 2: parse unit lines with formation lookup
    # Line format: id|name|type|x,y|moves/max|hp/max|cs|rs|charges|targets|promo|canUp|upName|upCost|imps|religion|queuedX,queuedY|levy|religiousStrength|level~xp~xpNext|ownedPromos|activity~fortifyTurns|range|promotionClass|operation|bombard
    for line in lines:
        if line.startswith(("FORMATION|", "UACTION|")):
            continue
        if line.startswith("MCP_TRACE|"):
            # A lookup that failed in units.lua (it says which and why)
            log.warning("units query: %s", line[len("MCP_TRACE|") :])
            continue
        parts = line.split("|")
        if len(parts) < 6:
            continue
        x_str, y_str = parts[3].split(",")
        moves_cur, moves_max = parts[4].split("/")
        hp_cur, hp_max = parts[5].split("/")
        cs = int(parts[6]) if len(parts) > 6 else 0
        rs = int(parts[7]) if len(parts) > 7 else 0
        charges = int(parts[8]) if len(parts) > 8 else 0
        targets_raw = parts[9] if len(parts) > 9 else ""
        targets = (
            [_parse_attack_target(t) for t in targets_raw.split(";") if t]
            if targets_raw
            else []
        )
        available_promotions = _parse_promotions(parts[10] if len(parts) > 10 else "")
        # parts[19]: "level~xp~xpForNextLevel"; parts[20]: promotions the
        # unit already has, in the format of parts[10]
        level = experience = experience_for_next_level = None
        if len(parts) > 19 and parts[19]:
            try:
                level, experience, experience_for_next_level = (
                    int(float(v)) for v in parts[19].split("~")
                )
            except ValueError:
                log.warning("bad experience for unit %s: %r", parts[0], parts[19])
                level = experience = experience_for_next_level = None
        promotions = _parse_promotions(parts[20] if len(parts) > 20 else "")
        can_upgrade = parts[11] == "1" if len(parts) > 11 else False
        upgrade_target = parts[12] if len(parts) > 12 else ""
        # parts[13]: "gold" or "gold~RESOURCE_TYPE~amount"
        upgrade_cost = 0
        upgrade_resource = ""
        upgrade_resource_cost = 0
        if len(parts) > 13 and parts[13]:
            cost_parts = parts[13].split("~")
            try:
                upgrade_cost = int(cost_parts[0])
                if len(cost_parts) >= 3:
                    upgrade_resource_cost = int(cost_parts[2])
                    upgrade_resource = cost_parts[1]
            except ValueError:
                log.warning("bad upgrade cost for unit %s: %r", parts[0], parts[13])
        valid_imps_raw = parts[14] if len(parts) > 14 else ""
        valid_imps = (
            [v for v in valid_imps_raw.split(";") if v] if valid_imps_raw else []
        )
        religion = parts[15] if len(parts) > 15 else ""
        queued_destination: tuple[int, int] | None = None
        if len(parts) > 16 and "," in parts[16]:
            qx, qy = parts[16].split(",")
            queued_destination = (int(qx), int(qy))
        # parts[17]: "<city-state name>~<turns left>" for a levied unit
        levied_from = ""
        levy_turns_left: int | None = None
        if len(parts) > 17 and "~" in parts[17]:
            levied_from, _, turns_raw = parts[17].partition("~")
            try:
                levy_turns_left = int(float(turns_raw))
            except ValueError:
                # units.lua reports a failed levy lookup as "?~<error>"
                log.warning(
                    "levy lookup failed for unit %s: %s", parts[0], turns_raw
                )
                levied_from = ""
        # parts[18]: religious (theological combat) strength, 0 for
        # non-religious units
        religious_strength = 0
        if len(parts) > 18 and parts[18]:
            try:
                religious_strength = int(float(parts[18]))
            except ValueError:
                log.warning(
                    "bad religious strength for unit %s: %r", parts[0], parts[18]
                )
        # parts[21]: "<activity>~<fortify turns>", empty when the lookup
        # failed in Lua (which then printed a trace line)
        activity = ""
        fortify_turns = 0
        if len(parts) > 21 and parts[21]:
            activity, _, fort_raw = parts[21].partition("~")
            try:
                fortify_turns = int(float(fort_raw))
            except ValueError:
                log.warning("bad activity for unit %s: %r", parts[0], parts[21])
        attack_range = 0
        if len(parts) > 22 and parts[22]:
            try:
                attack_range = int(float(parts[22]))
            except ValueError:
                log.warning("bad range for unit %s: %r", parts[0], parts[22])
        promotion_class = parts[23] if len(parts) > 23 else ""
        # parts[24]: the unit's standing operation: an OperationType, "NONE"
        # for none, "?" when units.lua could not read it
        operation: str | None = None
        if len(parts) > 24 and parts[24] and parts[24] != "?":
            operation = "" if parts[24] == "NONE" else parts[24]
        # parts[25]: bombard strength when the unit fires with it (siege
        # units), else 0
        bombard_strength = 0
        if len(parts) > 25 and parts[25]:
            try:
                bombard_strength = int(float(parts[25]))
            except ValueError:
                log.warning("bad bombard strength for unit %s: %r", parts[0], parts[25])
        fm = formations.get(int(parts[0]))
        units.append(
            UnitInfo(
                unit_id=int(parts[0]),
                name=parts[1],
                unit_type=parts[2],
                x=int(x_str),
                y=int(y_str),
                moves_remaining=float(moves_cur),
                max_moves=float(moves_max),
                health=int(hp_cur),
                max_health=int(hp_max),
                combat_strength=cs,
                ranged_strength=rs,
                bombard_strength=bombard_strength,
                religious_strength=religious_strength,
                attack_range=attack_range,
                promotion_class=promotion_class,
                activity=activity,
                operation=operation,
                fortify_turns=fortify_turns,
                build_charges=charges,
                targets=targets,
                available_promotions=available_promotions,
                promotions=promotions,
                level=level,
                experience=experience,
                experience_for_next_level=experience_for_next_level,
                can_upgrade=can_upgrade,
                upgrade_target=upgrade_target,
                upgrade_cost=upgrade_cost,
                upgrade_resource=upgrade_resource,
                upgrade_resource_cost=upgrade_resource_cost,
                valid_improvements=valid_imps,
                available_actions=actions.get(int(parts[0]), []),
                religion=religion,
                queued_destination=queued_destination,
                levied_from=levied_from,
                levy_turns_left=levy_turns_left,
                formation_linked_to=fm[0] if fm else None,
                formation_linked_type=fm[1] if fm else "",
            )
        )
    return units


def parse_threat_scan_response(lines: list[str]) -> list[ThreatInfo]:
    threats: list[ThreatInfo] = []
    for line in lines:
        if not line.startswith("THREAT|"):
            continue
        parts = line.split("|")
        # Format: THREAT|owner_id|owner_name|unit_type|x,y|hp/max|CS:n|RS:n|dist:n|cs:0/1|uid:N
        if len(parts) >= 9:
            x_str, y_str = parts[4].split(",")
            hp_str, max_str = parts[5].split("/")
            cs = int(parts[6].replace("CS:", "")) if parts[6].startswith("CS:") else 0
            rs = int(parts[7].replace("RS:", "")) if parts[7].startswith("RS:") else 0
            dist = (
                int(parts[8].replace("dist:", ""))
                if parts[8].startswith("dist:")
                else 0
            )
            uid = 0
            if len(parts) > 10 and parts[10].startswith("uid:"):
                uid = int(parts[10][4:])
            threats.append(
                ThreatInfo(
                    unit_type=parts[3],
                    x=int(x_str),
                    y=int(y_str),
                    hp=int(hp_str),
                    max_hp=int(max_str),
                    combat_strength=cs,
                    ranged_strength=rs,
                    distance=dist,
                    owner_id=int(parts[1]),
                    owner_name=parts[2],
                    is_city_state=len(parts) > 9
                    and parts[9].startswith("cs:")
                    and parts[9][3:] == "1",
                    unit_id=uid,
                )
            )
        elif len(parts) >= 7:
            # Legacy format fallback: THREAT|unit_type|x,y|hp/max|CS:n|RS:n|dist:n
            x_str, y_str = parts[2].split(",")
            hp_str, max_str = parts[3].split("/")
            cs = int(parts[4].replace("CS:", "")) if parts[4].startswith("CS:") else 0
            rs = int(parts[5].replace("RS:", "")) if parts[5].startswith("RS:") else 0
            dist = (
                int(parts[6].replace("dist:", ""))
                if parts[6].startswith("dist:")
                else 0
            )
            threats.append(
                ThreatInfo(
                    unit_type=parts[1],
                    x=int(x_str),
                    y=int(y_str),
                    hp=int(hp_str),
                    max_hp=int(max_str),
                    combat_strength=cs,
                    ranged_strength=rs,
                    distance=dist,
                )
            )
    return threats


def build_fog_neighbor_query(positions: list[tuple[int, int]]) -> str:
    """GameCore: for each position, report which adjacent tiles are in fog."""
    checks = "\n".join(f"check({x},{y})" for x, y in positions)
    return f"""
local me = Game.GetLocalPlayer()
local pVis = PlayersVisibility[me]
local dirNames = {{"NE","E","SE","SW","W","NW"}}
function check(cx, cy)
    local plot = Map.GetPlot(cx, cy)
    if not plot then return end
    local fog = {{}}
    for i = 0, 5 do
        local adj = Map.GetAdjacentPlot(cx, cy, i)
        if adj and not pVis:IsVisible(adj:GetX(), adj:GetY()) then
            table.insert(fog, dirNames[i+1])
        end
    end
    if #fog > 0 then
        print("FOG|" .. cx .. "," .. cy .. "|" .. table.concat(fog, ","))
    end
end
{checks}
print("{SENTINEL}")
"""


def parse_fog_neighbor_response(
    lines: list[str],
) -> dict[tuple[int, int], list[str]]:
    """Parse FOG|x,y|dir1,dir2,... lines into {(x,y): [directions]}."""
    result: dict[tuple[int, int], list[str]] = {}
    for line in lines:
        if not line.startswith("FOG|"):
            continue
        parts = line.split("|")
        x_str, y_str = parts[1].split(",")
        result[(int(x_str), int(y_str))] = parts[2].split(",")
    return result


def diff_threats(
    before: list[ThreatInfo], after: list[ThreatInfo]
) -> tuple[list[ThreatInfo], list[ThreatInfo], list[ThreatInfo]]:
    """Compare threat snapshots: (disappeared, new, moved).

    Match by (owner_id, unit_id) — the engine's ComponentID pair — when the
    id is available, otherwise by (owner_id, unit_type, x, y). Unit ids are
    only unique per player, so keying by id alone would collide across owners.
    """
    after_by_uid: dict[tuple[int, int], ThreatInfo] = {}
    after_by_key: dict[tuple, ThreatInfo] = {}
    after_matched: set[int] = set()

    for i, t in enumerate(after):
        if t.unit_id:
            after_by_uid[(t.owner_id, t.unit_id)] = t
        after_by_key[(t.owner_id, t.unit_type, t.x, t.y)] = t

    disappeared: list[ThreatInfo] = []
    moved: list[ThreatInfo] = []

    for bt in before:
        at = None
        if bt.unit_id and (bt.owner_id, bt.unit_id) in after_by_uid:
            at = after_by_uid[(bt.owner_id, bt.unit_id)]
        elif (bt.owner_id, bt.unit_type, bt.x, bt.y) in after_by_key:
            at = after_by_key[(bt.owner_id, bt.unit_type, bt.x, bt.y)]

        if at is None:
            disappeared.append(bt)
        else:
            idx = after.index(at)
            after_matched.add(idx)
            if at.x != bt.x or at.y != bt.y:
                moved.append(at)

    new_threats = [t for i, t in enumerate(after) if i not in after_matched]
    return disappeared, new_threats, moved


def build_pathing_estimate_query(unit_id: int, target_x: int, target_y: int) -> str:
    """InGame context: suggested path to destination."""
    return (load_lua_template("pathing_estimate.lua")
    .replace("__MCP_UNIT_ID_TAG__", str(unit_id))
    .replace("__MCP_TARGET_X_TAG__", str(target_x))
    .replace("__MCP_TARGET_Y_TAG__", str(target_y))
    .replace("__MCP_SENTINEL_TAG__", SENTINEL)
    )


def build_combat_estimate_query(unit_id: int, target_x: int, target_y: int) -> str:
    """InGame context: the engine's combat estimate against any visible tile.

    The Lua lives in ``combat_estimate.lua``. It runs the simulation behind
    the attack targets of the Units section (``CombatManager.
    SimulateAttackInto``) for one of our units against a tile of the caller's
    choice, with no range, movement or war gate. It uses the shared attack
    rules (``lua_attack_rules``), so the target and its estimate are the
    token the Units section would list. Prints one ``EST|`` line or one
    ``ERR:`` line; read the reply with :func:`parse_combat_estimate`.
    """
    return (
        load_lua_template("combat_estimate.lua")
        .replace("__LUA_ATTACK_RULES__", lua_attack_rules())
        .replace("__UNIT_ID__", str(int(unit_id)))
        .replace("__TARGET_X__", str(int(target_x)))
        .replace("__TARGET_Y__", str(int(target_y)))
        .replace("__MCP_SENTINEL_TAG__", SENTINEL)
    )


def parse_combat_estimate(lines: list[str], unit_id: int) -> CombatEstimate:
    """Parse the reply of ``build_combat_estimate_query``.

    ``EST|unit type|x,y|hp/max|distance|owner|relation|token`` gives the
    estimate, with the token parsed like a target of the Units section. An
    ``ERR:`` line, a malformed line or an empty reply gives a result with
    ``error`` set. Trace lines (a lookup that failed in the Lua, which says
    which and why) go to the log.
    """
    for line in lines:
        if line.startswith("MCP_TRACE|"):
            log.warning("combat estimate query: %s", line[len("MCP_TRACE|") :])
        elif line.startswith("ERR:"):
            return CombatEstimate(unit_id=unit_id, error=line[len("ERR:") :])
        elif line.startswith("EST|"):
            parts = line.split("|", 7)
            try:
                ax, ay = parts[2].split(",")
                hp, hp_max = parts[3].split("/")
                return CombatEstimate(
                    unit_id=unit_id,
                    attacker_type=parts[1],
                    attacker_x=int(ax),
                    attacker_y=int(ay),
                    attacker_hp=int(float(hp)),
                    attacker_max_hp=int(float(hp_max)),
                    distance=int(float(parts[4])),
                    target_owner=parts[5],
                    relation=parts[6],
                    target=_parse_attack_target(parts[7]),
                )
            except (ValueError, IndexError):
                log.warning("combat estimate query: malformed line: %s", line)
                return CombatEstimate(
                    unit_id=unit_id,
                    error="BAD_REPLY|The game's reply could not be read.",
                )
        else:
            log.warning("combat estimate query: unexpected line: %s", line)
    log.warning("combat estimate query returned no result")
    return CombatEstimate(
        unit_id=unit_id,
        error="NO_REPLY|The game returned nothing for the combat estimate.",
    )

# ── World watch: visibility and unit changes ────────────────────────────


@dataclass
class WorldChanges:
    """What ``world_watch.lua`` found changed since its previous run.

    ``has_baseline`` is False when there was nothing to compare against (the
    first run of a turn); the other fields are then empty. Units map an id
    to ``(unit_type, x, y)``; for a lost unit that is the position the
    baseline had for it.
    """

    has_baseline: bool = False
    new_tiles: list[tuple[int, int]] = field(default_factory=list)
    unit_tiles: list[tuple[int, int]] = field(default_factory=list)
    new_units: dict[int, tuple[str, int, int]] = field(default_factory=dict)
    lost_units: dict[int, tuple[str, int, int]] = field(default_factory=dict)
    # Player ids met since the baseline: civilizations and city-states.
    met_civs: list[int] = field(default_factory=list)
    met_city_states: list[int] = field(default_factory=list)


def build_world_watch_query() -> str:
    """GameCore: what changed since this query last ran, then re-baseline.

    Compares the local player's revealed/visible plots and unit ids with the
    baseline in the persistent ``__civmcp_watch`` global and replaces the
    baseline with the current state (world_watch.lua). Parsed by
    :func:`parse_world_watch`.
    """
    return load_lua_template("world_watch.lua").replace(
        "__MCP_SENTINEL_TAG__", SENTINEL
    )


def parse_world_watch(lines: list[str]) -> WorldChanges:
    """Parse the WATCH_NONE / VIS_* / UNIT_* / MET_NEW lines of the world watch."""

    def coords(data: str) -> list[tuple[int, int]]:
        out: list[tuple[int, int]] = []
        for pair in data.split(";"):
            xy = pair.split(",")
            if len(xy) == 2:
                out.append((int(xy[0]), int(xy[1])))
        return out

    changes = WorldChanges()
    for line in lines:
        if line.startswith("WATCH_NONE"):
            return WorldChanges()
        if line.startswith("VIS_NEW|"):
            changes.has_baseline = True
            changes.new_tiles = coords(line[len("VIS_NEW|") :])
        elif line.startswith("VIS_UNITS|"):
            changes.has_baseline = True
            changes.unit_tiles = coords(line[len("VIS_UNITS|") :])
        elif line.startswith(("UNIT_NEW|", "UNIT_LOST|")):
            parts = line.split("|")
            try:
                unit = (parts[2], int(parts[3]), int(parts[4]))
                target = (
                    changes.new_units if parts[0] == "UNIT_NEW" else changes.lost_units
                )
                target[int(parts[1])] = unit
            except (ValueError, IndexError):
                log.warning("parse_world_watch: malformed line: %s", line)
        elif line.startswith("MET_NEW|"):
            parts = line.split("|")
            try:
                pid, kind = int(parts[1]), parts[2]
            except (ValueError, IndexError):
                log.warning("parse_world_watch: malformed line: %s", line)
                continue
            if kind == "MAJOR":
                changes.met_civs.append(pid)
            elif kind == "MINOR":
                changes.met_city_states.append(pid)
            else:
                log.warning("parse_world_watch: unknown player kind: %s", line)
    changes.met_civs.sort()
    changes.met_city_states.sort()
    return changes


def build_builder_tasks_query() -> str:
    """InGame context: the game's own improvement recommendations, and our builders.

    The Lua lives in ``builder_tasks.lua``. It asks each city's AI for the
    recommendations the game shows as map icons when a builder is selected
    (``GetImprovementRecommendationsForBuilder``, three per city), so the
    tasks respect tech requirements and hidden resources. Emits ``TASK|``
    lines for those and ``BUILDER|`` lines for our builders, parsed by
    :func:`parse_builder_tasks`. Nothing is recommended when we have no
    builder: the engine call needs one.
    """
    return load_lua_template("builder_tasks.lua").replace(
        "__MCP_SENTINEL_TAG__", SENTINEL
    )


def parse_builder_tasks(
    lines: list[str],
) -> tuple[list[BuilderTask], list[BuilderInfo]]:
    """Parse TASK| and BUILDER| lines from build_builder_tasks_query."""
    tasks: list[BuilderTask] = []
    builders: list[BuilderInfo] = []

    for line in lines:
        try:
            if line.startswith("TASK|"):
                # TASK|x,y|message|IMPROVEMENT_TYPE|pillaged|city|builderId|distance
                parts = line.split("|")
                xy = parts[1].split(",") if len(parts) >= 8 else []
                if len(xy) != 2:
                    log.warning("builder tasks query: malformed line: %s", line)
                    continue
                tasks.append(
                    BuilderTask(
                        x=int(xy[0]),
                        y=int(xy[1]),
                        message=parts[2],
                        improvement=parts[3],
                        pillaged=parts[4] == "1",
                        city_name=parts[5],
                        nearest_builder_id=int(parts[6]),
                        distance=int(parts[7]),
                    )
                )
            elif line.startswith("BUILDER|"):
                parts = line.split("|")
                if len(parts) < 5:
                    continue
                xy = parts[2].split(",")
                if len(xy) != 2:
                    continue
                builders.append(
                    BuilderInfo(
                        unit_id=int(parts[1]),
                        x=int(xy[0]),
                        y=int(xy[1]),
                        charges=int(parts[3]),
                        moves=float(parts[4]),
                    )
                )
            elif line.startswith("WARN:"):
                log.warning("builder tasks query: %s", line)
        except (ValueError, IndexError):
            log.warning("builder tasks query: malformed line: %s", line)
            continue

    return tasks, builders
