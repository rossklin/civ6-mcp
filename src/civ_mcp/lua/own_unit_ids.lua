-- Ids of the local player's units (GameCore context).
--
-- This file is a TEMPLATE loaded by build_own_unit_ids_query() in units.py.
-- Tags substituted before the Lua is sent to the game:
--   __MCP_SENTINEL_TAG__  -> the response sentinel (see _helpers.SENTINEL)
--
-- Emits one UNITID|id|UNIT_TYPE|x|y line per unit that is on the map.
-- Compared before and after an action to find the unit it created.
local me = Game.GetLocalPlayer()
for _, u in Players[me]:GetUnits():Members() do
    local x, y = u:GetX(), u:GetY()
    if x ~= -9999 then
        local info = GameInfo.Units[u:GetType()]
        print("UNITID|" .. u:GetID() .. "|" .. (info and info.UnitType or "UNKNOWN") .. "|" .. x .. "|" .. y)
    end
end
print("__MCP_SENTINEL_TAG__")
