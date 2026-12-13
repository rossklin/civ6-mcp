-- Shared tile describer (InGame context). NOT a standalone query: this
-- snippet is injected into map.lua and describe_tiles.lua in place of their
-- tile-describer token (see build_map_query / build_describe_tiles_query in
-- map.py) so the full map dump and the tiles reported after a unit move
-- read identically. The token is deliberately not spelled out here or in
-- those files' comments: every occurrence of it gets replaced.
--
-- Defines, at the including chunk's top level:
--   me, vis          the local player and their visibility object
--   describeTile(plot) -> one text line for a revealed plot, nil otherwise
local me = Game.GetLocalPlayer()
local vis = PlayersVisibility[me]
local pTech = Players[me]:GetTechs()

local function resVisible(resEntry)
    if not resEntry.PrereqTech then return true end
    local t = GameInfo.Technologies[resEntry.PrereqTech]
    return t and pTech:HasTech(t.Index)
end

-- strip a literal prefix token (e.g. "TERRAIN_") from a type string
local function strip(s, prefix)
    return (s:gsub(prefix, ""))
end

-- Build enemy unit lookup table (avoid O(tiles*players*units)).
-- Units the local player cannot see (stealth units such as submarines) are
-- left out with the game's own test, PlayersVisibility:IsUnitVisible
-- (MapSearchPanel.lua, WorldInput.lua). describeTile additionally requires
-- the tile itself to be visible before it shows a unit.
local enemyLookup = {}
local function addEnemyUnit(i, u)
    if not vis:IsUnitVisible(u) then return end
    local key = u:GetX() .. "," .. u:GetY()
    local entry = GameInfo.Units[u:GetType()]
    local ut = entry and entry.UnitType or "UNKNOWN"
    local label = ""
    if i == 63 then label = "Barbarian"
    else
        local oCfg = PlayerConfigurations[i]
        if oCfg then
            label = Locale.Lookup(oCfg:GetCivilizationShortDescription())
        end
    end
    local hp = u:GetMaxDamage() - u:GetDamage()
    local maxHp = u:GetMaxDamage()
    local val = label .. " " .. strip(ut, "UNIT_") .. "(" .. hp .. "/" .. maxHp .. "hp)"
    if enemyLookup[key] then
        enemyLookup[key] = enemyLookup[key] .. ", " .. val
    else
        enemyLookup[key] = val
    end
end
for i = 0, 63 do
    if i ~= me and Players[i] and Players[i]:IsAlive() then
        local units = Players[i]:GetUnits()
        if units then
            for _, u in units:Members() do addEnemyUnit(i, u) end
        end
    end
end

-- Own units lookup (always known regardless of visibility)
local myLookup = {}
local myPlayerUnits = Players[me]:GetUnits()
if myPlayerUnits then
    for _, u in myPlayerUnits:Members() do
        local key = u:GetX() .. "," .. u:GetY()
        local entry = GameInfo.Units[u:GetType()]
        local ut = entry and entry.UnitType or "UNKNOWN"
        ut = strip(ut, "UNIT_")
        if myLookup[key] then
            myLookup[key] = myLookup[key] .. ", " .. ut
        else
            myLookup[key] = ut
        end
    end
end

-- Return true if dist to closest city > 3
local function citySettleCondition(x, y)
    for i = 0, 62 do
        if Players[i] and Players[i]:IsAlive() then
            local cities = Players[i]:GetCities()
            if cities then
                for _, c in cities:Members() do
                    local dist = Map.GetPlotDistance(x, y, c:GetX(), c:GetY())
                    if dist <= 3 then
                        return false
                    end
                end
            end
        end
    end
    return true
end

-- Loyalty warnings of the settler lens: plot index -> the number on the
-- flag the lens draws there (SettlerInfluenceIconManager.lua,
-- RealizeInfluenceTiles). The call has no player argument and answers for
-- the local player. It is absent without the loyalty rules (base game).
local loyaltyWarn = {}
if Map.GetContinentPlotsLoyalty ~= nil then
    local okLoy, loyOrErr = pcall(function() return Map.GetContinentPlotsLoyalty() end)
    if okLoy and type(loyOrErr) == "table" then
        loyaltyWarn = loyOrErr
    else
        print("MCP_TRACE|tile_describe|Map.GetContinentPlotsLoyalty failed: "
            .. (tostring(loyOrErr):gsub("|", "/")))
    end
