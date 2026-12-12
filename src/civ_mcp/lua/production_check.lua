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

-- Localized text of a text key with markup removed; "" for a nil key
-- (Locale.Lookup(nil) raises). "|" is replaced as it separates columns.
local function mcpCleanText(key)
    if key == nil then return "" end
    local s = Locale.Lookup(key)
    s = s:gsub("%[NEWLINE%]", " "):gsub("%[[Ii][Cc][Oo][Nn]_[%w_]+%]%s*", ""):gsub("%[COLOR[^%]]*%]", ""):gsub("%[ENDCOLOR%]", ""):gsub("\n", " "):gsub("|", "/")
    return s
end

-- The engine's failure reasons in a results table, as cleaned text.
local function mcpFailureReasons(results)
    local out = {}
    local list = results and results[CityCommandResults.FAILURE_REASONS]
    if list then
        for _, v in ipairs(list) do out[#out + 1] = mcpCleanText(v) end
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

-- Number of tiles the city could buy that pass test(plot). Same lookup as
-- the game's GetCityRelatedPlotIndexesDistrictsAlternative /
-- ...WondersAlternative (AdjacencyBonusSupport.lua).
local function mcpCountPurchasablePlots(pCity, test)
    local n = 0
    local params = {}
    params[CityCommandTypes.PARAM_PLOT_PURCHASE] = UI.GetInterfaceModeParameter(CityCommandTypes.PARAM_PLOT_PURCHASE)
    local res = CityManager.GetCommandTargets(pCity, CityCommandTypes.PURCHASE, params)
    local plots = res and res[CityCommandResults.PLOTS]
    if plots then
        for _, plotId in pairs(plots) do
            local plot = Map.GetPlotByIndex(plotId)
            if plot and test(plot) then n = n + 1 end
        end
    end
    return n
end

-- Whether the city can start producing an item that passed the exclusion
-- test. kind is "UNIT", "BUILDING", "DISTRICT" or "PROJECT"; row its
-- GameInfo row. Returns three values:
--   blocked: nil when it can start, else the reasons joined with "; "
--   note:    nil, or "NEEDS TILE PURCHASE: ..." for a district or wonder
--            whose only obstacle is that no OWNED tile can hold it while a
--            tile the city can buy can (the panel keeps such an item
--            enabled, as its placement screen can buy the tile)
--   err:     nil, or the Lua error that stopped the check (then blocked and
--            note are nil and the caller must report err)
local function mcpProductionStartCheck(pCity, kind, row)
    local blocked, note = nil, nil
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

        if kind == "DISTRICT" then
            local owned = 0
            local p = {}
            p[CityOperationTypes.PARAM_DISTRICT_TYPE] = row.Hash
            local targets = CityManager.GetOperationTargets(pCity, CityOperationTypes.BUILD, p)
            local plots = targets and targets[CityOperationResults.PLOTS]
            if plots then owned = #plots end
            local buyable = mcpCountPurchasablePlots(pCity, function(plot)
                return plot:CanHaveDistrict(row.Index, owner, cityId)
            end)
            if owned + buyable == 0 then
                -- No tile at all. Fine only when the district is already on
                -- the map (placed earlier, or being repaired).
                local placed = false
                for _, d in pCity:GetDistricts():Members() do
                    if d:GetType() == row.Index then placed = true; break end
                end
                if not placed then
                    disabled = true
                    extra = "no tile this city owns or can buy can hold this district"
                end
            elseif disabled and #rawReasons > 0 then
                local onlyLocation = true
                for _, v in ipairs(rawReasons) do
                    if v ~= "LOC_DISTRICT_ZONE_NO_SUITABLE_LOCATION" then onlyLocation = false; break end
                end
                if onlyLocation then
                    disabled = false
                    note = "NEEDS TILE PURCHASE: no owned tile can hold it, but " .. buyable .. " tile(s) the city can buy can (purchase_tile first)"
                end
            end
        elseif kind == "BUILDING" and row.IsWonder and disabled
            and results ~= nil and results[CityOperationResults.NO_SUITABLE_LOCATION] == true then
            local buyable = mcpCountPurchasablePlots(pCity, function(plot)
                return plot:CanHaveWonder(row.Index, owner, cityId)
            end)
            if buyable > 0 then
                disabled = false
                note = "NEEDS TILE PURCHASE: no owned tile can hold it, but " .. buyable .. " tile(s) the city can buy can (purchase_tile first)"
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
    if not ok then return nil, nil, tostring(e) end
    return blocked, note, nil
end
