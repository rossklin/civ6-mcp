-- The yield focus of a city (InGame context): set it, or only read it.
-- Placeholders set by cities.py:
--   __CITY_ID__   city id
--   __WANTED__    nil to only read the city, else the whole focus it should
--                 have, {[yield type] = "focused" or "ignored"}; a yield that
--                 is not in the table becomes normal
-- Prints one ERR: line, or the city as it is before the request (a request
-- takes effect later, so the caller reads the city again):
--   FOCUS|<favored yields, comma separated>|<ignored yields>
--   YIELDS|Food 20.0|Prod 20.8|...
--   TXT|<line for the reader>     growth and worked tiles, or a WARNING when
--                                 the yields, growth or tiles cannot be read
--
-- The request is the one the city panel sends (CityPanel.lua, SetYieldFocus
-- and SetYieldIgnore): PARAM_FLAGS picks the list (0 favored, 1 ignored) and
-- PARAM_DATA0 whether the yield is put on it (1) or taken off it (0). It is
-- not a toggle; the panel reads the current state and sends the opposite.
__LUA_CITY_CITIZENS__

local WANTED = __WANTED__
local FAVORED, IGNORED = 0, 1

local function describe(pCity)
    local favored, ignored = mcpCityFocus(pCity)
    local lines = {"FOCUS|" .. favored .. "|" .. ignored}
    local ok, err = pcall(function()
        local yields = "YIELDS|" .. table.concat(mcpCityYields(pCity), "|")
        local growth, tiles = mcpCityGrowth(pCity), mcpWorkedTiles(pCity)
        lines[2], lines[3], lines[4] = yields, "TXT|" .. growth, "TXT|" .. tiles
    end)
    if not ok then lines[2] = "TXT|WARNING: the city's yields and worked tiles could not be read: " .. tostring(err) end
    return lines
end

local function run()
    local pCity = CityManager.GetCity(Game.GetLocalPlayer(), __CITY_ID__)
    if pCity == nil then return {"ERR:CITY_NOT_FOUND"} end
    if WANTED == nil then return describe(pCity) end

    for yieldType in pairs(WANTED) do
        if GameInfo.Yields[yieldType] == nil then return {"ERR:YIELD_NOT_FOUND|" .. yieldType} end
    end
    local before = describe(pCity)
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
        local want = WANTED[y.YieldType]
        local favored, ignored = citizens:IsFavoredYield(y.Index), citizens:IsDisfavoredYield(y.Index)
        if favored and want ~= "focused" then request(FAVORED, y.Index, false) end
        if ignored and want ~= "ignored" then request(IGNORED, y.Index, false) end
        if want == "focused" and not favored then request(FAVORED, y.Index, true) end
        if want == "ignored" and not ignored then request(IGNORED, y.Index, true) end
    end
    return before
end

for _, line in ipairs(run()) do print(line) end
print("__MCP_SENTINEL_TAG__")
