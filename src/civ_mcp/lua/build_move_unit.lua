-- Move a unit to a tile (InGame context).
--
-- This file is a TEMPLATE loaded by build_move_unit() in units.py.
-- Tags substituted before the Lua is sent to the game:
--   __MCP_SENTINEL_TAG__  -> the response sentinel (see _helpers.SENTINEL)
--   __UNIT_ID__           -> engine unit id (UnitManager.GetUnit key)
--   __TARGET_X__          -> destination tile X
--   __TARGET_Y__          -> destination tile Y
--
-- Ports the game UI's own move pipeline (Civ6Common.lua MoveUnitToPlot ->
-- RequestMoveOperation - the code behind a human click/drag move):
--
--   * The move family ALWAYS carries PARAM_MODIFIERS = ATTACK +
--     MOVE_IGNORE_UNEXPLORED_DESTINATION. ATTACK makes an enemy-occupied
--     destination an attack-move (civilian capture); IGNORE_UNEXPLORED lets
--     the order target fogged tiles. The UI never issues MOVE_TO with a bare
--     {X, Y} table, and a bare-params CanStartOperation(MOVE_TO) immediately
--     before an equally bare RequestOperation left the engine rejecting the
--     op while still charging movement (the silent-fail signature from
--     devlog game_004; bare-params checks with remote tiles also corrupt
--     engine state - see build_builder_tasks_query).
--   * Trading places with another owned unit on the destination tile is the
--     dedicated SWAP_UNITS operation, attempted exactly like the UI when a
--     same-class unit occupies the destination. CanStartOperation(SWAP_UNITS)
--     is the engine's authority on the other unit's remaining movement.
--   * Stacking conflicts: the engine exposes no "can these units share a
--     tile" query (the UI never checks - it renders flags and lets the
--     operation system decide). Rule used here: effective occupancy class
--     is "RELIGIOUS" for religious units, otherwise the unit's
--     FormationClass; an occupant blocks the mover iff effective classes
--     match (one unit per occupancy class per tile). Religious units
--     (detected via the GameInfo ReligiousStrength column - the same test
--     the game's UI uses in UnitFlagManager.lua) are
--     FORMATION_CLASS_CIVILIAN in the data but treated as their own class:
--     they co-locate with civilians and military but conflict with each
--     other (live-verified T54: the engine left a Missionary in place
--     when it was ordered onto another of our Missionaries, and an
--     Apostle ordered onto a foreign Apostle without the ATTACK modifier).
--   * No MOVE_TO pre-check on the common path: the UI fire-and-forgets the
--     final MOVE_TO too; move_unit's GameCore position readback is the
--     verification. A rejected MOVE_TO was verified live to charge NO
--     movement - the failure surfaces as BLOCKED in the readback rather
--     than a clean error, which is why the stacking guard above exists.
--
-- Air units: the UI routes them through AIR_ATTACK/DEPLOY (Civ6Common) -
-- not handled here, same as before this template existed.
--
-- Emits OK:SWAPPING|<x>,<y>|from:<fx>,<fy>, OK:CAPTURE_MOVE|...,
-- OK:DISPLACE_MOVE|...|displaces:<type> (the only foreign unit on the
-- destination is a civilian that retreats instead of being captured) or
-- OK:MOVING_TO|... on success; ERR:* lines otherwise
-- (ERR:RELIGIOUS_UNIT_ON_TILE when a religious mover targets a tile held by
-- a foreign religious unit).

local me = Game.GetLocalPlayer()
local unit = UnitManager.GetUnit(me, __UNIT_ID__)
-- The engine resolves an id by its low bits only (GetUnit(me, 0) returns the
-- unit whose real id is 589824), so the result's id must be checked.
if unit == nil or unit:GetID() ~= __UNIT_ID__ then
    print("ERR:UNIT_NOT_FOUND|You have no unit with id __UNIT_ID__. Use the [id:N] value shown for the unit in the Units section of get_full_game_state.")
    print("__MCP_SENTINEL_TAG__")
    return
end
if unit:GetMovesRemaining() <= 0 then
    print("ERR:NO_MOVES|Unit has no movement points remaining this turn. Use skip or wait until next turn.")
    print("__MCP_SENTINEL_TAG__")
    return
end

local targetX, targetY = __TARGET_X__, __TARGET_Y__
local fromX, fromY = unit:GetX(), unit:GetY()
if fromX == targetX and fromY == targetY then
    print("ERR:ALREADY_THERE|Unit is already at (" .. targetX .. "," .. targetY .. ").")
    print("__MCP_SENTINEL_TAG__")
    return
end

local params = {}
params[UnitOperationTypes.PARAM_X] = targetX
params[UnitOperationTypes.PARAM_Y] = targetY
params[UnitOperationTypes.PARAM_MODIFIERS] = UnitOperationMoveModifiers.ATTACK
    + UnitOperationMoveModifiers.MOVE_IGNORE_UNEXPLORED_DESTINATION

-- Occupancy scan. An occupant blocks the mover iff effective occupancy
-- classes match (see header note). The class test lives in the shared
-- occupancyClass helper (injected from _helpers.py's _LUA_OCCUPANCY_CLASS
-- snippet, also used by units.lua). Any non-local unit at the
-- destination makes the order an attack-move (tag only - the ATTACK
-- modifier above is what actually arms it).
__LUA_OCCUPANCY_CLASS__
--
-- The scan reads every map layer: Map.GetUnitsAt only returns the default
-- layer and misses religious units and traders (live-verified T53). Two
-- consequences of seeing them:
--   * A trader is on a layer of its own and blocks nobody, so it is skipped
--     (in the data it is FORMATION_CLASS_CIVILIAN and would otherwise read
--     as blocking our civilians and as a capture target).
--   * A foreign religious unit on the destination stops a religious mover:
--     the ATTACK modifier would turn the move into theological combat,
--     which needs no war. That has to be asked for with attack_unit, so the
--     move is refused. For any other mover a foreign religious unit is no
--     obstacle and no capture target.
local moverClass = occupancyClass(GameInfo.Units[unit:GetType()])
local blockedBy = nil
local foreignReligious = nil
local hasHostile = false
-- A foreign civilian that retreats when captured (GameInfo.Units
-- CanRetreatWhenCaptured: great people, the Archaeologist, ...): moving
-- onto it does not capture it, it goes back to its owner's nearest city.
-- hasOtherForeign is any other foreign unit counted in hasHostile.
local retreating = nil
local hasOtherForeign = false
local tgtUnits = Units.GetUnitsInPlotLayerID(targetX, targetY, MapLayers.ANY)
if tgtUnits then
    for _, other in ipairs(tgtUnits) do
        local info = GameInfo.Units[other:GetType()]
        local otherClass = occupancyClass(info)
        if info and info.MakeTradeRoute then
            -- trader: own layer, see above
        elseif other:GetOwner() == me then
            if moverClass ~= nil and otherClass == moverClass then
                blockedBy = info.UnitType
            end
        elseif otherClass == "RELIGIOUS" then
            if moverClass == "RELIGIOUS" and foreignReligious == nil then
                foreignReligious = info.UnitType
            end
        else
            hasHostile = true
            if info and info.CanRetreatWhenCaptured == true then
                retreating = retreating or info.UnitType
            else
                hasOtherForeign = true
            end
        end
    end
end

if foreignReligious ~= nil then
    print("ERR:RELIGIOUS_UNIT_ON_TILE|A foreign " .. foreignReligious
        .. " stands at (" .. targetX .. "," .. targetY
        .. "). Religious units cannot share a tile, and moving onto it would start theological combat."
        .. " Move to a different tile, or use attack_unit to fight it (Apostles and Inquisitors only; no war needed).")
    print("__MCP_SENTINEL_TAG__")
    return
end

if blockedBy ~= nil then
    -- Same-class occupant holds the tile: the only way in is the engine's
    -- swap operation (which also requires the occupant to have movement).
    if UnitManager.CanStartOperation(unit, UnitOperationTypes.SWAP_UNITS, nil, params) then
        UnitManager.RequestOperation(unit, UnitOperationTypes.SWAP_UNITS, params)
        print("OK:SWAPPING|" .. targetX .. "," .. targetY .. "|from:" .. fromX .. "," .. fromY)
        print("__MCP_SENTINEL_TAG__")
        return
    end
    print("ERR:STACKING_CONFLICT|Cannot join or swap with friendly " .. blockedBy
        .. " at (" .. targetX .. "," .. targetY
        .. "). Co-location is not allowed and swapping is not possible (the other unit may be out of movement).")
    print("__MCP_SENTINEL_TAG__")
    return
end

if not UnitManager.CanStartOperation(unit, UnitOperationTypes.MOVE_TO, nil, params) then
    print("ERR:CANNOT_MOVE|Unit cannot move (invalid state or unreachable destination)")
    print("__MCP_SENTINEL_TAG__")
    return
end
UnitManager.RequestOperation(unit, UnitOperationTypes.MOVE_TO, params)
local tag = hasHostile and "OK:CAPTURE_MOVE|" or "OK:MOVING_TO|"
local note = ""
if retreating ~= nil and not hasOtherForeign then
    -- Only a retreating civilian stands there: nothing is captured.
    tag = "OK:DISPLACE_MOVE|"
    note = "|displaces:" .. retreating .. " (if hostile it is not captured - it retreats to its owner's nearest city)"
end
print(tag .. targetX .. "," .. targetY .. "|from:" .. fromX .. "," .. fromY .. note)
print("__MCP_SENTINEL_TAG__")
