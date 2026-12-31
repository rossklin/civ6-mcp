-- Has a move_great_work request taken effect? (InGame context)
--
-- This file is a TEMPLATE loaded by build_great_work_move_status() in
-- great_works.py.
--   __MCP_SENTINEL_TAG__  the response sentinel (see _helpers.SENTINEL)
--   __MCP_PLACES__        the source and the destination slot, as a Lua list
--                         of {city = id, building = "TYPE", slot = n}
--   LUA_GAME_TEXT         mcpCleanText / mcpLocText (see _helpers.lua_game_text)
--   LUA_GREAT_WORKS       the shared great work rules (great_works_common.lua)
--
-- Output:
--   SLOTS|<work id in the source slot or -1>|<work id in the destination slot or -1>
--   THEME|<text>    for each of the two buildings, once when they are the same
--   ERR:MOVE_STATUS_FAILED|<reason>
__LUA_GAME_TEXT__
__LUA_GREAT_WORKS__
local function run()
    local lines, ids, seen = {}, {}, {}
    for _, place in ipairs(__MCP_PLACES__) do
        local city = CityManager.GetCity(Game.GetLocalPlayer(), place.city)
        local b = gwReadBuilding(city, GameInfo.Buildings[place.building])
        local work = b.slots[place.slot + 1].work
        table.insert(ids, work and work.index or -1)
        if not seen[b.label] then
            seen[b.label] = true
            table.insert(lines, "THEME|" .. b.label .. ": " .. gwThemeText(b, gwTheme(b)))
        end
    end
    table.insert(lines, 1, "SLOTS|" .. table.concat(ids, "|"))
    return lines
end

-- One print per line: a multi-line print reaches the caller as one string.
local ok, res = pcall(run)
if ok then
    for _, line in ipairs(res) do print(line) end
else
    print("ERR:MOVE_STATUS_FAILED|" .. mcpCleanText(res))
end
print("__MCP_SENTINEL_TAG__")
