---@diagnostic disable: lowercase-global
-- Command sync, GameCore half: the marker (GameCore context).
--
-- This file is a TEMPLATE loaded by build_command_marker_install() in
-- command_sync.py.
--   __MCP_SENTINEL_TAG__  -> the response sentinel (see _helpers.SENTINEL)
--
-- command_start.lua sends a marker request right after a command's order.
-- GameCore carries requests out in the order they were sent, so when this
-- listener runs, the order is done. It then sends the echo to InGame, which
-- arrives through the same event queue as the changes themselves: when
-- command_echo.lua receives it, InGame shows them. See "A marker that shows
-- when an order is done in both contexts" in docs/engine-and-project-notes.md.
--
-- ExposedMembers.MCP_CommandMarker.reached is the number of the last marker,
-- for telling a blocked InGame from an order GameCore never got to.
--
-- Installing again replaces the listener and keeps the number.
-- Emits  CMDMARKER|installed
__MCP_command_marker = __MCP_command_marker or { reached = 0 }
local marker = __MCP_command_marker
if marker.listener ~= nil then
    GameEvents.MCP_CommandMarker.Remove(marker.listener)
end
marker.listener = function(playerId, params)
    marker.reached = params.n
    ReportingEvents.SendLuaEvent("MCP_CommandEcho", { n = params.n })
end
GameEvents.MCP_CommandMarker.Add(marker.listener)
ExposedMembers.MCP_CommandMarker = marker
print("CMDMARKER|installed")
print("__MCP_SENTINEL_TAG__")
