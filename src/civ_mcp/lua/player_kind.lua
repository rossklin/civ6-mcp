-- What kind of player a player id names (InGame context).
--
-- This file is a TEMPLATE loaded by build_player_kind_query() in governance.py.
--   __MCP_SENTINEL_TAG__  -> the response sentinel (see _helpers.SENTINEL)
--   __MCP_PLAYER_ID__     -> the player id
--
-- City-states take plain player operations where civilizations need a
-- diplomacy session, so the commands that can go to either ask this first.
--
-- Prints one line: KIND|MAJOR, KIND|CITY_STATE|<name> or KIND|OTHER|<why>.

local me = Game.GetLocalPlayer()
local target = __MCP_PLAYER_ID__

local function kind()
    local p = Players[target]
    if p == nil or not p:IsAlive() then return "OTHER|there is no living player with id " .. target end
    if target == me then return "OTHER|player " .. target .. " is yourself" end
    if p:IsMajor() then return "MAJOR" end
    -- Players 62 (free cities) and 63 (barbarians) are non-major too.
    if target >= 62 or p:IsBarbarian() then
        return "OTHER|player " .. target .. " is not a city-state (free cities or barbarians)"
    end
    if not Players[me]:GetDiplomacy():HasMet(target) then return "OTHER|you have not met player " .. target end
    return "CITY_STATE|" .. Locale.Lookup(PlayerConfigurations[target]:GetCivilizationShortDescription())
end

print("KIND|" .. kind())
print("__MCP_SENTINEL_TAG__")
