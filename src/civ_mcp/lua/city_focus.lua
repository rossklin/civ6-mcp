-- set_city_focus: set the whole yield focus of a city (InGame context). It is
-- the command part of command_start.lua, which explains start() and report().
-- Placeholders set by cities.build_city_focus:
--   __CITY_ID__   city id
--   __WANTED__    the focus the city should have, {[yield type] = "focused",
--                 "ignored" or "normal"}; a yield that is not in the table
--                 becomes normal
--
-- The request is the one the city panel sends (CityPanel.lua, SetYieldFocus
-- and SetYieldIgnore): PARAM_FLAGS picks the list (0 favored, 1 ignored) and
-- PARAM_DATA0 whether the yield is put on it (1) or taken off it (0). It is
-- not a toggle; the panel reads the current state and sends the opposite.
__LUA_CITY_CITIZENS__
__LUA_COMMAND_COMMON__

local WANTED = __WANTED__
local FAVORED, IGNORED = 0, 1

-- "FOOD focused, GOLD ignored", or "all yields normal". stateOf gives the
-- state of a GameInfo.Yields row.
local function describeFocus(stateOf)
    local out = {}
    for y in GameInfo.Yields() do
        local state = stateOf(y)
        if state ~= "normal" then
            table.insert(out, (y.YieldType:gsub("^YIELD_", "")) .. " " .. state)
        end
    end
    return #out > 0 and table.concat(out, ", ") or "all yields normal"
end

local function wantedState(y) return WANTED[y.YieldType] or "normal" end

local function start()
    for yieldType in pairs(WANTED) do
        if GameInfo.Yields[yieldType] == nil then return nil, "YIELD_NOT_FOUND|" .. yieldType end
    end
    local pCity, refusal = mcpOwnCity(__CITY_ID__)
    if pCity == nil then return nil, refusal end
    local before = { yields = mcpCityYields(pCity) }
    local citizens = pCity:GetCitizens()

    local function request(list, yieldIndex, on)
        local p = {}
        p[CityCommandTypes.PARAM_FLAGS] = list
        p[CityCommandTypes.PARAM_YIELD_TYPE] = yieldIndex
        p[CityCommandTypes.PARAM_DATA0] = on and 1 or 0
        CityManager.RequestCommand(pCity, CityCommandTypes.SET_FOCUS, p)
    end

    -- A yield leaves its old list before it enters the other one, as in the
    -- panel.
    for y in GameInfo.Yields() do
        local want = wantedState(y)
        local favored, ignored = citizens:IsFavoredYield(y.Index), citizens:IsDisfavoredYield(y.Index)
        if favored and want ~= "focused" then request(FAVORED, y.Index, false) end
        if ignored and want ~= "ignored" then request(IGNORED, y.Index, false) end
        if want == "focused" and not favored then request(FAVORED, y.Index, true) end
        if want == "ignored" and not ignored then request(IGNORED, y.Index, true) end
    end
    return before
end

local function report(before)
    local pCity, refusal = mcpOwnCity(__CITY_ID__)
    if pCity == nil then return nil, refusal end
    local citizens = pCity:GetCitizens()
    local wanted = describeFocus(wantedState)
    local now = describeFocus(function(y)
        if citizens:IsFavoredYield(y.Index) then return "focused" end
        if citizens:IsDisfavoredYield(y.Index) then return "ignored" end
        return "normal"
    end)
    if now ~= wanted then
        return nil, "FOCUS_NOT_APPLIED|requested " .. wanted .. ", but the city has " .. now
    end

    -- What the focus did: a yield that changed is shown as "Food 20.0 -> 16.0".
    local yields = {}
    for i, text in ipairs(mcpCityYields(pCity)) do
        local old = before.yields[i]
        if text ~= old then text = old .. " -> " .. text:gsub("^%S+ ", "") end
        yields[i] = text
    end
    return table.concat({
        "FOCUS_SET|" .. now,
        "Yields: " .. table.concat(yields, ", "),
        mcpCityGrowth(pCity),
        mcpWorkedTiles(pCity),
    }, "\n")
end
