-- Natural disasters in progress and the tiles they affect (InGame context),
-- as ready-to-show text: the Active Disasters section of get_full_game_state.
--
-- This file is a TEMPLATE loaded by build_disasters_query() in map.py.
-- The game text placeholder brings mcpLocText (see _helpers.lua_game_text).
--   __MCP_SENTINEL_TAG__  -> the response sentinel (see _helpers.SENTINEL)
--
-- Droughts and storms are read per tile with the calls of the game's plot
-- tooltip (PlotTooltip_Expansion2.lua), and grouped by the event id that
-- NaturalDisasterPopup.lua uses. Burning woods and rainforest are features
-- of the tile. Like the tooltip, this covers every revealed tile, also in fog.
-- Floods and eruptions are over at once and leave no affected area to list.
--
-- Output: one line per drought or storm, and one per kind of burning feature:
--   Major Drought (4 more turns): (7,10) Chicago, (7,11) Chicago [your BUILDER]
-- A tile of ours is followed by the name of its city. When nothing is in
-- progress a single line says so. A failed read prints an MCP_TRACE| line
-- (logged by the server) and a line that tells the agent.

__LUA_GAME_TEXT__
local me = Game.GetLocalPlayer()
local vis = PlayersVisibility[me]

local BURNING = { FEATURE_BURNING_FOREST = true, FEATURE_BURNING_JUNGLE = true }

local events = {}      -- in the order found: { title = ..., tiles = {...} }
local eventByKey = {}

local function addTile(key, makeTitle, text)
    local event = eventByKey[key]
    if event == nil then
        event = { title = makeTitle(), tiles = {} }
        eventByKey[key] = event
        events[#events + 1] = event
    end
    event.tiles[#event.tiles + 1] = text
end

local ok, err = pcall(function()
    local myUnits = {}
    for _, u in Players[me]:GetUnits():Members() do
        local idx = Map.GetPlotIndex(u:GetX(), u:GetY())
        local info = GameInfo.Units[u:GetType()]
        local name = info and info.UnitType:gsub("^UNIT_", "") or "UNKNOWN"
        if idx ~= nil then
            myUnits[idx] = myUnits[idx] and (myUnits[idx] .. ", " .. name) or name
        end
    end

    local function tileText(plot)
        local text = "(" .. plot:GetX() .. "," .. plot:GetY() .. ")"
        if plot:GetOwner() == me then
            local city = Cities.GetPlotPurchaseCity(plot)
            if city ~= nil then text = text .. " " .. mcpLocText(city:GetName()) end
        end
        local units = myUnits[plot:GetIndex()]
        if units ~= nil then text = text .. " [your " .. units .. "]" end
        return text
    end

    for i = 0, Map.GetPlotCount() - 1 do
        if vis:IsRevealed(i) then
            local plot = Map.GetPlotByIndex(i)
            local x, y = plot:GetX(), plot:GetY()

            -- GameClimate exists with Gathering Storm only
            if GameClimate ~= nil then
                local drought = GameClimate.GetActiveDroughtTypeAtPlot(plot)
                if drought ~= -1 then
                    addTile("D" .. tostring(GameClimate.GetActiveDroughtIDAtPlot(x, y)), function()
                        -- "{1_DroughtName} ({2_Turns} more turns)"
                        return mcpCleanText(Locale.Lookup("LOC_DROUGHT_TOOLTIP_STRING",
                            GameInfo.RandomEvents[drought].Name, GameClimate.GetDroughtTurnsAtPlot(plot)))
                    end, tileText(plot))
                end
                local storm = GameClimate.GetActiveStormTypeAtPlot(plot)
                if storm ~= -1 then
                    addTile("S" .. tostring(GameClimate.GetActiveStormIDAtPlot(x, y)), function()
                        return mcpLocText(GameInfo.RandomEvents[storm].Name)
                    end, tileText(plot))
                end
            end

            local featureIdx = plot:GetFeatureType()
            local feature = featureIdx >= 0 and GameInfo.Features[featureIdx] or nil
            if feature ~= nil and BURNING[feature.FeatureType] then
                addTile(feature.FeatureType, function()
                    return mcpLocText(feature.Name)
                end, tileText(plot))
            end
        end
    end
end)

for _, event in ipairs(events) do
    print(event.title .. ": " .. table.concat(event.tiles, ", "))
end
if not ok then
    print("MCP_TRACE|" .. mcpCleanText(err))
    print("The disasters could not be read completely; some may be missing here.")
elseif #events == 0 then
    print("No drought, storm or fire on the tiles you have revealed.")
end
print("__MCP_SENTINEL_TAG__")
