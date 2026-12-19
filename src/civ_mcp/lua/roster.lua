-- Every major civ in the game: id, civilization, leader and whether it is
-- alive (GameCore context).
--
-- Template tokens (substituted by build_roster_lua in handoff.py):
--   __MCP_SENTINEL_TAG__ -> the response sentinel (see _helpers.SENTINEL)
--
-- Civs that were never alive (empty slots) are left out; eliminated ones are
-- listed with alive=false.
--
-- Emits one line per civ:
--   CIV|id|civilization|leader|alive

for pid = 0, 63 do
    local p = Players[pid]
    local cfg = PlayerConfigurations[pid]
    if p ~= nil and cfg ~= nil and p:IsMajor() and p:WasEverAlive() then
        local civ = "?"
        local leader = "?"
        pcall(function() civ = Locale.Lookup(cfg:GetCivilizationShortDescription()) end)
        pcall(function() leader = Locale.Lookup(cfg:GetLeaderName()) end)
        print("CIV|" .. pid .. "|" .. tostring(civ) .. "|" .. tostring(leader)
            .. "|" .. tostring(p:IsAlive()))
    end
end
print("__MCP_SENTINEL_TAG__")