end

local function describeTile(plot)
    local plotIdx = plot:GetIndex()
    if not vis:IsRevealed(plotIdx) then return nil end
    local x, y = plot:GetX(), plot:GetY()
    local visible = vis:IsVisible(plotIdx)
    local terrain = GameInfo.Terrains[plot:GetTerrainType()].TerrainType
    local isHills = plot:IsHills()
    local isRiver = plot:IsRiver()
    local isCoastal = plot:IsCoastalLand()
    local owner = plot:GetOwner()

    local ownerName = ""
    if owner >= 0 then
        local cfg = PlayerConfigurations[owner]
        local p = Players[owner]
        if cfg and p and p:IsAlive() then
            ownerName = Locale.Lookup(cfg:GetCivilizationShortDescription())
            if not p:IsMajor() then ownerName = ownerName .. ":CS" end
        elseif owner == 63 then
            ownerName = "Barbarian"
        end
    end

    local featureIdx = plot:GetFeatureType()
    local feature = "none"
    if featureIdx >= 0 then feature = GameInfo.Features[featureIdx].FeatureType end

    local resIdx = plot:GetResourceType()
    local resEntry = nil
    if resIdx >= 0 then resEntry = GameInfo.Resources[resIdx] end

    local impIdx = plot:GetImprovementType()
    local imp = "none"
    if impIdx >= 0 then imp = GameInfo.Improvements[impIdx].ImprovementType end

    local distIdx = plot:GetDistrictType()
    local distName = "none"
    if distIdx >= 0 then
        local dInfo = GameInfo.Districts[distIdx]
        if dInfo then distName = dInfo.DistrictType end
    end

    local routeType = -1
    pcall(function() routeType = plot:GetRouteType() end)

    local moveCost = 1
    local canSettleTag = ""
    if not (plot:IsWater() or plot:IsImpassable()) then
        if isHills then moveCost = 2 end
        if featureIdx >= 0 then
            local fInfo = GameInfo.Features[featureIdx]
            if fInfo and fInfo.MovementChange then
                moveCost = moveCost + math.max(0, fInfo.MovementChange)
            end
        end
        if routeType >= 0 then moveCost = 1 end
        if citySettleCondition(x, y) then
            canSettleTag = "[VSL]"
            local loy = loyaltyWarn[plotIdx]
            if loy ~= nil then
                canSettleTag = canSettleTag .. "[loyalty:" .. tostring(loy) .. "]"
            end
        end
    end

    -- Build the space-joined descriptor parts
    local parts = {}
    table.insert(parts, strip(terrain, "TERRAIN_"))
    if featureIdx >= 0 then table.insert(parts, strip(feature, "FEATURE_")) end
    if resEntry and resVisible(resEntry) then
        local resLabel = strip(resEntry.ResourceType, "RESOURCE_")
        local cls = resEntry.ResourceClassType or ""
        if cls == "RESOURCECLASS_STRATEGIC" then resLabel = resLabel .. "*"
        elseif cls == "RESOURCECLASS_LUXURY" then resLabel = resLabel .. "+"
        end
        table.insert(parts, "[" .. resLabel .. "]")
    end
    if isRiver then table.insert(parts, "River") end
    if isCoastal then table.insert(parts, "Coastal") end
    if visible and plot:IsFreshWater() and not isRiver then
        table.insert(parts, "FreshWater")
    end
    if impIdx >= 0 then
        local impLabel = strip(imp, "IMPROVEMENT_")
        if plot:IsImprovementPillaged() then impLabel = impLabel .. " PILLAGED" end
        table.insert(parts, "(" .. impLabel .. ")")
    end
    if routeType >= 0 then
        local routeName = "Railroad" -- routeType == 4
        if routeType ~= 4 then routeName = "Road" end
        table.insert(parts, "(" .. routeName .. ")")
    end
    if distIdx >= 0 and distName ~= "none" then
        table.insert(parts, "[" .. strip(distName, "DISTRICT_") .. "]")
    end
    if visible then
        local f = plot:GetYield(0)
        local p = plot:GetYield(1)
        local g = plot:GetYield(2)
        local s = plot:GetYield(3)
        local c = plot:GetYield(4)
        local fa = plot:GetYield(5)
        local ys = "F:" .. f .. " P:" .. p
        if g > 0 then ys = ys .. " G:" .. g end
        if s > 0 then ys = ys .. " S:" .. s end
        if c > 0 then ys = ys .. " C:" .. c end
        if fa > 0 then ys = ys .. " Fa:" .. fa end
        table.insert(parts, "{" .. ys .. "}")
    end

    -- Owner annotation
    -- The city the tile is allocated to comes from
    -- Cities.GetPlotPurchaseCity, as in the native plot tooltip
    -- (PlotToolTip.lua). Only that city can place a district there.
    local ownerStr = ""
    if owner >= 0 then
        local cityStr = ""
        local okCity, cityOrErr = pcall(function() return Cities.GetPlotPurchaseCity(plot) end)
        if not okCity then
            -- Reported in the tile line itself: both including templates
            -- only pass describeTile's return value on to the caller.
            cityStr = ", city: unknown (lookup failed: " .. tostring(cityOrErr):gsub("|", "/") .. ")"
        elseif cityOrErr then
            cityStr = ", city: " .. Locale.Lookup(cityOrErr:GetName()):gsub("|", "/")
        end
        if ownerName ~= "" then
            local label = (ownerName:gsub(":CS", " [City-State]"))
            ownerStr = " (owned by " .. label .. cityStr .. ")"
        else
            ownerStr = " (owned by player " .. owner .. cityStr .. ")"
        end
    end

    -- Visibility / movement / unit annotations
    local visTag = ""
    if not visible then visTag = " [fog]" end

    local mvStr = ""
    if moveCost > 1 then mvStr = " [mv:" .. moveCost .. "]" end

    local key = x .. "," .. y
    local ownStr = ""
    if myLookup[key] then ownStr = " [my: " .. myLookup[key] .. "]" end

    local unitStr = ""
    if visible and enemyLookup[key] then
        unitStr = " **[" .. enemyLookup[key] .. "]**"
    end

    -- Neighbour tiles
    local dirNames = {"NE","E","SE","SW","W","NW"}
    local neighbours = {}
    for i = 0,5 do
        local adj = Map.GetAdjacentPlot(x, y, i)
        if adj then
            local strbuf = dirNames[i+1] .. " (" .. adj:GetX() .. "," .. adj:GetY() .. ")"
            if (adj:IsRiverCrossingToPlot(plot)) then strbuf = strbuf .. " RC" end
            -- Cliff flags are positional, like the river flags:
            -- IsNEOfCliff() means "this plot is NE of a cliff",
            -- i.e. the cliff is on the plot's SW edge (IsWOfCliff
            -- -> E edge, IsNWOfCliff -> SE edge). Crossings toward
            -- NE/W/NW read the neighbour's flags from its side.
            local isCliff = false
            if i == 0 then isCliff = adj:IsNEOfCliff()     -- adj's SW edge
            elseif i == 1 then isCliff = plot:IsWOfCliff() -- plot's E edge
            elseif i == 2 then isCliff = plot:IsNWOfCliff()-- plot's SE edge
            elseif i == 3 then isCliff = plot:IsNEOfCliff()-- plot's SW edge
            elseif i == 4 then isCliff = adj:IsWOfCliff()  -- adj's E edge
            else isCliff = adj:IsNWOfCliff() end           -- adj's SE edge
            if isCliff then strbuf = strbuf .. " cliffs" end
            neighbours[#neighbours+1] = strbuf
        end
    end

    return "  (" .. x .. "," .. y .. "): " .. table.concat(parts, " ") .. ownerStr .. visTag .. canSettleTag .. mvStr .. ownStr .. unitStr .. ", neighbours: " .. table.concat(neighbours, ", ")
end
