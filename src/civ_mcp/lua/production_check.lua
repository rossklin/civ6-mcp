-- Shared production start check (InGame context), substituted for a
-- template's production-check placeholder (see _helpers.lua_production_check).
-- Used by the production tables (cities.lua) and the set_city_production
-- command (produce_item.lua), so what the table marks as unstartable is what
-- the command refuses, with the same reasons.
--
-- Follows the game's ProductionPanel.lua (GetData): an item is LISTED when
-- the exclusion test bq:CanProduce(hash, true) passes, and can be STARTED
-- when the strict test bq:CanProduce(hash, false, true) passes. The strict
-- test returns the reasons the panel shows on a greyed-out item in
-- results[CityCommandResults.FAILURE_REASONS] (e.g. the population limit on
-- districts, a missing strategic resource).

-- Comes after game_text.lua (mcpLocText), see _helpers.lua_production_check.

-- The engine's failure reasons in a results table, as cleaned text.
local function mcpFailureReasons(results)
    local out = {}
    local list = results and results[CityCommandResults.FAILURE_REASONS]
    if list then
        for _, v in ipairs(list) do out[#out + 1] = mcpLocText(v) end
    end
    return out
end

-- Trader cap: the game accepts a Trader beyond the trade route capacity in
-- its checks and then silently rejects it. Returns capped, traders, capacity.
local function mcpTraderCap(playerId)
    local count = 0
    for _, u in Players[playerId]:GetUnits():Members() do
        if GameInfo.Units[u:GetType()].UnitType == "UNIT_TRADER" then count = count + 1 end
    end
    local cap = Players[playerId]:GetTrade():GetOutgoingRouteCapacity()
    return count >= cap, count, cap
end

-- Plot indexes of the tiles the city OWNS that can hold the item now: the
-- tiles the game's placement screen offers. paramKey is PARAM_DISTRICT_TYPE
-- or PARAM_BUILDING_TYPE (a wonder).
local function mcpOwnedPlacementPlots(pCity, paramKey, hash)
    local out = {}
    local p = {}
    p[CityOperationTypes[paramKey]] = hash
    local targets = CityManager.GetOperationTargets(pCity, CityOperationTypes.BUILD, p)
    local plots = targets and targets[CityOperationResults.PLOTS]
    if plots then
        for _, plotId in ipairs(plots) do out[#out + 1] = plotId end
    end
    return out
end

-- Plot indexes of the tiles the city could buy, affordable or not. With
-- test, only those that pass test(plot). Same lookup as the game's
-- GetCityRelatedPlotIndexesDistrictsAlternative / ...WondersAlternative
-- (AdjacencyBonusSupport.lua) and its tile purchase buttons (PlotInfo.lua).
local function mcpBuyablePlots(pCity, test)
    local out = {}
    local params = {}
    params[CityCommandTypes.PARAM_PLOT_PURCHASE] = UI.GetInterfaceModeParameter(CityCommandTypes.PARAM_PLOT_PURCHASE)
    local res = CityManager.GetCommandTargets(pCity, CityCommandTypes.PURCHASE, params)
    local plots = res and res[CityCommandResults.PLOTS]
    if plots then
        for _, plotId in pairs(plots) do
            local plot = Map.GetPlotByIndex(plotId)
            if plot and (test == nil or test(plot)) then out[#out + 1] = plotId end
        end
    end
    return out
end

-- District types that have adjacency rules at all, built on first use.
local mcpAdjacencyDistricts = nil
local function mcpHasAdjacencyRules(districtType)
    if mcpAdjacencyDistricts == nil then
        mcpAdjacencyDistricts = {}
        for r in GameInfo.District_Adjacencies() do mcpAdjacencyDistricts[r.DistrictType] = true end
    end
    return mcpAdjacencyDistricts[districtType] == true
end

-- The placement tiles of a district or wonder as text: at most MCP_TILE_CAP
-- tiles, then "+N more". A district's tiles are ranked by the adjacency
-- bonus the placement screen shows on them: plot:GetAdjacencyYield(player,
-- cityId, districtIndex, yieldIndex) summed over the yields
-- (GetAdjacentYieldBonusString in AdjacencyBonusSupport.lua). That is the
-- bonus on the map as it is now; unlike a map tack it does not count
-- planned districts. Ties, and all tiles of a wonder (which has no
-- adjacency bonus of its own), are ordered owned before buyable, then
-- nearest the city center. Example:
--   20,15 (+4 gold), 19,19 (+2 gold, buy), 20,17 (+0) +7 more
-- "buy" marks a tile that must be bought first. "none" when there is no tile.
local MCP_TILE_CAP = 5
local function mcpPlacementTileList(pCity, kind, row, owned, buyable)
    local owner, cityId = pCity:GetOwner(), pCity:GetID()
    local cx, cy = pCity:GetX(), pCity:GetY()
    local ranked = kind == "DISTRICT" and mcpHasAdjacencyRules(row.DistrictType)
    local entries = {}
    local function add(plotId, buy)
        local plot = Map.GetPlotByIndex(plotId)
        if plot == nil then return end
        local e = {id = plotId, x = plot:GetX(), y = plot:GetY(), buy = buy, total = 0, parts = {}}
        e.dist = Map.GetPlotDistance(cx, cy, e.x, e.y)
        if ranked then
            for y in GameInfo.Yields() do
                local b = plot:GetAdjacencyYield(owner, cityId, row.Index, y.Index)
                if b and b > 0 then
                    e.total = e.total + b
                    e.parts[#e.parts + 1] = string.format("+%g %s", b, y.YieldType:gsub("^YIELD_", ""):lower())
                end
            end
            if #e.parts == 0 then e.parts[1] = "+0" end
        end
        if buy then e.parts[#e.parts + 1] = "buy" end
        entries[#entries + 1] = e
    end
    for _, id in ipairs(owned) do add(id, false) end
    for _, id in ipairs(buyable) do add(id, true) end
    if #entries == 0 then return "none" end
    table.sort(entries, function(a, b)
        if a.total ~= b.total then return a.total > b.total end
        if a.buy ~= b.buy then return not a.buy end
        if a.dist ~= b.dist then return a.dist < b.dist end
        return a.id < b.id
    end)
    local shown = {}
    for i = 1, math.min(#entries, MCP_TILE_CAP) do
        local e = entries[i]
        local s = e.x .. "," .. e.y
        if #e.parts > 0 then s = s .. " (" .. table.concat(e.parts, ", ") .. ")" end
        shown[#shown + 1] = s
    end
    local text = table.concat(shown, ", ")
    if #entries > MCP_TILE_CAP then text = text .. " +" .. (#entries - MCP_TILE_CAP) .. " more" end
    return text
end

-- The tiles of a district or wonder that the city has already placed and can
-- continue (or repair) where it stands, as a list of "x,y" texts; nil when
-- the item still needs a tile. HasBeenPlaced is the game's own test
-- (BuildBuilding and ZoneDistrict in ProductionPanel.lua): when it passes,
-- the BUILD request must be sent WITHOUT a tile. With one, CanStartOperation
-- still says yes but the engine drops the request. The list is empty when
-- the tile cannot be found on the map.
local function mcpPlacedTiles(pCity, kind, row)
    if kind ~= "DISTRICT" and not (kind == "BUILDING" and row.IsWonder) then return nil end
    if not pCity:GetBuildQueue():HasBeenPlaced(row.Hash) then return nil end
    local out = {}
    for _, d in pCity:GetDistricts():Members() do
        local x, y = d:GetX(), d:GetY()
        local match
        if kind == "DISTRICT" then
            match = d:GetType() == row.Index and (d:IsPillaged() or not d:IsComplete())
        else
            match = Map.GetPlot(x, y):GetWonderType() == row.Index
        end
        if match then out[#out + 1] = x .. "," .. y end
    end
    return out
end

-- The tiles of mcpPlacedTiles as text, e.g. "18,25".
local function mcpPlacedText(placed)
    if #placed == 0 then return "a tile that could not be read" end
    return table.concat(placed, " and ")
end

-- Whether the city can start producing an item that passed the exclusion
-- test. kind is "UNIT", "BUILDING", "DISTRICT" or "PROJECT"; row its
-- GameInfo row. Returns four values:
--   blocked: nil when it can start, else the reasons joined with "; "
--   note:    nil, or "NEEDS TILE PURCHASE: ..." for a district or wonder
--            whose only obstacle is that no OWNED tile can hold it while a
--            tile the city can buy can (the panel keeps such an item
--            enabled, as its placement screen can buy the tile)
--   err:     nil, or the Lua error that stopped the check (then blocked and
--            note are nil and the caller must report err)
--   tiles:   nil for an item that needs no tile, else where a district or
--            wonder can go (see mcpPlacementTileList), or "placed at x,y"
--            for one that is already on the map
local function mcpProductionStartCheck(pCity, kind, row)
    local blocked, note, tiles = nil, nil, nil
    local BUY_NOTE = "NEEDS TILE PURCHASE: no tile the city owns can hold it; buy one of the tiles marked 'buy' with purchase_tile first"
    local ok, e = pcall(function()
        local bq = pCity:GetBuildQueue()
        local owner, cityId = pCity:GetOwner(), pCity:GetID()
        local arg = row.Hash
        if kind == "UNIT" then
            arg = {UnitType = row.Hash, MilitaryFormationType = MilitaryFormationTypes.STANDARD_MILITARY_FORMATION}
        end
        local canStart, results = bq:CanProduce(arg, false, true)
        local disabled = not canStart
        local rawReasons = (results and results[CityCommandResults.FAILURE_REASONS]) or {}
        local extra = nil
        local placed = mcpPlacedTiles(pCity, kind, row)

        if kind == "DISTRICT" then
            local owned = mcpOwnedPlacementPlots(pCity, "PARAM_DISTRICT_TYPE", row.Hash)
            local buyable = mcpBuyablePlots(pCity, function(plot)
                return plot:CanHaveDistrict(row.Index, owner, cityId)
            end)
            -- Already on the map (placed earlier, complete or not)?
            local placedAt = nil
            for _, d in pCity:GetDistricts():Members() do
                if d:GetType() == row.Index then placedAt = d:GetX() .. "," .. d:GetY(); break end
            end
            if placed then
                tiles = "placed at " .. mcpPlacedText(placed)
            elseif placedAt and row.OnePerCity then
                tiles = "placed at " .. placedAt
            else
                -- A city at its population limit gets no operation targets
                -- at all (seen live: 0 targets, while the buyable tiles
                -- still pass CanHaveDistrict). The list is then built from
                -- the city's own tiles with the same CanHaveDistrict test,
                -- so it shows where the district could go once it can be
                -- started. Only the list: the verdict below keeps the
                -- engine's targets.
                local listOwned = owned
                if #owned == 0 and disabled then
                    listOwned = {}
                    for _, plotId in ipairs(Map.GetCityPlots():GetPurchasedPlots(pCity)) do
                        local plot = Map.GetPlotByIndex(plotId)
                        if plot and plot:CanHaveDistrict(row.Index, owner, cityId) then
                            listOwned[#listOwned + 1] = plotId
                        end
                    end
                end
                tiles = mcpPlacementTileList(pCity, kind, row, listOwned, buyable)
            end
            if #owned + #buyable == 0 then
                -- No tile at all. Fine only when the district is already on
                -- the map.
                if not placedAt and not placed then
                    disabled = true
                    extra = "no tile this city owns or can buy can hold this district"
                end
            elseif disabled and next(rawReasons) ~= nil then
                local onlyLocation = true
                for _, v in ipairs(rawReasons) do
                    if v ~= "LOC_DISTRICT_ZONE_NO_SUITABLE_LOCATION" then onlyLocation = false; break end
                end
                if onlyLocation then
                    disabled = false
                    if not placed then note = BUY_NOTE end
                end
            end
        elseif placed then
            -- A started wonder needs no other tile, so neither the tiles to
            -- choose from nor a tile purchase apply to it.
            tiles = "placed at " .. mcpPlacedText(placed)
        elseif kind == "BUILDING" and row.IsWonder then
            local owned = mcpOwnedPlacementPlots(pCity, "PARAM_BUILDING_TYPE", row.Hash)
            local buyable = mcpBuyablePlots(pCity, function(plot)
                return plot:CanHaveWonder(row.Index, owner, cityId)
            end)
            tiles = mcpPlacementTileList(pCity, kind, row, owned, buyable)
            if disabled and results ~= nil and results[CityOperationResults.NO_SUITABLE_LOCATION] == true
                and #buyable > 0 then
                disabled = false
                note = BUY_NOTE
            end
        end

        if disabled then
            local reasons = mcpFailureReasons(results)
            if extra and #reasons == 0 then reasons[1] = extra end
            if #reasons == 0 then reasons[1] = "the game gives no reason" end
            blocked = table.concat(reasons, "; ")
            note = nil
            return
        end

        -- Units and plain buildings need no tile, so the BUILD operation can
        -- be tested as it would be requested. It has refused items the
        -- strict test accepted (a building whose district is pillaged).
        if note == nil and (kind == "UNIT" or (kind == "BUILDING" and not row.IsWonder)) then
            local p = {}
            if kind == "UNIT" then
                p[CityOperationTypes.PARAM_UNIT_TYPE] = row.Hash
            else
                p[CityOperationTypes.PARAM_BUILDING_TYPE] = row.Hash
            end
            local opOk, opResults = CityManager.CanStartOperation(pCity, CityOperationTypes.BUILD, p, true)
            if not opOk then
                local reasons = mcpFailureReasons(opResults)
                if #reasons == 0 then reasons[1] = "the build operation is refused and the game gives no reason" end
                blocked = table.concat(reasons, "; ")
                return
            end
        end

        if kind == "UNIT" and row.UnitType == "UNIT_TRADER" then
            local capped, count, cap = mcpTraderCap(owner)
            if capped then
                blocked = "trade route capacity is full (" .. count .. " Traders, capacity " .. cap .. "); more capacity comes from e.g. Markets and Lighthouses"
            end
        end
    end)
    if not ok then return nil, nil, tostring(e), nil end
    return blocked, note, nil, tiles
end
