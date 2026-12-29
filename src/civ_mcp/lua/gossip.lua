---@diagnostic disable: lowercase-global
-- Gossip about every other civilization from the previous turn (InGame
-- context), as ready-to-show text: the Gossip section of get_full_game_state.
--
-- This file is a TEMPLATE loaded by build_gossip_query() in diplomacy.py.
-- The game text placeholder brings mcpLocText (see _helpers.lua_game_text).
--   __MCP_SENTINEL_TAG__  -> the response sentinel (see _helpers.SENTINEL)
--
-- The entries are those of the game's gossip report (ReportScreen.lua,
-- AddGossipForTarget), for every major civ we have met:
--   { text (localized), turn, GameInfo.Gossips index, player it is about }
--
-- The engine gives out a turn's gossip only once that turn is over
-- (live-verified, see docs/engine-and-project-notes.md). So the previous
-- turn's entries are exactly what is new since our last turn, and what has
-- happened earlier in the current turn is listed on the next one.
--
-- Output, civs without gossip left out:
--   Rome [player 2]:
--     T85: <the game's text>
-- or a single line when there is none. A failed read prints an MCP_TRACE| line
-- (logged by the server) and a line that tells the agent.

__LUA_GAME_TEXT__
local me = Game.GetLocalPlayer()
local previousTurn = Game.GetCurrentGameTurn() - 1
local listed = false

local ok, err = pcall(function()
    local diplo = Players[me]:GetDiplomacy()
    for pid = 0, PlayerManager.GetWasEverAliveCount() - 1 do
        local player = Players[pid]
        if pid ~= me and player ~= nil and player:IsMajor() and diplo:HasMet(pid) then
            local lines = {}
            -- The list starts at index 0. The game's ipairs includes that
            -- entry, unlike standard Lua's, but # does not count it.
            for _, entry in ipairs(Game.GetGossipManager():GetRecentVisibleGossipStrings(previousTurn, me, pid)) do
                lines[#lines + 1] = "  T" .. entry[2] .. ": " .. mcpCleanText(entry[1])
            end
            if #lines > 0 then
                listed = true
                print(mcpLocText(PlayerConfigurations[pid]:GetCivilizationShortDescription())
                    .. " [player " .. pid .. "]:")
                print(table.concat(lines, "\n"))
            end
        end
    end
end)

if not ok then
    print("MCP_TRACE|" .. mcpCleanText(err))
    print("The gossip could not be read completely; some may be missing here.")
elseif not listed then
    print("No gossip from the previous turn.")
end
print("__MCP_SENTINEL_TAG__")
