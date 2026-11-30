-- Step 2 of placing a map tack: give the existing pin its type and have the
-- Detailed Map Tacks mod calculate it (InGame context).
--
-- This file is a TEMPLATE loaded by build_map_tack_set() in
-- lua/map_tacks.py, which replaces the common-helpers token (with
-- map_tack_common.lua), __MCP_X__ / __MCP_Y__ (the tile), __MCP_TACK_TYPE__
-- (a quoted type such as "DISTRICT_CAMPUS") and the sentinel tag.
--
-- Mirrors the native popup's OK button (MapPinPopup.lua OnOk) plus the mod's
-- wrapper (mappinpopup_dmt.lua): set name, icon and visibility on the pin
-- fetched by id, broadcast, then raise LuaEvents.DMT_MapPinAdded. The mod
-- handles that event synchronously and recalculates the adjacent tacks too.
--
-- Prints OK:SET or ERR:...
__LUA_MAP_TACK_COMMON__

local x, y = __MCP_X__, __MCP_Y__
local tackType = __MCP_TACK_TYPE__
local newIcon = "ICON_" .. tackType

local found = tackFind(x, y)
if found == nil then
    print("ERR:TACK_NOT_FOUND|no map pin at (" .. x .. "," .. y .. ")")
    print("__MCP_SENTINEL_TAG__")
    return
end

local pin = tackCfg:GetMapPinID(found.id)
if pin == nil then
    print("ERR:TACK_NOT_FOUND|map pin " .. found.id .. " disappeared")
    print("__MCP_SENTINEL_TAG__")
    return
end
pin:SetName("")
pin:SetIconName(newIcon)
-- A pin's visibility is a chat target; a plain player id means "only that
-- player" (MapPinPopup.lua), so this keeps the tack private to the seat.
pin:SetVisibility(me)

-- When a district is built on a tacked tile the mod asks, in a popup,
-- whether to delete the tack, unless a choice is saved (1 = delete without
-- asking). Save it so no dialog opens during an agent's turn.
if (tackCfg:GetValue("DMT_AUTO_DELETE")) == nil then
    tackCfg:SetValue("DMT_AUTO_DELETE", 1)
end

Network.BroadcastPlayerInfo()

local okAdd, errAdd = pcall(function()
    LuaEvents.DMT_MapPinAdded(tackCfg:GetMapPinID(found.id))
end)
if not okAdd then
    print("ERR:MOD_EVENT_FAILED|" .. tostring(errAdd))
else
    print("OK:SET")
end
print("__MCP_SENTINEL_TAG__")
