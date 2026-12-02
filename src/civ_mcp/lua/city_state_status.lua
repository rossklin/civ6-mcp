-- State of our relation with one city-state, read after a city-state
-- operation to confirm it took effect (InGame context: diplomacy state is
-- fresh there, see docs/engine-and-project-notes.md).
--
-- This file is a TEMPLATE loaded by build_city_state_status() in
-- governance.py. Tags substituted before the Lua is sent to the game:
--   __MCP_SENTINEL_TAG__  -> the response sentinel (see _helpers.SENTINEL)
--   __MCP_PLAYER_ID__     -> the city-state's player id
--
-- Output:
--   CSSTATE|<at war 0/1>|<levy turn counter, -1 = no levy>|<levy turn limit>|<our gold>
--   LEVIED|<unit id>|<UNIT_TYPE>|<x>|<y>     one per unit of ours whose
--                                            original owner is the city-state
--   ERR:CITY_STATE_STATUS_FAILED|<reason>

local me = Game.GetLocalPlayer()
local target = __MCP_PLAYER_ID__

local ok, err = pcall(function()
    local csInfluence = Players[target]:GetInfluence()
    local atWar = Players[me]:GetDiplomacy():IsAtWarWith(target) and "1" or "0"
    local counter = csInfluence:GetLevyTurnCounter()
    if counter == nil then counter = -1 end
    print("CSSTATE|" .. atWar .. "|" .. counter .. "|" .. csInfluence:GetLevyTurnLimit() .. "|" .. math.floor(Players[me]:GetTreasury():GetGoldBalance()))
    for _, u in Players[me]:GetUnits():Members() do
        if u:GetX() ~= -9999 and u:GetOriginalOwner() == target then
            local info = GameInfo.Units[u:GetType()]
            print("LEVIED|" .. u:GetID() .. "|" .. (info and info.UnitType or "UNKNOWN") .. "|" .. u:GetX() .. "|" .. u:GetY())
        end
    end
end)
if not ok then print("ERR:CITY_STATE_STATUS_FAILED|" .. tostring(err):gsub("|", "/")) end
print("__MCP_SENTINEL_TAG__")
