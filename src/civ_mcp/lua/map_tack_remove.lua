-- Remove the local player's map tack on a tile (InGame context).
--
-- This file is a TEMPLATE loaded by build_map_tack_remove() in
-- lua/map_tacks.py, which replaces the common-helpers token (with
-- map_tack_common.lua), __MCP_X__ / __MCP_Y__ (the tile) and the sentinel
-- tag.
--
-- Mirrors the mod's DeleteMapPinAtPlot (mappinmanager_dmt.lua): raise
-- LuaEvents.DMT_MapPinRemoved so the mod drops its subject and recalculates
-- the neighbours, then delete the pin and broadcast.
--
-- Prints OK:REMOVED|<type> or ERR:...
__LUA_MAP_TACK_COMMON__

local x, y = __MCP_X__, __MCP_Y__

local found = tackFind(x, y)
if found == nil then
    print("ERR:TACK_NOT_FOUND|no map tack at (" .. x .. "," .. y .. ")")
    print("__MCP_SENTINEL_TAG__")
    return
end

local okRem, errRem = pcall(function()
    LuaEvents.DMT_MapPinRemoved(tackCfg:GetMapPinID(found.id))
end)
if not okRem then print("WARN:REMOVE_EVENT|" .. tostring(errRem)) end

tackCfg:DeleteMapPin(found.id)
Network.BroadcastPlayerInfo()
print("OK:REMOVED|" .. (found.icon:gsub("^ICON_", "")))
print("__MCP_SENTINEL_TAG__")
