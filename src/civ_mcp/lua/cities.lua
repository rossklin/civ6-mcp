-- Full narrated per-city report (production options, defense, buildings,
-- distance matrix), headed by the tooltips of all production options.
-- A tooltip that cannot be read prints an MCP_TRACE line, which the Python
-- side logs as a warning (cities.cities_text).
-- __MCP_SENTINEL_TAG__ is replaced with the response
-- sentinel (see _helpers.SENTINEL). The next two lines are replaced with the
-- shared production start check (production_check.lua) and the shared reads of
-- focus, worked tiles, yields and growth (city_citizens.lua).
__LUA_PRODUCTION_CHECK__
__LUA_CITY_CITIZENS__

-- Type name -> GameInfo row of every item in the production options of the
-- described cities. Filled by CityProductionOptions; the tooltips of these
-- items are printed once above the cities, so they are not repeated in each.
local optionRows = {}

local function CityProductionOptions(cityId)
    -- Section headings in display order, each with its column header.
    -- Headings and headers are emitted only for sections that collect items,
    -- so empty sections are dropped from the output entirely.
    -- The four production tables list every item the game's production
    -- panel lists; one that cannot be started right now (greyed out in the
    -- panel) has a last column with the game's reasons.
    local START_COL = " | CANNOT START: reason, or NEEDS TILE PURCHASE (only when the item cannot be started right now)"
    local sections = {
        {key="UNITS:",              header="type | production cost | turns to build | gold cost | faith cost  (- = cannot be purchased with that yield)" .. START_COL},
        {key="BUILDINGS:",          header="type | production cost | turns to build | gold cost | faith cost | placement tiles (wonders only: the 5 nearest the city center, 'buy' = buy it with purchase_tile first; 'placed at' = already started there, continue it without target_x/target_y; - = needs no tile)" .. START_COL},
        {key="DISTRICTS:",          header="type | production cost | turns to build | gold cost | faith cost | placement tiles (the 5 with the best adjacency bonus on the map as it is now, 'buy' = buy it with purchase_tile first; 'placed at' = already on the map there, continue it without target_x/target_y; use place_map_tack to plan other tiles)" .. START_COL},
        {key="PROJECTS:",           header="type | production cost | turns to build | name" .. START_COL},
        {key="FAITH PURCHASE ONLY (not in the tables above; buy with purchase_item, yield_type YIELD_FAITH):", header="type | faith cost | CANNOT BUY NOW: reason (only when the purchase is refused right now)"},
        {key="REPAIRS (DISTRICTS)", header="type | production cost | turns to build"},
        {key="REPAIRS (BUILDINGS)", header="type | production cost | turns to build"},
    }
    local output = {}  -- key -> list of item lines
    -- Adds an item to section k: its type name, then the other columns. row
    -- is its GameInfo row, kept for the shared tooltip lookup.
    local function registerOutput(k, typeName, row, columns)
        if output[k] == nil then output[k] = {} end
        table.insert(output[k], typeName .. "|" .. columns)
        optionRows[typeName] = row
    end

    local me = Game.GetLocalPlayer()
    local pCity = CityManager.GetCity(me, cityId)
    if pCity == nil then return "ERROR city " .. cityId .. " does not exist" end

    local bq = pCity:GetBuildQueue()
    local goldIdx = GameInfo.Yields["YIELD_GOLD"].Index
    local cityGold = pCity:GetGold()
    local cleanText = mcpLocText
    -- Last column of a production table line: "" when the item can be
    -- started now, else "|CANNOT START: <reasons>" or "|NEEDS TILE
    -- PURCHASE: ..." from the shared start check. A check that raised is
    -- collected in startErrors and reported once below the tables.
    -- For a district or building it is preceded by the placement tiles
    -- column ("-" for a plain building, which needs no tile).
    local startErrors = {}
    local function startColumn(kind, row, name)
        local blocked, note, err, tiles = mcpProductionStartCheck(pCity, kind, row)
        if err then table.insert(startErrors, name .. ": " .. err) end
        local col = ""
        if kind == "DISTRICT" or kind == "BUILDING" then
            if tiles then
                col = "|" .. tiles
            elseif kind == "BUILDING" and not row.IsWonder then
                col = "|-"
            else
                col = "|?"
            end
        end
        if blocked then return col .. "|CANNOT START: " .. blocked end
        if note then return col .. "|" .. note end
        return col
    end
    -- Gold purchase cost, or -1. Like the game's ProductionPanel, a gold
    -- price is only offered for items whose PurchaseYield is YIELD_GOLD:
    -- GetPurchaseCost returns a number for any item, so without this test a
    -- faith-only unit such as the Missionary showed a gold cost it cannot be
    -- bought for.
    local function getGoldCost(row, isUnit)
        if row.PurchaseYield ~= "YIELD_GOLD" then return -1 end
        local hash = row.Hash
        local ok, cost = pcall(function()
            if isUnit then
                return cityGold:GetPurchaseCost(goldIdx, hash, MilitaryFormationTypes.STANDARD_MILITARY_FORMATION)
            else
                return cityGold:GetPurchaseCost(goldIdx, hash, -1)
            end
        end)
        if ok and cost and cost > 0 then return math.floor(cost) end
        return -1
    end
    -- Faith purchase cost of an item in this city, or -1 when it cannot be
    -- bought with faith here. Mirrors the game's ProductionPanel
    -- (ComposeUnitForPurchase / ComposeBldgForPurchase /
    -- ComposeDistrictForPurchase): an item is offered for faith when its
    -- PurchaseYield is YIELD_FAITH or the city has faith purchase enabled
    -- for it (IsUnitFaithPurchaseEnabled / IsBuildingFaithPurchaseEnabled),
    -- AND the PURCHASE command passes its exclusion test
    -- (CanStartCommand(..., true, params, false)). The cost is shown
    -- whether or not it is affordable, like the gold cost.
    -- kind is "UNIT", "BUILDING" or "DISTRICT". Lookup errors are collected
    -- in faithErrors and reported once below the tables.
    -- The second return value is nil when the purchase could be made right
    -- now (affordability aside), otherwise the engine's failure reasons from
    -- the strict check CanStartCommand(..., false, params, true), joined
    -- with "; " (the same reasons the panel shows on a greyed-out item).
    local faithIdx = GameInfo.Yields["YIELD_FAITH"].Index
    local faithErrors = {}
    local function getFaithCost(kind, row)
        local cost = -1
        local blocked = nil
        local ok, err = pcall(function()
            local params = {}
            params[CityCommandTypes.PARAM_YIELD_TYPE] = faithIdx
            if kind == "UNIT" then
                if not (row.PurchaseYield == "YIELD_FAITH" or cityGold:IsUnitFaithPurchaseEnabled(row.Hash)) then return end
                params[CityCommandTypes.PARAM_UNIT_TYPE] = row.Hash
            elseif kind == "BUILDING" then
                if not (row.PurchaseYield == "YIELD_FAITH" or cityGold:IsBuildingFaithPurchaseEnabled(row.Hash)) then return end
                params[CityCommandTypes.PARAM_BUILDING_TYPE] = row.Hash
            else
                params[CityCommandTypes.PARAM_DISTRICT_TYPE] = row.Hash
            end
            if not CityManager.CanStartCommand(pCity, CityCommandTypes.PURCHASE, true, params, false) then return end
            local c
            if kind == "UNIT" then
                c = cityGold:GetPurchaseCost(faithIdx, row.Hash, MilitaryFormationTypes.STANDARD_MILITARY_FORMATION)
            else
                c = cityGold:GetPurchaseCost(faithIdx, row.Hash)
            end
            if c and c > 0 then cost = math.floor(c) end
            local canNow, results = CityManager.CanStartCommand(pCity, CityCommandTypes.PURCHASE, false, params, true)
            if not canNow then
                local reasons = {}
                local list = results and results[CityCommandResults.FAILURE_REASONS]
                if list then
                    for _, v in ipairs(list) do reasons[#reasons + 1] = cleanText(v) end
                end
                if #reasons == 0 then
                    -- The strict check also fails on price, without a
                    -- reason (the panel tests CanAfford separately).
                    local balance = Players[me]:GetReligion():GetFaithBalance()
                    if cost > balance then
                        reasons[1] = "not enough faith (have " .. math.floor(balance) .. ")"
                    else
                        reasons[1] = "the game gives no reason"
                    end
                end
                blocked = table.concat(reasons, "; ")
            end
        end)
        if not ok then
            local rowName = row.DistrictType
            if kind == "UNIT" then rowName = row.UnitType
            elseif kind == "BUILDING" then rowName = row.BuildingType end
            table.insert(faithErrors, tostring(rowName) .. ": " .. tostring(err))
        end
        return cost, blocked
    end
    -- A purchase cost for display: "-" when the item cannot be bought.
    local function costStr(c)
        if c == nil or c < 0 then return "-" end
        return tostring(c)
    end
    local FAITH_ONLY = "FAITH PURCHASE ONLY (not in the tables above; buy with purchase_item, yield_type YIELD_FAITH):"
    local listed = {}  -- type name -> true for items in the production tables
    -- Actual production cost of an item in this city: the cost the game's own
    -- ProductionPanel shows, including scaling (settlers/builders get dearer
    -- with each one built, districts with tech/civic progress). The build
    -- queue exposes it per item kind, keyed by the row INDEX (not the hash):
    -- GetUnitCost / GetBuildingCost / GetDistrictCost / GetProjectCost.
    -- Falls back to the unscaled database cost if the call fails.
    local function prodCost(getter, row)
        local cost = row.Cost
        pcall(function()
            local c = bq[getter](bq, row.Index)
            if c and c > 0 then cost = math.floor(c) end
        end)
        return cost
    end
    -- Trader cap, for the faith-only table below (the start check applies
    -- it to the UNITS table itself).
    local traderCapped, traderCount, routeCap = mcpTraderCap(me)
    -- As in the game's ProductionPanel, an item is listed when the
    -- exclusion test CanProduce(hash, true) passes. Whether it can be
    -- started now (the strict test and the rest of the shared start check)
    -- only decides the last column: an unstartable item stays listed with
    -- the reason, so the reader can see what is missing (population for
    -- another district, a strategic resource, a repaired district, ...).
    -- MustPurchase items (religious units, worship buildings) are never
    -- built with production: the panel leaves them out of its build lists
    -- even though CanProduce accepts them. They are listed under FAITH
    -- PURCHASE ONLY below instead.
    for unit in GameInfo.Units() do
        if not unit.MustPurchase and bq:CanProduce(unit.Hash, true) then
            local t = bq:GetTurnsLeft(unit.Hash)
            local gc = getGoldCost(unit, true)
            local adjCost = prodCost("GetUnitCost", unit)
            local fc = getFaithCost("UNIT", unit)
            registerOutput("UNITS:", unit.UnitType, unit, adjCost .. "|" .. t .. "|" .. costStr(gc) .. "|" .. costStr(fc) .. startColumn("UNIT", unit, unit.UnitType))
            listed[unit.UnitType] = true
        end
    end
    for bldg in GameInfo.Buildings() do
        if not bldg.MustPurchase and bq:CanProduce(bldg.Hash, true) then
            local t = bq:GetTurnsLeft(bldg.Hash)
            local gc = -1
            if not bldg.IsWonder then
                gc = getGoldCost(bldg, false)
            end
            local adjCost = prodCost("GetBuildingCost", bldg)
            local fc = -1
            if not bldg.IsWonder then fc = getFaithCost("BUILDING", bldg) end
            registerOutput("BUILDINGS:", bldg.BuildingType, bldg, adjCost .. "|" .. t .. "|" .. costStr(gc) .. "|" .. costStr(fc) .. startColumn("BUILDING", bldg, bldg.BuildingType))
            listed[bldg.BuildingType] = true
        end
    end
    for dist in GameInfo.Districts() do
        if not dist.InternalOnly and bq:CanProduce(dist.Hash, true) then
            local t = bq:GetTurnsLeft(dist.Hash)
            local adjCost = prodCost("GetDistrictCost", dist)
            registerOutput("DISTRICTS:", dist.DistrictType, dist, adjCost .. "|" .. t .. "|-|" .. costStr(getFaithCost("DISTRICT", dist)) .. startColumn("DISTRICT", dist, dist.DistrictType))
        end
    end
    for proj in GameInfo.Projects() do
        if bq:CanProduce(proj.Hash, true) then
            local t = bq:GetTurnsLeft(proj.Hash)
            local adjCost = prodCost("GetProjectCost", proj)
            registerOutput("PROJECTS:", proj.ProjectType, proj, adjCost .. "|" .. t .. "|" .. cleanText(proj.Name) .. startColumn("PROJECT", proj, proj.ProjectType))
        end
    end
    -- Items that can be bought with faith but are not in the tables above:
    -- MustPurchase items (missionary, apostle, worship buildings, ...) and
    -- items the city cannot produce right now but a belief, governor,
    -- dedication or civ ability offers for faith. An item the game refuses
    -- to sell right now stays listed, marked with the game's reason.
    local function faithOnlyColumns(fc, blocked)
        if blocked then return fc .. "|CANNOT BUY NOW: " .. blocked end
        return tostring(fc)
    end
    for unit in GameInfo.Units() do
        if not listed[unit.UnitType] then
            local fc, blocked = getFaithCost("UNIT", unit)
            if fc > 0 then
                -- The game accepts a Trader purchase beyond the trade route
                -- capacity in its checks and then silently rejects it (see
                -- the Trader cap above), so that reason is added here.
                if unit.UnitType == "UNIT_TRADER" and traderCapped and not blocked then
                    blocked = "trade route capacity is full (" .. traderCount .. " Traders, capacity " .. routeCap .. ")"
                end
                registerOutput(FAITH_ONLY, unit.UnitType, unit, faithOnlyColumns(fc, blocked))
            end
        end
    end
    for bldg in GameInfo.Buildings() do
        if not listed[bldg.BuildingType] and not bldg.IsWonder then
            local fc, blocked = getFaithCost("BUILDING", bldg)
            if fc > 0 then registerOutput(FAITH_ONLY, bldg.BuildingType, bldg, faithOnlyColumns(fc, blocked)) end
        end
    end
    -- Pillaged districts/buildings that can be repaired via production queue
    local pBuildings = pCity:GetBuildings()
    for _, d in pCity:GetDistricts():Members() do
        if d:IsPillaged() then
            local dInfo = GameInfo.Districts[d:GetType()]
            if dInfo and dInfo.DistrictType ~= "DISTRICT_CITY_CENTER" then
                local repParams = {}
                repParams[CityOperationTypes.PARAM_DISTRICT_TYPE] = dInfo.Hash
                repParams[CityOperationTypes.PARAM_X] = d:GetX()
                repParams[CityOperationTypes.PARAM_Y] = d:GetY()
                local canRepair = CityManager.CanStartOperation(pCity, CityOperationTypes.BUILD, repParams, true)
                if canRepair then
                    local t = bq:GetTurnsLeft(dInfo.Hash)
                    local adjCost = prodCost("GetDistrictCost", dInfo)
                    registerOutput("REPAIRS (DISTRICTS)", dInfo.DistrictType, dInfo, adjCost .. "|" .. t)
                end
            end
        end
    end
    for bldg in GameInfo.Buildings() do
        if pBuildings:HasBuilding(bldg.Index) and pBuildings:IsPillaged(bldg.Index) then
            local repCheck = {}
            repCheck[CityOperationTypes.PARAM_BUILDING_TYPE] = bldg.Hash
            local canRepair = CityManager.CanStartOperation(pCity, CityOperationTypes.BUILD, repCheck, true)
            if canRepair then
                local t = bq:GetTurnsLeft(bldg.Hash)
                local adjCost = prodCost("GetBuildingCost", bldg)
                registerOutput("REPAIRS (BUILDINGS)", bldg.BuildingType, bldg, adjCost .. "|" .. t)
            end
        end
    end

    -- Assemble: for each section in order, emit heading + column header + items,
    -- but only if the section collected at least one item.
    local parts = {}
    for _, sec in ipairs(sections) do
        local items = output[sec.key]
        if items and #items > 0 then
            table.insert(parts, sec.key)
            table.insert(parts, sec.header)
            for _, line in ipairs(items) do
                table.insert(parts, line)
            end
        end
    end
    if #startErrors > 0 then
        table.insert(parts, "WARNING: the start check failed for " .. #startErrors .. " item(s), so they are listed without a CANNOT START verdict (and with ? for placement tiles). First error: " .. startErrors[1])
    end
    if #faithErrors > 0 then
        table.insert(parts, "WARNING: faith cost lookup failed for " .. #faithErrors .. " item(s), their faith cost shows as '-'. First error: " .. faithErrors[1])
    end
    return table.concat(parts, "\n")
end

-- Cities
local me = Game.GetLocalPlayer()
local hashName = {}
for u in GameInfo.Units() do hashName[u.Hash] = u.UnitType end
for b in GameInfo.Buildings() do hashName[b.Hash] = b.BuildingType end
for d in GameInfo.Districts() do hashName[d.Hash] = d.DistrictType end
for p in GameInfo.Projects() do hashName[p.Hash] = p.ProjectType end
-- Optional city filter, set by build_cities_query(only_city_ids=...): nil for
-- every city, else a set {[cityId] = true} and only those cities are
-- described (used to describe a city that was just founded). The distance
-- lines are then limited to the pairs that include a described city.
local ONLY_IDS = __ONLY_CITY_IDS__
local cityCoords = {}
-- The tiles the city can buy with their gold cost, cheapest first, as one
-- line. Tiles and costs are read as the game's tile purchase buttons do
-- (PlotInfo.lua), which also show tiles the player cannot afford.
local function purchasableTilesLine(c)
    local ok, res = pcall(function()
        local cityGold = c:GetGold()
        local tiles = {}
        for _, plotId in ipairs(mcpBuyablePlots(c)) do
            local plot = Map.GetPlotByIndex(plotId)
            tiles[#tiles + 1] = {id = plotId, x = plot:GetX(), y = plot:GetY(), cost = cityGold:GetPlotPurchaseCost(plotId)}
        end
        if #tiles == 0 then return "none" end
        table.sort(tiles, function(a, b)
            if a.cost ~= b.cost then return a.cost < b.cost end
            return a.id < b.id
        end)
        local shown = {}
        for i, t in ipairs(tiles) do shown[i] = t.x .. "," .. t.y .. " (" .. t.cost .. ")" end
        return table.concat(shown, ", ")
    end)
    if not ok then return "WARNING: the purchasable tiles could not be read: " .. tostring(res) end
    return "Purchasable tiles, x,y (gold cost): " .. res
end
local function workedTilesLine(c)
    local ok, res = pcall(mcpWorkedTiles, c)
    if not ok then return "WARNING: the worked tiles could not be read: " .. tostring(res) end
    return res
end
-- The city's yield focus as one line, with the names set_city_focus takes.
local function focusLine(c)
    local ok, favored, ignored = pcall(mcpCityFocus, c)
    if not ok then return "WARNING: the citizen focus could not be read: " .. tostring(favored) end
    local line = "Citizen focus: " .. (favored ~= "" and favored or "none")
    if ignored ~= "" then line = line .. " (ignoring " .. ignored .. ")" end
    return (line:gsub("YIELD_", ""))
end
local function describeCity(c, nm, productionOptions)
    local bq = c:GetBuildQueue()
    local producing = "nothing"
    local turnsLeft = 0
    if bq:GetSize() > 0 then
        local h = bq:GetCurrentProductionTypeHash()
        if h == 0 then
            -- Ghost entry (Babylon eureka can obsolete queued items).
            -- Try to clear it so the city reports as idle.
            pcall(function() bq:RemoveAt(0) end)
            producing = "nothing"
        else
            producing = hashName[h] or "UNKNOWN"
        end
        turnsLeft = bq:GetTurnsLeft()
    end
    local g = c:GetGrowth()
    -- Amenities as the game's city panel reports them (CitySupport.lua):
    -- GetAmenities() is what the city HAS, GetAmenitiesNeeded() what its
    -- population requires; the net of the two drives happiness.
    local amHave = g:GetAmenities() or 0
    local amNeed = 0
    pcall(function() amNeed = g:GetAmenitiesNeeded() end)
    -- City defense info
    local defStr, garHP, garMax, wallHP, wallMax = 0, 0, 0, 0, 0
    local ccIdx = GameInfo.Districts["DISTRICT_CITY_CENTER"].Index
    for _, d in c:GetDistricts():Members() do
        if d:GetType() == ccIdx then
            local ok, _ = pcall(function()
                defStr = d:GetDefenseStrength() or 0
                garMax = d:GetMaxDamage(DefenseTypes.DISTRICT_GARRISON) or 0
                garHP = garMax - (d:GetDamage(DefenseTypes.DISTRICT_GARRISON) or 0)
                wallMax = d:GetMaxDamage(DefenseTypes.DISTRICT_OUTER) or 0
                wallHP = wallMax - (d:GetDamage(DefenseTypes.DISTRICT_OUTER) or 0)
            end)
            break
        end
    end
    -- Strike targets are not listed here: the "City and District Strikes"
    -- section (district_strikes.lua) has them.
    local distLocs = {}
    for _, d in c:GetDistricts():Members() do
        local dInfo = GameInfo.Districts[d:GetType()]
        if dInfo and dInfo.DistrictType ~= "DISTRICT_CITY_CENTER" then
            table.insert(distLocs, dInfo.DistrictType .. "@" .. d:GetX() .. "," .. d:GetY())
        end
    end
    local allBuildings = {}
    local pBuildings = c:GetBuildings()
    for bldg in GameInfo.Buildings() do
        if pBuildings:HasBuilding(bldg.Index) then
            table.insert(allBuildings, (bldg.BuildingType:gsub("BUILDING_", "")))
        end
    end
    
    -- Loyalty. GetTurnsToConversion() is only meaningful while the city is
    -- actually losing loyalty (the game's CityBannerManager checks
    -- GetConversionOutcome() == LOSING_LOYALTY before using it); for a
    -- stable city it reads 0, which must not be shown as "flips in 0".
    local loy, loyMax, loyPT = 100, 100, 0
    local loyFlip = nil  -- turns until the city flips, nil when not at risk
    local cult = c:GetCulturalIdentity()
    if cult then
        loy = cult:GetLoyalty()
        loyMax = cult:GetMaxLoyalty()
        loyPT = cult:GetLoyaltyPerTurn()
        pcall(function()
            if cult:GetConversionOutcome() == IdentityConversionOutcome.LOSING_LOYALTY then
                loyFlip = cult:GetTurnsToConversion()
            end
        end)
    end
    local garrisonUnit = ""
    local garFound = false
    local garUnitsAt = Map.GetUnitsAt(c:GetX(), c:GetY())
    if garUnitsAt then
        for gu in garUnitsAt:Units() do
            if not garFound and gu:GetOwner() == me then
                local guInfo = GameInfo.Units[gu:GetType()]
                if guInfo then
                    local fc = guInfo.FormationClass
                    if fc == "FORMATION_CLASS_LAND_COMBAT" or fc == "FORMATION_CLASS_NAVAL_COMBAT" then
                        garrisonUnit = guInfo.UnitType
                        garFound = true
                    end
                end
            end
        end
    end

    local baseInfo = string.format("%s (pop %d) at (%d,%d)", nm, c:GetPopulation(), c:GetX(), c:GetY())
    local yields = table.concat(mcpCityYields(c), " ")
    local growth = string.format("Housing %.1f Amenities %.0f (needs %.0f, net %+.0f) | %s", g:GetHousing(), amHave, amNeed, amHave - amNeed, mcpCityGrowth(c))
    local producingStr = string.format("building: %s (%d turns left)", producing, turnsLeft)
    local defense = string.format("HP:%d/%d Wall:%d/%d Def:%d Gar:%s", garHP, garMax, wallHP, wallMax, defStr, garrisonUnit)
    local loyalty = string.format("Loyalty:%.1f/%.1f (%+.1f/turn)", loy, loyMax, loyPT)
    if loyFlip ~= nil then
        loyalty = loyalty .. string.format(" !! LOSING LOYALTY - flips in %.0f turns", loyFlip)
    end
    
    print(string.format("\n%s - %s | %s | %s | %s | %s", baseInfo, yields, growth, producingStr, defense, loyalty))
    if #allBuildings > 0 then
        print("Buildings:" .. table.concat(allBuildings, ","))
    end
    print(focusLine(c))
    print(workedTilesLine(c))
    print(purchasableTilesLine(c))
    print("Production options for city " .. nm .. " (" .. c:GetID() .. ")")
    print(productionOptions)
end
-- The game's own tooltip functions (ToolTipHelper.lua, with the expansions'
-- additions) are not loaded in this context. The include defines them as
-- globals, so it runs once per game session.
local function loadToolTipHelper()
    if ToolTipHelper ~= nil and ToolTipHelper.GetToolTip ~= nil then return end
    local ok, err = pcall(include, "ToolTipHelper")
    if not ok then print("MCP_TRACE|ToolTipHelper could not be included: " .. mcpCleanText(err)) end
end
-- The game's tooltip of an item, without its heading: the name, and the kind
-- when that line is the plain word. A unique item's kind line is kept, as it
-- says what the item replaces, and so is "Wonder". No city is passed, so the
-- values are the base ones and hold for every city. The type name must be
-- given, not the hash: with a hash the game's functions leave parts out.
local plainKinds = {}
for _, key in ipairs({"LOC_UNIT_NAME", "LOC_BUILDING_NAME", "LOC_DISTRICT_NAME", "LOC_PROJECT_NAME"}) do
    plainKinds[Locale.Lookup(key)] = true
end
local function optionTooltip(typeName)
    local BREAK = "[NEWLINE]"
    local tip = ToolTipHelper.GetToolTip(typeName, me)
    if tip == nil then error("no tooltip") end
    local function cutLine(s)
        local from, to = s:find(BREAK, 1, true)
        if from == nil then return s, "" end
        return s:sub(1, from - 1), s:sub(to + 1)
    end
    local _, rest = cutLine(tip)
    local kind, body = cutLine(rest)
    if plainKinds[kind] then rest = body end
    while rest:sub(1, #BREAK) == BREAK do rest = rest:sub(#BREAK + 1) end
    return mcpCleanText(rest)
end
-- The shared lookup: one line per type in the described cities' production
-- options, sorted by type name, which also groups them by kind. An item
-- whose tooltip cannot be read gets its description.
local function printOptionTooltips()
    local names = {}
    for name in pairs(optionRows) do names[#names + 1] = name end
    if #names == 0 then return end
    table.sort(names)
    loadToolTipHelper()
    print("Production option tooltips, for all cities below")
    print("type | the game's tooltip, with base values: a city's own bonuses are not in it, and the actual production and resource costs are those in the city's tables  (- = empty)")
    local failed, firstError = 0, nil
    for _, name in ipairs(names) do
        local ok, text = pcall(optionTooltip, name)
        if not ok then
            failed = failed + 1
            firstError = firstError or (name .. ": " .. tostring(text))
            text = mcpLocText(optionRows[name].Description)
        end
        print(name .. "|" .. (text ~= "" and text or "-"))
    end
    if failed > 0 then
        print("MCP_TRACE|" .. failed .. " tooltip(s) could not be read, their description is shown. First error: " .. mcpCleanText(firstError))
    end
end
-- The options of every city are read before anything is printed, as they
-- fill the lookup that comes first.
local describedCities = {}
for _, c in Players[me]:GetCities():Members() do
    local nm = Locale.Lookup(c:GetName()):gsub("|", "/")
    local shown = ONLY_IDS == nil or ONLY_IDS[c:GetID()] == true
    table.insert(cityCoords, {name=nm, x=c:GetX(), y=c:GetY(), shown=shown})
    if shown then
        table.insert(describedCities, {city=c, name=nm, options=CityProductionOptions(c:GetID())})
    end
end
printOptionTooltips()
for _, d in ipairs(describedCities) do describeCity(d.city, d.name, d.options) end

if ONLY_IDS == nil and #cityCoords > 1 then print("City distance matrix") end
for i = 1, #cityCoords do for j = i + 1, #cityCoords do
    if cityCoords[i].shown or cityCoords[j].shown then
        local d = Map.GetPlotDistance(cityCoords[i].x, cityCoords[i].y, cityCoords[j].x, cityCoords[j].y)
        print("Distance from " .. cityCoords[i].name .. " to " .. cityCoords[j].name .. " is " .. d)
    end
end end
print("__MCP_SENTINEL_TAG__")