-- Shared reads of what a city's citizens do and what comes of it (InGame
-- context): yield focus, worked tiles, yields and growth. Substituted for a
-- template's city citizens placeholder (see _helpers.lua_city_citizens).
-- Used by the city list (cities.lua) and set_city_focus (city_focus.lua), so
-- the command reports a city the way the list does.

-- The favored and the ignored yields, each as comma separated yield types,
-- "" for none. Same calls as the city panel (CitySupport.lua).
local function mcpCityFocus(pCity)
    local citizens = pCity:GetCitizens()
    local favored, ignored = {}, {}
    for y in GameInfo.Yields() do
        if citizens:IsFavoredYield(y.Index) then favored[#favored + 1] = y.YieldType end
        if citizens:IsDisfavoredYield(y.Index) then ignored[#ignored + 1] = y.YieldType end
    end
    return table.concat(favored, ","), table.concat(ignored, ",")
end

-- The city's yields per turn as a list of texts such as "Food 20.0".
local function mcpCityYields(pCity)
    local out = {}
    for i, name in ipairs({"Food", "Prod", "Gold", "Sci", "Cul", "Faith"}) do
        out[i] = string.format("%s %.1f", name, pCity:GetYield(i - 1))
    end
    return out
end

-- The growth status as the game's city panel derives it (CitySupport.lua):
-- GetTurnsUntilGrowth() and GetTurnsUntilStarvation() each return -1 when
-- they do not apply, and both can be -1 at once (stagnant). The food surplus
-- is the raw value; the housing multiplier scales it and can zero the growth
-- of a city with a positive surplus.
local function mcpCityGrowth(pCity)
    local g = pCity:GetGrowth()
    local turnsGrow = g:GetTurnsUntilGrowth()
    local turnsStarve = g:GetTurnsUntilStarvation()
    local status
    if pCity:IsOccupied() then
        status = "no growth (occupied)"
    elseif turnsGrow ~= -1 then
        status = string.format("%d turns to grow", turnsGrow)
    elseif turnsStarve ~= -1 then
        status = string.format("STARVING, loses pop in %d turns", turnsStarve)
    else
        status = "no growth (stagnant)"
    end
    return string.format("Growth: %+.1f food/t (housing multiplier x%.2f), %s", g:GetFoodSurplus(), g:GetHousingGrowthModifier(), status)
end

-- The tiles the city's citizens work, nearest the city center first, as one
-- line. plot:GetWorkerCount() is what the game's plot tooltip shows as
-- citizens working a tile (PlotToolTip.lua); on a district tile it is the
-- number of specialists. The city center is left out: it is always worked
-- and takes no citizen. The heading compares the citizens found with the
-- population, so citizens without a tile show up as a difference.
local function mcpWorkedTiles(pCity)
    local cx, cy = pCity:GetX(), pCity:GetY()
    local tiles = {}
    local working = 0
    for _, plotId in ipairs(Map.GetCityPlots():GetPurchasedPlots(pCity)) do
        local plot = Map.GetPlotByIndex(plotId)
        local x, y = plot:GetX(), plot:GetY()
        local n = plot:GetWorkerCount()
        if n > 0 and not (x == cx and y == cy) then
            working = working + n
            local text = x .. "," .. y
            local dIdx = plot:GetDistrictType()
            local dInfo = dIdx >= 0 and GameInfo.Districts[dIdx]
            if dInfo then
                text = text .. " (" .. n .. " specialist" .. (n > 1 and "s" or "") .. " in " .. dInfo.DistrictType .. ")"
            end
            tiles[#tiles + 1] = {id = plotId, dist = Map.GetPlotDistance(cx, cy, x, y), text = text}
        end
    end
    table.sort(tiles, function(a, b)
        if a.dist ~= b.dist then return a.dist < b.dist end
        return a.id < b.id
    end)
    local shown = {}
    for i, t in ipairs(tiles) do shown[i] = t.text end
    return "Tiles worked by citizens, x,y (" .. working .. " of " .. pCity:GetPopulation() .. " citizens, city center not listed): "
        .. (#shown > 0 and table.concat(shown, ", ") or "none")
end
