-- Builder tasks (InGame context): the game's own improvement recommendations.
--
-- This file is a TEMPLATE loaded by build_builder_tasks_query() in units.py.
-- __MCP_SENTINEL_TAG__ is replaced with the response sentinel.
-- The game text placeholder brings mcpCleanText (see _helpers.lua_game_text).
--
-- The recommendations are the ones the game shows as icons on the map when
-- a builder is selected (WorldViewIconsManager.lua,
-- AddImprovementRecommendationsForCity): for a city,
-- city:GetCityAI():GetImprovementRecommendationsForBuilder(unitComponentID)
-- returns entries {ImprovementLocation = plot index, ImprovementHash,
-- ImprovementScore}. Live-verified T86: three entries per city, the same for
-- every builder wherever it stands, and for any of our cities (the UI only
-- asks for the city the builder is in). Because they come from the engine
-- they respect tech requirements and hidden resources. The call needs a
-- builder unit, so nothing is recommended when we have none.
--
-- The message is the UI's own tooltip text
-- (LOC_TOOLTIP_IMPROVEMENT_RECOMMENDATION, "Recommended Improvement: X").
--
-- The engine does not recommend repairs (live-verified T91-T93: a pillaged
-- Farm and Quarry were never listed, with or without enemy units near, and
-- the native UI showed no icon for them either). So our pillaged
-- improvements are found by reading the plots we own, and emitted as TASK
-- lines with the pillaged flag set and the improvement's name as message.
--
-- Output:
--   TASK|x,y|message|IMPROVEMENT_TYPE|pillaged(0/1)|city|nearestBuilderId|distance|droughtTurns
--     pillaged 0: an engine recommendation, message is the tooltip text
--     pillaged 1: a pillaged improvement of ours, message is its name
--     droughtTurns: turns left of a drought that blocks the task, else -1
--   BUILDER|id|x,y|charges|moves
--   WARN:...           (logged by the parser)

__LUA_GAME_TEXT__
local me = Game.GetLocalPlayer()

-- Text made safe for the pipe-delimited reply.
local clean = mcpCleanText

-- All builders with charges
local builders = {}
local askUnit = nil  -- any builder: the engine call needs one
for _, u in Players[me]:GetUnits():Members() do
    local entry = GameInfo.Units[u:GetType()]
    if entry and entry.UnitType == "UNIT_BUILDER" and u:GetBuildCharges() > 0 then
        local bx, by = u:GetX(), u:GetY()
        if bx ~= -9999 then
            table.insert(builders, {id=u:GetID(), x=bx, y=by, charges=u:GetBuildCharges(), moves=u:GetMovesRemaining()})
            if askUnit == nil then askUnit = u end
        end
    end
end

-- Nearest builder to a tile: id and distance, -1 and 999 when we have none.
local function nearestBuilder(px, py)
    local nearId, nearDist = -1, 999
    for _, b in ipairs(builders) do
        local d = Map.GetPlotDistance(b.x, b.y, px, py)
        if d < nearDist then nearDist = d; nearId = b.id end
    end
    return nearId, nearDist
end

-- Turns left of a drought that blocks building or repairing the improvement
-- on this tile, -1 when none does. The engine refuses it with "This
-- improvement cannot be built/repaired while a drought is in progress."; the
-- improvements are taken to be the ones the drought pillages (farms, camps,
-- pastures, plantations, ...), so a mine is not marked.
local function droughtTurns(plot, improvementType)
    local turns = -1
    if GameClimate == nil then return turns end  -- Gathering Storm only
    local ok, err = pcall(function()
        local drought = GameClimate.GetActiveDroughtTypeAtPlot(plot)
        if drought == -1 then return end
        local eventType = GameInfo.RandomEvents[drought].RandomEventType
        for row in GameInfo.RandomEvent_PillagedImprovements() do
            if row.RandomEventType == eventType and row.ImprovementType == improvementType then
                turns = GameClimate.GetDroughtTurnsAtPlot(plot)
                return
            end
        end
    end)
    if not ok then
        print("WARN:TASK_DROUGHT|" .. plot:GetX() .. "," .. plot:GetY() .. "|" .. clean(err))
    end
    return turns
end

-- Pillaged improvements on our plots (listed whether or not we have a builder).
for i = 0, Map.GetPlotCount() - 1 do
    local plot = Map.GetPlotByIndex(i)
    if plot ~= nil and plot:GetOwner() == me and plot:GetImprovementType() >= 0 then
        local ok, err = pcall(function()
            if not plot:IsImprovementPillaged() then return end
            local info = GameInfo.Improvements[plot:GetImprovementType()]
            if info == nil then return end
            local cityName = "?"
            local city = Cities.GetPlotPurchaseCity(plot)
            if city ~= nil then cityName = clean(Locale.Lookup(city:GetName())) end
            local px, py = plot:GetX(), plot:GetY()
            local nearId, nearDist = nearestBuilder(px, py)
            print("TASK|" .. px .. "," .. py .. "|" .. clean(Locale.Lookup(info.Name)) .. "|" .. info.ImprovementType .. "|1|" .. cityName .. "|" .. nearId .. "|" .. nearDist .. "|" .. droughtTurns(plot, info.ImprovementType))
        end)
        if not ok then
            print("WARN:TASK_PILLAGED|" .. plot:GetX() .. "," .. plot:GetY() .. "|" .. clean(err))
        end
    end
end

if askUnit ~= nil then
    local seen = {}
    for _, city in Players[me]:GetCities():Members() do
        local cityName = clean(Locale.Lookup(city:GetName()))
        local ok, err = pcall(function()
            local cityAI = city:GetCityAI()
            if cityAI == nil then
                print("WARN:TASK_CITY|" .. cityName .. "|no city AI")
                return
            end
            local list = cityAI:GetImprovementRecommendationsForBuilder(askUnit:GetComponentID())
            if list == nil then return end
            for _, rec in pairs(list) do
                local plotIdx = rec.ImprovementLocation
                local plot = plotIdx ~= nil and Map.GetPlotByIndex(plotIdx) or nil
                local info = GameInfo.Improvements[rec.ImprovementHash]
                if plot == nil or info == nil then
                    print("WARN:TASK_ENTRY|" .. cityName .. "|unknown plot or improvement: " .. tostring(plotIdx) .. " / " .. tostring(rec.ImprovementHash))
                elseif not seen[plotIdx] then
                    seen[plotIdx] = true
                    local px, py = plot:GetX(), plot:GetY()
                    local msg = clean(Locale.Lookup("LOC_TOOLTIP_IMPROVEMENT_RECOMMENDATION", info.Name))
                    local nearId, nearDist = nearestBuilder(px, py)
                    print("TASK|" .. px .. "," .. py .. "|" .. msg .. "|" .. info.ImprovementType .. "|0|" .. cityName .. "|" .. nearId .. "|" .. nearDist .. "|" .. droughtTurns(plot, info.ImprovementType))
                end
            end
        end)
        if not ok then
            print("WARN:TASK_CITY|" .. cityName .. "|" .. clean(err))
        end
    end
end

for _, b in ipairs(builders) do
    print("BUILDER|" .. b.id .. "|" .. b.x .. "," .. b.y .. "|" .. b.charges .. "|" .. string.format("%.1f", b.moves))
end
print("__MCP_SENTINEL_TAG__")
