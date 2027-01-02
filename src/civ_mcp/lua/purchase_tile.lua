-- purchase_tile: buy a tile for a city with gold (InGame context). It is the
-- command part of command_start.lua, which explains start() and report().
-- Placeholders set by map.build_purchase_tile:
--   __CITY_ID__          city id
--   __X__ / __Y__        the tile
--
-- The check and the request are those of the game's tile purchase buttons
-- (PlotInfo.lua, OnClickPurchasePlot).
__LUA_COMMAND_COMMON__

local me = Game.GetLocalPlayer()
local x, y = __X__, __Y__
local where = "(" .. x .. "," .. y .. ")"

local function start()
    local pCity, refusal = mcpOwnCity(__CITY_ID__)
    if pCity == nil then return nil, refusal end
    local plot = Map.GetPlot(x, y)
    if plot == nil then return nil, "INVALID_TILE|" .. where .. " is not on the map." end
    if plot:GetOwner() == me then return nil, "ALREADY_OWNED|Tile " .. where .. " is already yours." end
    local cost = pCity:GetGold():GetPlotPurchaseCost(x, y)
    if cost <= 0 then return nil, "NOT_PURCHASABLE|Tile " .. where .. " is not purchasable by this city" end
    local balance = mcpBalance(false)
    if balance < cost then
        return nil, "INSUFFICIENT_GOLD|Need " .. cost .. " gold, have " .. math.floor(balance)
    end
    local tParams = {}
    tParams[CityCommandTypes.PARAM_PLOT_PURCHASE] = 1
    tParams[CityCommandTypes.PARAM_X] = x
    tParams[CityCommandTypes.PARAM_Y] = y
    if not CityManager.CanStartCommand(pCity, CityCommandTypes.PURCHASE, tParams) then
        return nil, "NOT_PURCHASABLE|The game does not let this city buy tile " .. where .. ". Each city's \"Purchasable tiles\" line lists the tiles it can buy."
    end
    CityManager.RequestCommand(pCity, CityCommandTypes.PURCHASE, tParams)
    return { cost = cost }
end

local function report(before)
    if Map.GetPlot(x, y):GetOwner() ~= me then
        return nil, "NOT_PURCHASED|The game accepted the order, but tile " .. where .. " is not yours. Gold now: " .. math.floor(mcpBalance(false)) .. "."
    end
    return "TILE_PURCHASED|" .. where .. "|cost:" .. before.cost
end
