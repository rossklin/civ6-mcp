-- Has an assign_governor request taken effect? (InGame context)
--
-- This file is a TEMPLATE loaded by build_governor_assignment_status() in
-- governance.py.
--   __MCP_SENTINEL_TAG__   the response sentinel (see _helpers.SENTINEL)
--   __MCP_GOVERNOR_TYPE__  the governor type as a quoted Lua string
--   __MCP_CITY_OWNER__     owner of the city the governor was sent to
--   __MCP_CITY_ID__        that city's id
--   LUA_GAME_TEXT          mcpCleanText / mcpLocText (see _helpers.lua_game_text)
--
-- City ids repeat across players, so owner and id are compared together.
--
-- Output, one line:
--   GOV_THERE|<turns until established>
--   GOV_ELSEWHERE|<city name, or "no city">
--   ERR:GOVERNOR_STATUS_FAILED|<reason>
__LUA_GAME_TEXT__
local function run()
    local gov = GameInfo.Governors[__MCP_GOVERNOR_TYPE__]
    local g = Players[Game.GetLocalPlayer()]:GetGovernors():GetGovernor(gov.Hash)
    local city = g:GetAssignedCity()
    if city == nil then return "GOV_ELSEWHERE|no city" end
    if city:GetOwner() ~= __MCP_CITY_OWNER__ or city:GetID() ~= __MCP_CITY_ID__ then
        return "GOV_ELSEWHERE|" .. mcpLocText(city:GetName())
    end
    if g:IsEstablished() then return "GOV_THERE|0" end
    -- GetTurnsToEstablish is the full time, as in the game's GovernorSupport.lua.
    return "GOV_THERE|" .. (g:GetTurnsToEstablish() - g:GetTurnsOnSite())
end

local ok, res = pcall(run)
if ok then
    print(res)
else
    print("ERR:GOVERNOR_STATUS_FAILED|" .. mcpCleanText(res))
end
print("__MCP_SENTINEL_TAG__")
