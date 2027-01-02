-- found_city: settle a city where the unit stands (InGame context). It is the
-- command part of command_start.lua, which explains start() and report().
--   __UNIT_ID__   engine unit id (set by map.build_found_city)
--
-- The engine decides whether the city can be founded, with the check that
-- enables the unit panel's button (UnitPanel.lua). It gives no reason, so the
-- common ones are looked up when it refuses.
--
-- The result ends with the new city's id, which GameState.found_city uses to
-- describe it: FOUNDED|x,y|city_id:N
__LUA_COMMAND_COMMON__

local me = Game.GetLocalPlayer()
local unitId = __UNIT_ID__

local function refusedReason(unit)
    -- The loose check only fails for a unit that can never do this.
    if not UnitManager.CanStartOperation(unit, UnitOperationTypes.FOUND_CITY, nil, true) then
        return "Unit cannot found cities (not a settler or no moves)"
    end
    if unit:GetMovesRemaining() <= 0 then return "Unit has no movement points remaining this turn" end
    local x, y = unit:GetX(), unit:GetY()
    local plot = Map.GetPlot(x, y)
    if plot:IsWater() then return "Cannot found city on water" end
    if plot:IsMountain() then return "Cannot found city on mountain" end
    for i = 0, 62 do
        if Players[i] and Players[i]:IsAlive() and Players[i]:GetCities() then
            for _, c in Players[i]:GetCities():Members() do
                local dist = Map.GetPlotDistance(x, y, c:GetX(), c:GetY())
                if dist <= 3 then
                    return "Too close to " .. Locale.Lookup(c:GetName()) .. " (settler at " .. x .. "," .. y .. ", distance " .. dist .. ", need > 3)"
                end
            end
        end
    end
    local owner = plot:GetOwner()
    if owner >= 0 and owner ~= me then return "The tile belongs to another player" end
    return "The game does not allow a city at (" .. x .. "," .. y .. ") and gives no reason"
end

local function start()
    local unit, refusal = mcpOwnUnit(unitId)
    if unit == nil then return nil, refusal end
    if not UnitManager.CanStartOperation(unit, UnitOperationTypes.FOUND_CITY, nil, false, OperationResultsTypes.NO_TARGETS) then
        return nil, "CANNOT_FOUND|" .. refusedReason(unit)
    end
    local before = { x = unit:GetX(), y = unit:GetY() }
    local params = {}
    params[UnitOperationTypes.PARAM_X] = before.x
    params[UnitOperationTypes.PARAM_Y] = before.y
    UnitManager.RequestOperation(unit, UnitOperationTypes.FOUND_CITY, params)
    return before
end

local function report(before)
    local city = CityManager.GetCityAt(before.x, before.y)
    if city == nil or city:GetOwner() ~= me then
        return nil, "FOUND_FAILED|The game accepted the order to found a city at " .. before.x .. "," .. before.y .. ", but there is none."
    end
    return "FOUNDED|" .. before.x .. "," .. before.y .. "|city_id:" .. city:GetID()
end
