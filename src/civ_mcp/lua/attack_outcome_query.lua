-- The combat state of an attacker and a target tile (GameCore context).
--
-- This file is a TEMPLATE loaded by build_attack_outcome_query() in units.py.
-- Tags substituted before the Lua is sent to the game:
--   __MCP_SENTINEL_TAG__ -> the response sentinel (see _helpers.SENTINEL)
--   __ATTACKER_UNIT_ID__ -> engine unit id of the attacker (FindID key), or
--                           nil for a city or district strike
--   __TARGET_X__         -> target tile X
--   __TARGET_Y__         -> target tile Y
--   LUA_OCCUPANCY_CLASS tag -> shared occupancyClass helper (_helpers.py).
--                           Not spelled with its double underscores here:
--                           the multi-line helper would be substituted
--                           into this comment and break the script.
--
-- Read once before an attack is ordered and then polled after it: what
-- differs is what the attack did. Both reads must come from GameCore. InGame
-- shows the result of a combat only a moment later (0.66 s measured for a
-- ranged attack), so an HP read there may still be from before the previous
-- attack of the same batch.
--
-- Everything foreign on the tile is listed, whoever owns it and whether or
-- not the player can see it (IsUnitVisible does not exist in GameCore).
-- Which of it the attack engages is decided by the attack Lua (its
-- target_class), so this reply must not be shown to an agent as it is.
--
-- Emits:
--   ATTACKER|hp|max|x|y|dist   dist is the distance to the target tile, -1
--                              when that is off the map
--   ATTACKER|none              no such unit (it died), or a city or district
--                              strike
--   TARGET|class|type|owner|unit id|hp|max|wall hp|wall max|mine
--                              one per foreign unit on the tile, with class
--                              MILITARY, CIVILIAN (traders included), SUPPORT
--                              or RELIGIOUS and no walls; and one for a
--                              defensible district (city center, encampment,
--                              ... - GameInfo HitPoints > 0) with class
--                              DISTRICT, unit id -1 and the garrison HP as
--                              hp. mine is 1 for a district the local player
--                              owns, after it was captured.
--   ERR:DISTRICT_LOOKUP|reason the district read failed; it must not pass
--                              for a tile without a district

local me = Game.GetLocalPlayer()
local tx, ty = __TARGET_X__, __TARGET_Y__
local plot = Map.GetPlot(tx, ty)

local attackerId = __ATTACKER_UNIT_ID__
local attacker = nil
if attackerId ~= nil then
    attacker = Players[me]:GetUnits():FindID(attackerId)
    -- FindID resolves an id by its low bits only, so after the attacker died
    -- a different unit that reuses its slot could come back: check the id.
    if attacker and attacker:GetID() ~= attackerId then attacker = nil end
end
if attacker then
    local ax, ay = attacker:GetX(), attacker:GetY()
    local dist = -1
    if plot then dist = Map.GetPlotDistance(ax, ay, tx, ty) end
    print("ATTACKER|" .. (attacker:GetMaxDamage() - attacker:GetDamage()) .. "|" .. attacker:GetMaxDamage()
        .. "|" .. ax .. "|" .. ay .. "|" .. dist)
else
    print("ATTACKER|none")
end

local function printTarget(class, typeName, owner, unitId, hp, max, wallHP, wallMax, mine)
    print("TARGET|" .. class .. "|" .. typeName .. "|" .. owner .. "|" .. unitId
        .. "|" .. hp .. "|" .. max .. "|" .. wallHP .. "|" .. wallMax .. "|" .. (mine and 1 or 0))
end

if plot then
    local ok, err = pcall(function()
        local dIdx = plot:GetDistrictType()
        if dIdx == nil or dIdx < 0 then return end
        local dInfo = GameInfo.Districts[dIdx]
        if dInfo == nil or (dInfo.HitPoints or 0) <= 0 then return end
        local dOwner = plot:GetOwner()
        if dOwner == nil or dOwner < 0 then return end
        local d = CityManager.GetDistrictAt(tx, ty)
        if d == nil then
            error("CityManager.GetDistrictAt returned nil for a " .. tostring(dInfo.DistrictType) .. " tile")
        end
        local wMax = d:GetMaxDamage(DefenseTypes.DISTRICT_OUTER) or 0
        local wHP = wMax - (d:GetDamage(DefenseTypes.DISTRICT_OUTER) or 0)
        local gMax = d:GetMaxDamage(DefenseTypes.DISTRICT_GARRISON) or 0
        local gHP = gMax - (d:GetDamage(DefenseTypes.DISTRICT_GARRISON) or 0)
        printTarget("DISTRICT", dInfo.DistrictType, dOwner, -1, gHP, gMax, wHP, wMax, dOwner == me)
    end)
    if not ok then print("ERR:DISTRICT_LOOKUP|" .. tostring(err)) end
end

-- The occupancy classes of attack_unit.lua. Units are read on every map
-- layer: Map.GetUnitsAt only returns the default layer and misses religious
-- units and traders (live-verified T53, in GameCore too).
__LUA_OCCUPANCY_CLASS__
local CLASS_NAMES = {
    RELIGIOUS = "RELIGIOUS",
    FORMATION_CLASS_CIVILIAN = "CIVILIAN",
    FORMATION_CLASS_SUPPORT = "SUPPORT",
}
if plot then
    for _, u in ipairs(Units.GetUnitsInPlotLayerID(tx, ty, MapLayers.ANY) or {}) do
        if u:GetOwner() ~= me then
            local info = GameInfo.Units[u:GetType()]
            local max = u:GetMaxDamage()
            printTarget(CLASS_NAMES[occupancyClass(info)] or "MILITARY", info and info.UnitType or "UNKNOWN",
                u:GetOwner(), u:GetID(), max - u:GetDamage(), max, 0, 0, false)
        end
    end
end
print("__MCP_SENTINEL_TAG__")
