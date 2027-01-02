---@diagnostic disable: lowercase-global
-- Command sync, InGame half: the echo listener (InGame context).
--
-- This file is a TEMPLATE loaded by build_command_echo_install() in
-- command_sync.py.
--   __MCP_SENTINEL_TAG__  -> the response sentinel (see _helpers.SENTINEL)
--
-- command_marker.lua explains how a command is synced. The state is kept in
-- the global __MCP_command:
--   seq      number of the last marker sent
--   echoed   number of the last echo received
--   pending  the command waiting for its echo: { seq, before, report }
--
-- Installing again replaces the listener and keeps the state.
-- Emits  CMDECHO|installed
__MCP_command = __MCP_command or { seq = 0, echoed = 0 }
local sync = __MCP_command
if sync.listener ~= nil then
    LuaEvents.MCP_CommandEcho.Remove(sync.listener)
end
sync.listener = function(echo)
    sync.echoed = echo.n
end
LuaEvents.MCP_CommandEcho.Add(sync.listener)
print("CMDECHO|installed")
print("__MCP_SENTINEL_TAG__")
