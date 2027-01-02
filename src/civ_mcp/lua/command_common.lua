-- Shared lookups of the commands (InGame context), substituted for a
-- template's LUA_COMMAND_COMMON placeholder line (see
-- _helpers.lua_command_common). They return nil and a refusal when nothing is
-- found, which start() can return as it is (see command_start.lua).

-- Our unit with this id. The engine resolves an id by its low bits only
-- (GetUnit(me, 0) returns the unit whose real id is 589824), so the id that
-- comes back must be checked. A unit at x = -9999 is dead and about to be
-- removed.
local function mcpOwnUnit(unitId)
    local unit = UnitManager.GetUnit(Game.GetLocalPlayer(), unitId)
    if unit == nil or unit:GetID() ~= unitId or unit:GetX() == -9999 then
        return nil, "UNIT_NOT_FOUND|You have no unit with id " .. unitId
            .. ". Use the [id:N] value shown for the unit in the Units section of get_full_game_state."
    end
    return unit
end

-- Our city with this id.
local function mcpOwnCity(cityId)
    local city = CityManager.GetCity(Game.GetLocalPlayer(), cityId)
    if city == nil or city:GetID() ~= cityId then
        return nil, "CITY_NOT_FOUND|You have no city with id " .. cityId
            .. ". Use the id shown in the Cities section of get_full_game_state."
    end
    return city
end

-- Our gold, or our faith.
local function mcpBalance(isFaith)
    local player = Players[Game.GetLocalPlayer()]
    if isFaith then return player:GetReligion():GetFaithBalance() end
    return player:GetTreasury():GetGoldBalance()
end
