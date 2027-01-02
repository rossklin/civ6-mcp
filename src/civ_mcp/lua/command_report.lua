-- Report on a started command once its echo is there (InGame context).
--
-- This file is a TEMPLATE loaded by build_command_report() in
-- command_sync.py, and polled until it answers something else than WAIT.
--   __SEQ__               -> the number command_start.lua answered
--   __MCP_SENTINEL_TAG__  -> the response sentinel (see _helpers.SENTINEL)
--
-- Emits one line (the text after the first field may span several):
--   WAIT|true         GameCore has carried the order out, InGame is behind
--   WAIT|false        GameCore has not reached the marker either
--   OK|text           the command's report
--   ERR|CODE|message  the order failed, as found by report()
--   FAIL|message      report() raised an error
--   LOST              the command is not known here (a save was loaded)
local seq = __SEQ__
local sync = __MCP_command
local pending = sync and sync.pending
if pending == nil or pending.seq ~= seq then
    print("LOST")
elseif sync.echoed < seq then
    local marker = ExposedMembers.MCP_CommandMarker
    print("WAIT|" .. tostring(marker ~= nil and marker.reached >= seq))
else
    sync.pending = nil
    local ok, text, failure = pcall(pending.report, pending.before)
    if not ok then
        print("FAIL|" .. tostring(text))
    elseif text == nil then
        print("ERR|" .. tostring(failure))
    else
        print("OK|" .. text)
    end
end
print("__MCP_SENTINEL_TAG__")
