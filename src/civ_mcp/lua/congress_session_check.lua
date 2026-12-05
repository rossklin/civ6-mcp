-- Is a World Congress session open and waiting for this seat? (InGame context)
--
-- Template tokens (substituted by build_congress_session_check in congress.py):
--   __MCP_SENTINEL_TAG__ -> the response sentinel (see _helpers.SENTINEL)
--   __MCP_SEAT__         -> player id of the seat (a Lua expression;
--                           Game.GetLocalPlayer() when unseated)
--
-- Must run with perspective=False: it needs the real local player. The session
-- only waits for the player that is local when it opens; every other player is
-- voted for by the built-in AI.
--
-- Emits WC_SESSION|true or WC_SESSION|false, or ERR|message.

local ok, err = pcall(function()
    local seat = __MCP_SEAT__
    local wc = Game.GetWorldCongress()
    local open = wc ~= nil and wc:IsInSession()
        and Game.GetLocalPlayer() == seat
        and Players[seat]:IsTurnActive()
    print("WC_SESSION|" .. tostring(open))
end)
if not ok then print("ERR|" .. tostring(err)) end
print("__MCP_SENTINEL_TAG__")
