-- Shared snippet, substituted for the LUA_SEND_MARKER placeholder of
-- command_start.lua and command_report.lua (see command_sync.py). InGame
-- context.
--
-- Sends the marker of an order that was just requested and keeps what the
-- report needs until its echo is there. Returns the marker's number. Both
-- listeners must be installed (command_marker.lua, command_echo.lua).
local function mcpSendMarker(before, report)
    local sync = __MCP_command
    -- Above both numbers, in case one context was reset and the other not.
    sync.seq = math.max(sync.seq, ExposedMembers.MCP_CommandMarker.reached) + 1
    sync.pending = { seq = sync.seq, before = before, report = report }
    UI.RequestPlayerOperation(Game.GetLocalPlayer(), PlayerOperations.EXECUTE_SCRIPT,
        { OnStart = "MCP_CommandMarker", n = sync.seq })
    return sync.seq
end
