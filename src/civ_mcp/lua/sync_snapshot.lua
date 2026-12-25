-- A few values of the seat's civ that both Lua contexts can read, to see
-- whether InGame has caught up with GameCore.
-- (run once in GameCore and once in InGame; the script is the same)
--
-- Template tokens (substituted by build_sync_snapshot in sync_snapshot.py):
--   __MCP_SENTINEL_TAG__ -> the response sentinel (see _helpers.SENTINEL)
--   __MCP_SEAT__         -> player id of the seat
--
-- Must run with perspective=False: it reports on the real local player.
--
-- InGame learns of changes through the engine's event queue, and a popup of
-- the ExclusivePopupManager holds that queue until it is closed. Until then
-- every InGame read answers with the state from before the held event, see
-- "InGame is behind while a popup holds the event queue" in
-- docs/engine-and-project-notes.md. Read by civ_mcp/ui_sync.py.
--
-- Use only calls that exist in both contexts. Gold and research progress are
-- here because they change on almost every turn; moves, population and
-- buildings because they are what an agent acts on. Unit HP is left out: it
-- was thought to stay old in InGame after combat for the rest of the turn,
-- but it catches up within about a second, so it could be added.
--
-- Emits:
--   SEAT_ACTIVE|bool    whether the seat is the local player with its turn
--                       active. InGame answers true while it is behind.
--   VALUE|name|value    one line per value
--   ERR|message         the script failed; the values are incomplete

local ok, err = pcall(function()
    local seat = __MCP_SEAT__
    local player = Players[seat]
    print("SEAT_ACTIVE|" .. tostring(Game.GetLocalPlayer() == seat and player:IsTurnActive()))

    local function value(name, v)
        if type(v) == "number" then v = string.format("%.2f", v) end
        print("VALUE|" .. name .. "|" .. tostring(v))
    end

    value("gold", player:GetTreasury():GetGoldBalance())
    value("faith", player:GetReligion():GetFaithBalance())
    local techs = player:GetTechs()
    local tech = techs:GetResearchingTech()
    value("current research", tech)
    if tech ~= nil and tech >= 0 then
        value("research progress", techs:GetResearchProgress(tech))
    end
    for _, city in player:GetCities():Members() do
        local id = city:GetID()
        value("city " .. id .. " population", city:GetPopulation())
        local count = 0
        local buildings = city:GetBuildings()
        for row in GameInfo.Buildings() do
            if buildings:HasBuilding(row.Index) then count = count + 1 end
        end
        value("city " .. id .. " buildings", count)
    end
    for _, unit in player:GetUnits():Members() do
        value("unit " .. unit:GetID() .. " moves", unit:GetMovesRemaining())
    end
end)
if not ok then print("ERR|" .. tostring(err)) end
print("__MCP_SENTINEL_TAG__")
