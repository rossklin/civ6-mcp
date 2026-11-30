-- Step 1 of placing a map tack: validate, then create the bare pin
-- (InGame context).
--
-- This file is a TEMPLATE loaded by build_map_tack_create() in
-- lua/map_tacks.py, which replaces the common-helpers token (with
-- map_tack_common.lua), __MCP_X__ / __MCP_Y__ (the tile), __MCP_TACK_TYPE__
-- (a quoted type such as "DISTRICT_CAMPUS") and the sentinel tag.
--
-- The pin's type is set in a SECOND round-trip (map_tack_set.lua).
-- PlayerConfiguration:GetMapPin(x, y) creates the pin, and anything changed
-- on it in the same script is reverted to the freshly created state shortly
-- afterwards (verified live: icon and the mod's subject were both gone on
-- the next round-trip). The native UI has the same two steps: it creates
-- the pin when the popup opens and sets the icon when OK is clicked.
--
-- Prints OK:CREATED|id, OK:EXISTS|id or ERR:...
__LUA_MAP_TACK_COMMON__

local x, y = __MCP_X__, __MCP_Y__
local tackType = __MCP_TACK_TYPE__

local plot = Map.GetPlot(x, y)
if plot == nil then
    print("ERR:INVALID_TILE|(" .. x .. "," .. y .. ") is not on the map")
    print("__MCP_SENTINEL_TAG__")
    return
end
-- Only revealed tiles: the mod reads the tile's terrain, features and
-- resources, which would leak what an unexplored tile holds.
if not PlayersVisibility[me]:IsRevealed(plot:GetIndex()) then
    print("ERR:TILE_NOT_REVEALED|(" .. x .. "," .. y .. ") has not been explored")
    print("__MCP_SENTINEL_TAG__")
    return
end

local known = GameInfo.Districts[tackType] ~= nil or GameInfo.Improvements[tackType] ~= nil
if not known then
    local b = GameInfo.Buildings[tackType]
    known = b ~= nil and b.IsWonder == true
end
if not known then
    print("ERR:UNKNOWN_TACK_TYPE|" .. tackType .. " is not a district, wonder or improvement type")
    print("__MCP_SENTINEL_TAG__")
    return
end

local existing = tackFind(x, y)
if existing then
    print("OK:EXISTS|" .. existing.id)
else
    local pin = tackCfg:GetMapPin(x, y)
    if pin == nil then
        print("ERR:CREATE_FAILED|the game did not create a map pin at (" .. x .. "," .. y .. ")")
    else
        print("OK:CREATED|" .. pin:GetID())
    end
end
print("__MCP_SENTINEL_TAG__")
