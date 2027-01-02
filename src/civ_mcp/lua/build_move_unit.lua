-- move_unit: move a unit to a tile (InGame context).
--
-- This file is a TEMPLATE loaded by build_move_unit() in units.py. It is the
-- command part of command_start.lua, which explains start() and report().
-- Tags substituted before the Lua is sent to the game:
--   __UNIT_ID__   -> engine unit id (UnitManager.GetUnit key)
--   __TARGET_X__  -> destination tile X
--   __TARGET_Y__  -> destination tile Y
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
--   * The engine can drop a MOVE_TO that passed CanStartOperation. That was
--     verified live to charge NO movement; report() shows it as BLOCKED.
--
-- Air units: the UI routes them through AIR_ATTACK/DEPLOY (Civ6Common) -
-- not handled here.
--
-- The report starts with SWAPPING|, CAPTURE_MOVE|, DISPLACE_MOVE| (the only
-- foreign unit on the destination is a civilian that retreats instead of
-- being captured) or MOVING_TO|.

local me = Game.GetLocalPlayer()
local unitId = __UNIT_ID__
local targetX, targetY = __TARGET_X__, __TARGET_Y__

__LUA_OCCUPANCY_CLASS__

local function start()
    local unit = UnitManager.GetUnit(me, unitId)
    -- The engine resolves an id by its low bits only (GetUnit(me, 0) returns the
    -- unit whose real id is 589824), so the result's id must be checked.
    if unit == nil or unit:GetID() ~= __UNIT_ID__ then
        return nil, "UNIT_NOT_FOUND|You have no unit with id __UNIT_ID__. Use the [id:N] value shown for the unit in the Units section of get_full_game_state."
    end
    if unit:GetMovesRemaining() <= 0 then
        return nil, "NO_MOVES|Unit has no movement points remaining this turn. Use skip or wait until next turn."
    end

    local fromX, fromY = unit:GetX(), unit:GetY()
    if fromX == targetX and fromY == targetY then
        return nil, "ALREADY_THERE|Unit is already at (" .. targetX .. "," .. targetY .. ")."
    end

    local params = {}
    params[UnitOperationTypes.PARAM_X] = targetX
    params[UnitOperationTypes.PARAM_Y] = targetY
    params[UnitOperationTypes.PARAM_MODIFIERS] = UnitOperationMoveModifiers.ATTACK
        + UnitOperationMoveModifiers.MOVE_IGNORE_UNEXPLORED_DESTINATION

    -- Occupancy scan. An occupant blocks the mover iff effective occupancy
    -- classes match (see header note); the class test is the occupancyClass
    -- helper shared with units.lua. Any non-local unit at the destination
    -- makes the order an attack-move (tag only - the ATTACK modifier above
    -- is what actually arms it).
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
    for _, other in ipairs(Units.GetUnitsInPlotLayerID(targetX, targetY, MapLayers.ANY) or {}) do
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

    if foreignReligious ~= nil then
        return nil, "RELIGIOUS_UNIT_ON_TILE|A foreign " .. foreignReligious
            .. " stands at (" .. targetX .. "," .. targetY
            .. "). Religious units cannot share a tile, and moving onto it would start theological combat."
            .. " Move to a different tile, or use attack_unit to fight it (Apostles and Inquisitors only; no war needed)."
    end

    local before = { x = fromX, y = fromY, tag = "MOVING_TO", note = "" }
    if blockedBy ~= nil then
        -- Same-class occupant holds the tile: the only way in is the engine's
        -- swap operation (which also requires the occupant to have movement).
        if not UnitManager.CanStartOperation(unit, UnitOperationTypes.SWAP_UNITS, nil, params) then
            return nil, "STACKING_CONFLICT|Cannot join or swap with friendly " .. blockedBy
                .. " at (" .. targetX .. "," .. targetY
                .. "). Co-location is not allowed and swapping is not possible (the other unit may be out of movement)."
        end
        before.tag = "SWAPPING"
        UnitManager.RequestOperation(unit, UnitOperationTypes.SWAP_UNITS, params)
        return before
    end

    if not UnitManager.CanStartOperation(unit, UnitOperationTypes.MOVE_TO, nil, params) then
        return nil, "CANNOT_MOVE|Unit cannot move (invalid state or unreachable destination)"
    end
    if retreating ~= nil and not hasOtherForeign then
        -- Only a retreating civilian stands there: nothing is captured.
        before.tag = "DISPLACE_MOVE"
        before.note = "|displaces:" .. retreating .. " (if hostile it is not captured - it retreats to its owner's nearest city)"
    elseif hasHostile then
        before.tag = "CAPTURE_MOVE"
    end
    UnitManager.RequestOperation(unit, UnitOperationTypes.MOVE_TO, params)
    return before
end

-- Why a unit may not have moved at all: what the target tile is, or a zone of
-- control the unit entered earlier this turn. A tile it can never enter is
-- named first, because waiting a turn does not help there.
local function blockedReason(unit)
    local plot = Map.GetPlot(targetX, targetY)
    if plot == nil then return "tile does not exist" end
    local tech = GameInfo.Technologies["TECH_SHIPBUILDING"]
    local canEmbark = tech ~= nil and Players[me]:GetTechs():HasTech(tech.Index)
    if plot:IsWater() and not canEmbark then
        return "water tile - land units need Shipbuilding tech to embark"
    end
    if plot:IsMountain() then return "impassable mountain" end
    if plot:IsImpassable() then return "impassable terrain (ice or natural wonder)" end
    if unit:HasMovedIntoZOC() then
        local reason = "the unit has moved into an enemy's zone of control this turn, so it can only attack until next turn"
        if UnitManager.GetQueuedDestination(unit) == plot:GetIndex() then
            reason = reason .. "; the move stays queued"
        end
        return reason
    end
    if plot:IsWater() then return "water tile (can embark)" end
    local owner = plot:GetOwner()
    if owner < 0 or owner == me then
        return "tile appears passable - path may be blocked by intermediate tiles"
    end
    if Players[me]:GetDiplomacy():IsAtWarWith(owner) then
        return "tile is enemy territory but movement still blocked - check path"
    end
    local cfg = PlayerConfigurations[owner]
    local civName = cfg and Locale.Lookup(cfg:GetCivilizationShortDescription()) or ("player " .. owner)
    if Players[owner]:IsMajor() then
        return "foreign territory (" .. civName .. ") - need Open Borders via propose_trade"
    end
    return "city-state territory (" .. civName .. ") - need suzerainty or Open Borders"
end

local function report(before)
    local text = before.tag .. "|" .. targetX .. "," .. targetY
        .. "|from:" .. before.x .. "," .. before.y .. before.note
    local unit = UnitManager.GetUnit(me, unitId)
    -- A unit at x = -9999 is dead and about to be removed.
    if unit == nil or unit:GetID() ~= unitId or unit:GetX() == -9999 then
        return text .. "|the unit is no longer on the map"
    end
    local x, y = unit:GetX(), unit:GetY()
    text = text .. "|now_at:" .. x .. "," .. y
    if x == before.x and y == before.y then
        text = text .. "|BLOCKED (" .. blockedReason(unit) .. ")"
    else
        text = text .. string.format("|(moved dx:%+d dy:%+d)", x - before.x, y - before.y)
        if x ~= targetX or y ~= targetY then
            text = text .. "|STOPPED_MID_PATH (moves exhausted)"
        end
    end
    return text .. string.format("|moves_left:%g", unit:GetMovesRemaining())
end
