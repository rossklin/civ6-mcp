-- make_trade_route: send a trader to a city (InGame context). It is the command
-- part of command_start.lua, which explains start() and report().
-- Placeholders set by economy.build_make_trade_route:
--   __UNIT_ID__                  the trader's engine unit id
--   __TARGET_X__ / __TARGET_Y__  tile of the destination city
--
-- Uses the same params as the game's TradeRouteChooser.lua: X0/Y0 is the
-- destination city, X1/Y1 where the trader is.
__LUA_COMMAND_COMMON__

local me = Game.GetLocalPlayer()
local unitId = __UNIT_ID__
local tx, ty = __TARGET_X__, __TARGET_Y__
local where = "(" .. tx .. "," .. ty .. ")"

local function start()
    local unit, refusal = mcpOwnUnit(unitId)
    if unit == nil then return nil, refusal end
    if unit:GetMovesRemaining() == 0 then return nil, "NO_MOVES|Trader has no moves remaining" end
    local city = CityManager.GetCityAt(tx, ty)
    if city == nil then return nil, "NO_CITY|No city at " .. where end
    local params = {}
    params[UnitOperationTypes.PARAM_X0] = tx
    params[UnitOperationTypes.PARAM_Y0] = ty
    params[UnitOperationTypes.PARAM_X1] = unit:GetX()
    params[UnitOperationTypes.PARAM_Y1] = unit:GetY()
    if not UnitManager.CanStartOperation(unit, UnitOperationTypes.MAKE_TRADE_ROUTE, nil, params) then
        local trade = Players[me]:GetTrade()
        local active, capacity = trade:GetNumOutgoingRoutes(), trade:GetOutgoingRouteCapacity()
        if active >= capacity then
            return nil, "CAPACITY_FULL|Trade routes at capacity (" .. active .. "/" .. capacity .. "). Build Markets/Lighthouses for more slots, or wait for current route to finish."
        end
        return nil, "CANNOT_START_ROUTE|The game does not allow a route from this trader's city to " .. where .. ". get_trade_destinations lists the valid ones."
    end
    local before = { owner = city:GetOwner(), cityId = city:GetID(), name = Locale.Lookup(city:GetName()) }
    UnitManager.RequestOperation(unit, UnitOperationTypes.MAKE_TRADE_ROUTE, params)
    return before
end

local function report(before)
    -- A trader that is on its way belongs to an outgoing route of one of our
    -- cities (TradeSupport.lua, GetIdleTradeUnits).
    for _, city in Players[me]:GetCities():Members() do
        for _, route in ipairs(city:GetTrade():GetOutgoingRoutes() or {}) do
            if route.TraderUnitID == unitId and route.DestinationCityPlayer == before.owner
                and route.DestinationCityID == before.cityId then
                return "TRADE_ROUTE_STARTED|to " .. before.name .. " at " .. where
            end
        end
    end
    return nil, "ROUTE_NOT_STARTED|The game accepted the order, but the trader has no route to " .. before.name .. "."
end
