-- Start a game command and send its marker (InGame context).
--
-- This file is a TEMPLATE loaded by build_command_start() in command_sync.py.
--   LUA_COMMAND           -> the command's own Lua, see below
--   __MCP_SENTINEL_TAG__  -> the response sentinel (see _helpers.SENTINEL)
--
-- The command's Lua defines two local functions:
--
--   start()
--     Checks the command and sends the order. Returns a table with what
--     report() needs to know about the state before the order. When the
--     command is refused it sends nothing and returns nil, "CODE|message".
--     The order must be the last thing it does: an error raised after it
--     would leave the order without a marker.
--
--   report(before)
--     Runs once the order is done and InGame shows the result, so it reads
--     the game like any other InGame script. Returns the text for the agent,
--     or nil, "CODE|message" when the order failed.
--
-- Neither prints. report() runs from a later script (command_report.lua), and
-- its prints would carry this script's command id and be dropped.
--
-- Emits one line:
--   SENT|<n>          the order went out, followed by marker n
--   ERR|CODE|message  refused, nothing was sent
--   FAIL|message      start() raised an error
__LUA_COMMAND__

local sync = __MCP_command
local marker = ExposedMembers.MCP_CommandMarker
if sync == nil or marker == nil then
    print("ERR|SYNC_NOT_INSTALLED|The server's hooks are not in the game yet (a save may just have been loaded). Nothing was ordered; try again in a few seconds.")
    print("__MCP_SENTINEL_TAG__")
    return
end

local ok, before, refusal = pcall(start)
if not ok then
    print("FAIL|" .. tostring(before))
elseif before == nil then
    print("ERR|" .. tostring(refusal))
else
    -- Above both numbers, in case one context was reset and the other not.
    sync.seq = math.max(sync.seq, marker.reached) + 1
    sync.pending = { seq = sync.seq, before = before, report = report }
    UI.RequestPlayerOperation(Game.GetLocalPlayer(), PlayerOperations.EXECUTE_SCRIPT,
        { OnStart = "MCP_CommandMarker", n = sync.seq })
    print("SENT|" .. sync.seq)
end
print("__MCP_SENTINEL_TAG__")
