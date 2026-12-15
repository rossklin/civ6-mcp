-- Read the diary's game id and the current game turn (GameCore context).
--
-- This file is a TEMPLATE loaded by build_diary_key_query() in lua/diary.py,
-- which replaces __MCP_NEW_GAME_ID__ (a quoted Lua string: the id to store
-- if the game has none yet) and the sentinel tag.
--
-- The id is a game property, which the game writes into its save files, so
-- every save of one game has the same id, and a different game has another.
-- Game:SetProperty only exists in the gameplay context, not in InGame.
--
-- Prints DIARYKEY|<id>|<1 if created now, else 0>|<game turn> or ERR:...

local key = "CIVMCP_GAME_ID"
local ok, id = pcall(function() return Game:GetProperty(key) end)
if not ok then
    print("ERR:GET_PROPERTY|" .. tostring(id))
    print("__MCP_SENTINEL_TAG__")
    return
end

local created = 0
if id == nil then
    local okSet, errSet = pcall(function() Game:SetProperty(key, __MCP_NEW_GAME_ID__) end)
    if not okSet then
        print("ERR:SET_PROPERTY|" .. tostring(errSet))
        print("__MCP_SENTINEL_TAG__")
        return
    end
    id = Game:GetProperty(key)
    if id == nil then
        print("ERR:SET_PROPERTY|the property is still unset after SetProperty")
        print("__MCP_SENTINEL_TAG__")
        return
    end
    created = 1
end

print("DIARYKEY|" .. tostring(id) .. "|" .. created .. "|" .. Game.GetCurrentGameTurn())
print("__MCP_SENTINEL_TAG__")
