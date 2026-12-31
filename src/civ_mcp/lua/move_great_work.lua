-- Move a great work to another slot, swapping it with the work that is there
-- (InGame context).
--
-- This file is a TEMPLATE loaded by build_move_great_work() in great_works.py.
--   __MCP_SENTINEL_TAG__  the response sentinel (see _helpers.SENTINEL)
--   __MCP_WORK_ID__       the great work's index
--   __MCP_CITY_ID__       our city to move it to
--   __MCP_BUILDING__      the building type there, as a quoted Lua string
--   __MCP_SLOT__          the slot of that building, from 0
--   LUA_GAME_TEXT         mcpCleanText / mcpLocText (see _helpers.lua_game_text)
--   LUA_GREAT_WORKS       the shared great work rules (great_works_common.lua)
--
-- Sends the request of the game's Great Works screen (GreatWorksOverview.lua,
-- MoveGreatWork). The engine gives no reason when it drops one, so the
-- screen's rules are checked first. The effect is NOT visible in this script:
-- the caller confirms it with great_work_move_status.lua.
--
-- Output, one line:
--   OK:MOVE_REQUESTED|<work>|<from city id>|<from building>|<from slot>|<from label>|<to label>|<swapped work's id or -1>|<swapped work>
--   ERR:<CODE>|<reason>
__LUA_GAME_TEXT__
__LUA_GREAT_WORKS__
local function run()
    local me = Game.GetLocalPlayer()
    local workId, cityId, slot = __MCP_WORK_ID__, __MCP_CITY_ID__, __MCP_SLOT__
    local buildingType = __MCP_BUILDING__

    local src, from = nil, nil
    for _, b in ipairs(gwAllBuildings()) do
        for _, s in ipairs(b.slots) do
            if s.work ~= nil and s.work.index == workId then src, from = b, s end
        end
    end
    if src == nil then
        return "ERR:WORK_NOT_FOUND|None of your slots holds a great work with id " .. workId
            .. ". Use the [id:N] shown in the Great Works section."
    end

    local city = CityManager.GetCity(me, cityId)
    if city == nil or city:GetID() ~= cityId then
        return "ERR:CITY_NOT_FOUND|You have no city with id " .. cityId .. "."
    end
    local row = GameInfo.Buildings[buildingType]
    local dst = row ~= nil and gwReadBuilding(city, row) or nil
    if dst == nil then
        return "ERR:NO_SLOTS|" .. mcpLocText(city:GetName()) .. " has no " .. buildingType .. " with great work slots."
    end
    local to = dst.slots[slot + 1]
    if to == nil then
        return "ERR:SLOT_NOT_FOUND|" .. dst.label .. " has slots 0 to " .. (dst.numSlots - 1) .. "."
    end
    if to.work ~= nil and to.work.index == workId then
        return "ERR:ALREADY_THERE|" .. from.work.name .. " is already in that slot."
    end
    local code, reason = gwMoveError(src, from, dst, to)
    if code ~= nil then return "ERR:" .. code .. "|" .. reason end

    local params = {}
    params[PlayerOperations.PARAM_PLAYER_ONE] = me
    params[PlayerOperations.PARAM_CITY_SRC] = src.cityId
    params[PlayerOperations.PARAM_CITY_DEST] = dst.cityId
    params[PlayerOperations.PARAM_BUILDING_SRC] = src.row.Index
    params[PlayerOperations.PARAM_BUILDING_DEST] = dst.row.Index
    params[PlayerOperations.PARAM_GREAT_WORK_INDEX] = workId
    params[PlayerOperations.PARAM_SLOT] = slot
    UI.RequestPlayerOperation(me, PlayerOperations.MOVE_GREAT_WORK, params)

    return table.concat({
        "OK:MOVE_REQUESTED", from.work.name,
        src.cityId, src.row.BuildingType, from.slot,
        src.label .. " slot " .. from.slot, dst.label .. " slot " .. slot,
        to.work and to.work.index or -1, to.work and to.work.name or "",
    }, "|")
end

local ok, res = pcall(run)
if ok then
    print(res)
else
    print("ERR:MOVE_GREAT_WORK_FAILED|" .. mcpCleanText(res))
end
print("__MCP_SENTINEL_TAG__")
