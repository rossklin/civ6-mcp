-- move_great_work: move a great work to another slot, swapping it with the work
-- that is there (InGame context). It is the command part of command_start.lua,
-- which explains start() and report().
--
-- This file is a TEMPLATE loaded by build_move_great_work() in great_works.py.
--   __MCP_WORK_ID__       the great work's index
--   __MCP_CITY_ID__       our city to move it to
--   __MCP_BUILDING__      the building type there, as a quoted Lua string
--   __MCP_SLOT__          the slot of that building, from 0
--   LUA_GAME_TEXT         mcpCleanText / mcpLocText (see _helpers.lua_game_text)
--   LUA_GREAT_WORKS       the shared great work rules (great_works_common.lua)
--   LUA_COMMAND_COMMON    the shared lookups (command_common.lua)
--
-- Sends the request of the game's Great Works screen (GreatWorksOverview.lua,
-- MoveGreatWork). The engine gives no reason when it drops one, so the
-- screen's rules are checked first.
__LUA_GAME_TEXT__
__LUA_GREAT_WORKS__
__LUA_COMMAND_COMMON__

local me = Game.GetLocalPlayer()
local workId, slot = __MCP_WORK_ID__, __MCP_SLOT__
local buildingType = __MCP_BUILDING__

local function start()
    local src, from = nil, nil
    for _, b in ipairs(gwAllBuildings()) do
        for _, s in ipairs(b.slots) do
            if s.work ~= nil and s.work.index == workId then src, from = b, s end
        end
    end
    if src == nil then
        return nil, "WORK_NOT_FOUND|None of your slots holds a great work with id " .. workId
            .. ". Use the [id:N] shown in the Great Works section."
    end

    local city, refusal = mcpOwnCity(__MCP_CITY_ID__)
    if city == nil then return nil, refusal end
    local row = GameInfo.Buildings[buildingType]
    local dst = row ~= nil and gwReadBuilding(city, row) or nil
    if dst == nil then
        return nil, "NO_SLOTS|" .. mcpLocText(city:GetName()) .. " has no " .. buildingType .. " with great work slots."
    end
    local to = dst.slots[slot + 1]
    if to == nil then
        return nil, "SLOT_NOT_FOUND|" .. dst.label .. " has slots 0 to " .. (dst.numSlots - 1) .. "."
    end
    if to.work ~= nil and to.work.index == workId then
        return nil, "ALREADY_THERE|" .. from.work.name .. " is already in that slot."
    end
    local code, reason = gwMoveError(src, from, dst, to)
    if code ~= nil then return nil, code .. "|" .. reason end

    local before = {
        work = from.work.name, swapped = to.work,
        from = { cityId = src.cityId, row = src.row, slot = from.slot },
        to = { cityId = dst.cityId, row = dst.row, slot = slot },
    }
    local params = {}
    params[PlayerOperations.PARAM_PLAYER_ONE] = me
    params[PlayerOperations.PARAM_CITY_SRC] = src.cityId
    params[PlayerOperations.PARAM_CITY_DEST] = dst.cityId
    params[PlayerOperations.PARAM_BUILDING_SRC] = src.row.Index
    params[PlayerOperations.PARAM_BUILDING_DEST] = dst.row.Index
    params[PlayerOperations.PARAM_GREAT_WORK_INDEX] = workId
    params[PlayerOperations.PARAM_SLOT] = slot
    UI.RequestPlayerOperation(me, PlayerOperations.MOVE_GREAT_WORK, params)
    return before
end

-- The building of a place as it is now, and the id of the work in its slot, -1
-- for none.
local function readPlace(place)
    local b = gwReadBuilding(CityManager.GetCity(me, place.cityId), place.row)
    local work = b.slots[place.slot + 1].work
    return b, work and work.index or -1
end

local function report(before)
    local src, atSource = readPlace(before.from)
    local dst, atTarget = readPlace(before.to)
    local target = dst.label .. " slot " .. before.to.slot
    if atTarget ~= workId or atSource ~= (before.swapped and before.swapped.index or -1) then
        return nil, "NOT_MOVED|" .. before.work .. " was ordered to " .. target .. ", but the game does not show it there."
    end
    local text = "MOVED|" .. before.work .. " is now in " .. target
    if before.swapped then
        text = text .. ", and " .. before.swapped.name .. " is in " .. src.label .. " slot " .. before.from.slot
    end
    text = text .. ".\n" .. src.label .. ": " .. gwThemeText(src, gwTheme(src))
    if dst.label ~= src.label then
        text = text .. "\n" .. dst.label .. ": " .. gwThemeText(dst, gwTheme(dst))
    end
    return text
end
