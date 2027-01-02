-- resolve_city_capture: decide what happens to a city that was conquered or
-- that joined us through loyalty (InGame context). It is the command part of
-- command_start.lua, which explains start() and report().
--   __MCP_CHOICE__   quoted: keep, reject, raze, liberate_founder or
--                    liberate_previous (set by cities.build_resolve_city_capture)
--
-- The request is the one of the game's own screens (RazeCity.lua for a
-- conquered city, DisloyalCityChooser.lua for a disloyal one).

local me = Game.GetLocalPlayer()
local CHOICE = __MCP_CHOICE__
local DIRECTIVES = {
    keep = CityDestroyDirectives.KEEP,
    reject = CityDestroyDirectives.REJECT,
    raze = CityDestroyDirectives.RAZE,
    liberate_founder = CityDestroyDirectives.LIBERATE_FOUNDER,
    liberate_previous = CityDestroyDirectives.LIBERATE_PREVIOUS_OWNER,
}

-- The city that waits for a decision, and how we got it; nil without one.
local function pendingCity()
    local cities = Players[me]:GetCities()
    local city = cities:GetNextRebelledCity()
    if city ~= nil then return city, "rebelled" end
    return cities:GetNextCapturedCity(), "captured"
end

local function start()
    local directive = DIRECTIVES[CHOICE]
    if directive == nil then
        return nil, "INVALID_ACTION|Valid actions: keep, reject, raze, liberate_founder, liberate_previous"
    end
    local city, source = pendingCity()
    if city == nil then
        return nil, "NO_PENDING_CITY|No rebelled or captured city pending decision"
    end
    local name = Locale.Lookup(city:GetName())
    local params = {}
    params[UnitOperationTypes.PARAM_FLAGS] = directive
    if not CityManager.CanStartCommand(city, CityCommandTypes.DESTROY, params) then
        return nil, "CANNOT_" .. CHOICE:upper() .. "|Cannot " .. CHOICE .. " " .. name .. " (CanStartCommand returned false)"
    end
    -- The city may be gone afterwards, so its description is kept.
    local before = {
        id = city:GetID(), x = city:GetX(), y = city:GetY(), name = name,
        text = name .. " (pop " .. city:GetPopulation() .. ", id:" .. city:GetID() .. ", " .. source .. ")",
    }
    CityManager.RequestCommand(city, CityCommandTypes.DESTROY, params)
    return before
end

local function report(before)
    local nextCity = pendingCity()
    if nextCity ~= nil and nextCity:GetID() == before.id then
        return nil, "NOT_RESOLVED|The game accepted the order, but " .. before.name .. " still waits for a decision."
    end
    local text = CHOICE:upper() .. "|" .. before.text
    local city = CityManager.GetCityAt(before.x, before.y)
    if city == nil then
        text = text .. "|the city is gone"
    elseif city:GetOwner() ~= me then
        local cfg = PlayerConfigurations[city:GetOwner()]
        text = text .. "|now belongs to " .. (cfg and Locale.Lookup(cfg:GetCivilizationShortDescription()) or ("player " .. city:GetOwner()))
    end
    if nextCity ~= nil then
        text = text .. "|" .. Locale.Lookup(nextCity:GetName()) .. " also waits for a decision"
    end
    return text
end
