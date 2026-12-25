-- Attack the hostile unit on a tile (InGame context).
--
-- This file is a TEMPLATE loaded by build_attack_unit() in units.py.
-- Tags substituted before the Lua is sent to the game:
--   __MCP_SENTINEL_TAG__    -> the response sentinel (see _helpers.SENTINEL)
--   LUA_ATTACK_RULES tag    -> the shared attack rules (attack_rules.lua with
--                           the occupancyClass helper, see
--                           _helpers.lua_attack_rules). Not spelled with its
--                           double underscores here: the multi-line snippet
--                           would be substituted into this comment and
--                           break the script.
--   __UNIT_ID__             -> engine unit id (UnitManager.GetUnit key)
--   __TARGET_X__            -> target tile X
--   __TARGET_Y__            -> target tile Y
--   __PRESENT_TARGETS__     -> what really stands on the tile, read from
--                           GameCore just before: a set of "owner:unit id"
--                           keys (see targetGoneError in attack_rules.lua)
--
-- Attack validity follows the shared attack rules, the same ones units.lua
-- (the game-state attack listing, checked against the game's own UI source)
-- presents targets by: attackProfile says how the unit attacks and
-- classifyAttackTile what it engages on the tile.
--
--   * Visibility: only a tile in view, and on it only units the player can
--     see, can be targeted.
--   * Hostility: a foreign unit is hostile iff its owner is a barbarian or
--     free city (owner >= 62), OR the local player is at war with its
--     owner, OR this is a religious attacker and the target is a religious
--     unit. THEOLOGICAL COMBAT NEEDS NO WAR.
--   * Tile classification by effective occupancy class: a tile can hold one
--     military defender plus one civilian (and religious units); combat
--     always targets the military defender. A non-religious attacker
--     engages the defender, or captures an unescorted civilian adjacent to
--     it (a move onto the tile - no damage, requires Combat > 0). A
--     civilian that retreats when captured (GameInfo.Units
--     CanRetreatWhenCaptured: great people, the Archaeologist, ...) is not
--     captured by that move: it goes back to its owner's nearest city and
--     the attacker takes the tile (OK:DISPLACE instead of OK:CAPTURE). A
--     religious attacker engages ONLY the religious unit: military units
--     cannot attack religious units (that interaction is
--     UNITCOMMAND_CONDEMN_HERETIC or theological combat), and religious
--     units cannot attack military/civilian units. A SUPPORT unit
--     (FORMATION_CLASS_SUPPORT) stacks with the defender like a civilian
--     and is the target only when it stands alone - attacking a lone
--     support unit kills it. A hostile DEFENSIBLE DISTRICT (city center,
--     encampment, ... - GameInfo HitPoints > 0) outranks the units on its
--     tile: combat targets the district, its garrisoned units are not
--     separately targetable and take no damage while its defenses stand.
--   * Land and sea, for an attack that moves onto the tile (melee, capture,
--     theological): a naval unit attacks onto land only against a city
--     center; a land unit never attacks onto water, embarked units included
--     (ERR:WRONG_DOMAIN). A unit target must also pass the engine's
--     CanAttackTarget (ERR:NOT_ATTACKABLE). See moveAttackBlock.
--   * Operation routing mirrors the game UI (Civ6Common.RequestMoveOperation
--     and units.lua's listing gate): DOMAIN_AIR -> AIR_ATTACK; a unit that
--     fires (ranged or bombard strength, so siege units too) ->
--     RANGE_ATTACK at ANY distance in range - adjacent included (the UI's
--     move path tries RANGE_ATTACK first with no distance branch);
--     everything else (melee, civilian capture, and theological combat -
--     there is no dedicated theological operation, the engine resolves a
--     MOVE_TO attack-move between religious units as theological combat,
--     exactly like melee: the winner advances onto the tile) -> MOVE_TO
--     with ATTACK + MOVE_IGNORE_UNEXPLORED_DESTINATION. CanStartOperation
--     with the target params is the engine's authority in every branch
--     (ranged LOS included; GetOperationTargets returns empty for some
--     valid targets, e.g. naval, so it is not used).
--
-- A melee attack-move toward a DISTANT target ("charging") is a legal
-- engine order (the unit closes and strikes when adjacent; if it runs out
-- of movement first, the order stays queued; the caller cancels it when the
-- unit is already next to the target, see pending_attack.lua). Neither where the unit ended
-- up nor whether a strike landed is provable in Lua state right after the
-- order, so the caller's GameCore poll gives the concrete outcome: damage
-- on either combatant, district defense HP, the ownership change of a
-- capture, the attacker standing on the tile after a displacement, or the
-- attacker's real position when the charge stopped short.
--
-- Emits OK:RANGE_ATTACK / OK:AIR_ATTACK / OK:MELEE_ATTACK /
-- OK:THEOLOGICAL_ATTACK / OK:CAPTURE / OK:DISPLACE or ERR:* with a specific
-- reason. The line of an attack ends with target_class: MILITARY, DISTRICT,
-- RELIGIOUS or SUPPORT, which tells game_state.attack_unit whose HP to
-- compare in its GameCore reads (attack_outcome_query.lua). No HP is
-- printed here: right after another attack InGame still shows the old one.

__LUA_ATTACK_RULES__

local me = Game.GetLocalPlayer()
local unit = UnitManager.GetUnit(me, __UNIT_ID__)
-- The engine resolves an id by its low bits only (GetUnit(me, 0) returns the
-- unit whose real id is 589824), so the result's id must be checked.
if unit == nil or unit:GetID() ~= __UNIT_ID__ then
    print("ERR:UNIT_NOT_FOUND|You have no unit with id __UNIT_ID__. Use the [id:N] value shown for the unit in the Units section of get_full_game_state.")
    print("__MCP_SENTINEL_TAG__")
    return
end

local tx, ty = __TARGET_X__, __TARGET_Y__
local ux, uy = unit:GetX(), unit:GetY()
local dist = Map.GetPlotDistance(ux, uy, tx, ty)
if dist < 1 then
    print("ERR:SELF_TARGET|Target tile is the attacking unit's own tile.")
    print("__MCP_SENTINEL_TAG__")
    return
end

-- Attacker gates, same as the units.lua listing: military (combat, ranged
-- or bombard strength) or religious, and operations only while movement
-- remains (the UI's UnitPanel gates operations the same way).
local prof = attackProfile(unit)
local cs = prof.cs
local isAir = prof.isAir
local aIsReligious = prof.isReligious
local firesRanged = prof.firesRanged
if cs <= 0 and not firesRanged and not aIsReligious then
    print("ERR:NOT_COMBAT_UNIT|Unit cannot attack: no combat, ranged or bombard strength and not a religious unit.")
    print("__MCP_SENTINEL_TAG__")
    return
end
if unit:GetMovesRemaining() <= 0 then
    print("ERR:NO_MOVES|Unit has no movement points remaining. Attacks require movement (the game UI lists attack operations only while moves remain). Wait until next turn.")
    print("__MCP_SENTINEL_TAG__")
    return
end

-- What stands on the tile and what this attacker engages there (shared
-- rules: only what is in view; hostile units by occupancy class; a hostile
-- defensible district outranks the units on its tile).
local tile = classifyAttackTile(me, tx, ty, aIsReligious)
if not tile.visible then
    print("ERR:NOT_VISIBLE|(" .. tx .. "," .. ty .. ") is not in view (or not on the map), so nothing there can be targeted. Only units and districts you can currently see can be attacked.")
    print("__MCP_SENTINEL_TAG__")
    return
end

local function ownerDisplayName(pid)
    local name = "player " .. pid
    pcall(function()
        local cfg = PlayerConfigurations[pid]
        if cfg then name = Locale.Lookup(cfg:GetCivilizationDescription()) end
    end)
    return name
end

-- The combat target (district, defender, religious unit or lone support
-- unit), or else an unescorted civilian next to a melee-capable attacker: a
-- capture, or a displacement when the civilian retreats to its owner's
-- nearest city instead (same engine order, isCapture covers both;
-- isDisplace tells them apart).
local simName, simOwner, simUnitId = nil, -1, -1
local isCapture = false
local isDisplace = false
-- What moving onto the unescorted civilian does, for the messages.
local civVerb = (tile.civ ~= nil and tile.civ.retreats) and "displace" or "capture"
local civNote = ""
if tile.civ ~= nil and tile.civ.retreats then
    civNote = " It cannot be captured: a unit that moves onto it sends it back to its owner's nearest city."
end
local isTheological = tile.kind == "theological"
if tile.kind == "district" then
    simName, simOwner = tile.district.type, tile.district.owner
elseif tile.target ~= nil then
    simName, simOwner, simUnitId = tile.target.type, tile.target.owner, tile.target.unit:GetID()
elseif tile.civ ~= nil and cs > 0 and dist == 1 and not isAir then
    simName, simOwner, simUnitId = tile.civ.type, tile.civ.owner, tile.civ.unit:GetID()
    isCapture = true
    isDisplace = tile.civ.retreats
end

if simName == nil then
    -- units.lua would list no target for this attacker either; explain why.
    local sawDistrictOwner = tile.districtOwner or -1
    if aIsReligious then
        print("ERR:WRONG_ATTACKER_TYPE|Religious units fight only other religious units (theological combat, which needs no war); there is none at (" .. tx .. "," .. ty .. ").")
    elseif tile.sawForeign == nil and sawDistrictOwner < 0 then
        print("ERR:NO_ENEMY|No hostile unit at (" .. tx .. "," .. ty .. ").")
    elseif tile.sawForeign == nil and sawDistrictOwner >= 0 then
        -- A defensible district is there but its owner is not hostile
        -- (a hostile one would have been selected as the target above).
        print("ERR:NOT_AT_WAR|Cannot attack the district at (" .. tx .. "," .. ty .. ") - you are at peace with " .. ownerDisplayName(sawDistrictOwner) .. ". Declare war first or target a different tile.")
    elseif tile.sawRel ~= nil and tile.def == nil and tile.civ == nil then
        print("ERR:RELIGIOUS_TARGET|" .. tile.sawRel.type .. " is a religious unit - military units cannot attack it. Use an apostle/inquisitor for theological combat, or unit_action UNITCOMMAND_CONDEMN_HERETIC.")
    elseif tile.civ ~= nil then
        local civName = tile.civ.type
        if cs <= 0 or isAir then
            print("ERR:CAPTURE_NOT_POSSIBLE|" .. civName .. " at (" .. tx .. "," .. ty .. ") is an unescorted civilian; to " .. civVerb .. " it a melee-capable unit (Combat > 0, not air) must move onto the tile." .. civNote)
        elseif dist > 1 then
            print("ERR:OUT_OF_RANGE|" .. civName .. " at (" .. tx .. "," .. ty .. ") is an unescorted civilian - move adjacent (distance 1) to " .. civVerb .. " it; current distance " .. dist .. "." .. civNote)
        else
            print("ERR:ATTACK_BLOCKED|Cannot move onto (" .. tx .. "," .. ty .. ") to " .. civVerb .. " " .. civName .. ".")
        end
    elseif tile.trader ~= nil then
        print("ERR:TRADER_TARGET|" .. tile.trader.type .. " at (" .. tx .. "," .. ty .. ") is a trader - it cannot be attacked or captured. Move a military unit onto its tile and use unit_action UNITCOMMAND_PLUNDER_TRADE_ROUTE.")
    else
        print("ERR:NOT_AT_WAR|Cannot attack " .. tile.sawForeign.type .. " - you are at peace with " .. ownerDisplayName(tile.sawForeign.owner) .. ". Declare war first or target a different unit.")
    end
    print("__MCP_SENTINEL_TAG__")
    return
end

-- The target must still exist in GameCore. This also keeps a melee unit from
-- walking onto the tile of a defender that has just died, which would
-- capture a civilian left behind there.
local goneError = targetGoneError(__PRESENT_TARGETS__, simName, simOwner, simUnitId, tx, ty)
if goneError ~= nil then
    print(goneError)
    print("__MCP_SENTINEL_TAG__")
    return
end

-- Not used for a capture or a displacement, which engage nothing (kind nil).
local TARGET_CLASSES = { district = "DISTRICT", military = "MILITARY", theological = "RELIGIOUS", support = "SUPPORT" }
local classNote = "|target_class:" .. (TARGET_CLASSES[tile.kind or ""] or "NONE")
local params = {}
params[UnitOperationTypes.PARAM_X] = tx
params[UnitOperationTypes.PARAM_Y] = ty
-- The unit's live range (the one the unit panel shows), like the listing.
local rng = prof.range

if isAir then
    -- Air units attack through AIR_ATTACK exactly like the UI
    -- (Civ6Common.RequestMoveOperation); DEPLOY is its reposition-only
    -- fallback and is deliberately not issued here. Combat resolves
    -- asynchronously - the caller polls GameCore for the outcome.
    if dist > rng then
        print("ERR:OUT_OF_RANGE|Target at distance " .. dist .. " but air range is " .. rng .. ". Rebase closer first.")
        print("__MCP_SENTINEL_TAG__")
        return
    end
    params[UnitOperationTypes.PARAM_MODIFIERS] = UnitOperationMoveModifiers.ATTACK
    if not UnitManager.CanStartOperation(unit, UnitOperationTypes.AIR_ATTACK, nil, params) then
        print("ERR:ATTACK_BLOCKED|Cannot air-attack " .. simName .. " at (" .. tx .. "," .. ty .. ") (dist " .. dist .. "). The unit may have already attacked this turn.")
        print("__MCP_SENTINEL_TAG__")
        return
    end
    UnitManager.RequestOperation(unit, UnitOperationTypes.AIR_ATTACK, params)
    print("OK:AIR_ATTACK|target:" .. simName .. " at (" .. tx .. "," .. ty .. ")|range:" .. rng .. " dist:" .. dist .. classNote)
    print("__MCP_SENTINEL_TAG__")
    return
end

if not isCapture and not isTheological and firesRanged then
    -- Ranged or bombard fire at ANY distance in range - adjacent included.
    -- The UI's move path (Civ6Common.RequestMoveOperation) tries
    -- RANGE_ATTACK first with no distance branch; units.lua gates the
    -- listing the same way.
    if dist > rng then
        print("ERR:OUT_OF_RANGE|Target at distance " .. dist .. " but range is " .. rng .. ". Move closer first.")
        print("__MCP_SENTINEL_TAG__")
        return
    end
    if not UnitManager.CanStartOperation(unit, UnitOperationTypes.RANGE_ATTACK, nil, params) then
        print("ERR:NO_LOS|Cannot ranged-attack target at (" .. tx .. "," .. ty .. ") from (" .. ux .. "," .. uy .. "). LOS blocked or unit already attacked this turn.")
        print("__MCP_SENTINEL_TAG__")
        return
    end
    UnitManager.RequestOperation(unit, UnitOperationTypes.RANGE_ATTACK, params)
    print("OK:RANGE_ATTACK|target:" .. simName .. " at (" .. tx .. "," .. ty .. ")|range:" .. rng .. " dist:" .. dist .. classNote)
    print("__MCP_SENTINEL_TAG__")
    return
end

-- MOVE_TO attack-move: melee, civilian capture, theological combat (all
-- identical engine orders - a theological charge closes and strikes on
-- arrival like a melee charge, and the winner advances onto the tile).
--
-- CanStartOperation(MOVE_TO) below is true for attacks the engine then
-- drops without a word (a melee ship against a unit on land), so the shared
-- rules refuse those first, as the listing does: the land and sea rules,
-- and for a unit target the engine's CanAttackTarget with the combat type
-- of the simulation (moveAttackBlock). A capture has no combat to simulate.
do
    local sim = nil
    if not isCapture then sim = simulateAttack(unit, prof, tx, ty) end
    local blockCode, blockMsg = moveAttackBlock(unit, prof, tile, tx, ty, sim)
    if blockCode ~= nil then
        print("ERR:" .. blockCode .. "|" .. blockMsg)
        print("__MCP_SENTINEL_TAG__")
        return
    end
end
params[UnitOperationTypes.PARAM_MODIFIERS] = UnitOperationMoveModifiers.ATTACK
    + UnitOperationMoveModifiers.MOVE_IGNORE_UNEXPLORED_DESTINATION
if not UnitManager.CanStartOperation(unit, UnitOperationTypes.MOVE_TO, nil, params) then
    if isTheological then
        -- Name the one theological blocker the generic message can't: units
        -- of the same religion never fight each other.
        local sameRel = false
        pcall(function()
            local myRel = unit:GetReligionType()
            if myRel ~= nil and myRel >= 0 and myRel == tile.target.unit:GetReligionType() then
                sameRel = true
            end
        end)
        if sameRel then
            print("ERR:SAME_RELIGION|Cannot attack " .. simName .. " - it follows your own religion (theological combat only happens between different religions).")
            print("__MCP_SENTINEL_TAG__")
            return
        end
    end
    print("ERR:ATTACK_BLOCKED|Cannot attack " .. simName .. " at (" .. tx .. "," .. ty .. ") (map dist=" .. dist .. "). Unit not adjacent, cannot reach the tile, or blocked by popup/diplomacy.")
    print("__MCP_SENTINEL_TAG__")
    return
end
UnitManager.RequestOperation(unit, UnitOperationTypes.MOVE_TO, params)
-- Neither the move nor the combat is readable here: both resolve
-- asynchronously, so unit:GetX()/GetY() right after RequestOperation still
-- return the PRE-move position (live-observed: a scout charging 3 tiles read
-- as not having moved at all). So no "did it get close enough" check is made
-- in this script - a stale position would misreport a charge that reached
-- the target and struck as stopped short. The caller's GameCore poll gives
-- the concrete outcome: damage on either combatant, district defense HP, the
-- ownership change of a capture, the attacker's arrival on the tile of a
-- displaced civilian, or - when nothing landed - where the attacker
-- actually ended up (the OUTCOME line's att_pos/att_dist).
if isDisplace then
    print("OK:DISPLACE|unit:" .. simName .. " at (" .. tx .. "," .. ty .. ")")
elseif isCapture then
    print("OK:CAPTURE|unit:" .. simName .. " at (" .. tx .. "," .. ty .. ")")
elseif isTheological then
    print("OK:THEOLOGICAL_ATTACK|target:" .. simName .. " at (" .. tx .. "," .. ty .. ")" .. classNote)
else
    -- A civilian stacked with the defender is captured if the melee attack
    -- kills its escort (matches the units.lua ~captures: target listing;
    -- none on a district tile, where the rules clear the civilian). One
    -- that retreats is displaced instead (the ~displaces: listing). Only a
    -- melee attack reaches this branch.
    local capNote = ""
    if tile.civ ~= nil and tile.civ.retreats then
        capNote = "|displaces:" .. tile.civ.type .. " if the defender dies (not captured - it retreats to its owner's nearest city)"
    elseif tile.civ ~= nil then
        capNote = "|captures:" .. tile.civ.type .. " if the defender dies"
    end
    print("OK:MELEE_ATTACK|target:" .. simName .. " at (" .. tx .. "," .. ty .. ")|CS:" .. cs .. capNote .. classNote)
end
print("__MCP_SENTINEL_TAG__")
