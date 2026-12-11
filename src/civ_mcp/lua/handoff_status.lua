-- Who holds the local-player slot, and is the handoff hook armed?
-- (GameCore context)
--
-- Template tokens (substituted by build_status_lua in handoff.py):
--   __MCP_SENTINEL_TAG__ -> the response sentinel (see _helpers.SENTINEL)
--
-- Must run with perspective=False: it reports the real local player.
--
-- Emits:
--   TURN|n          the game turn
--   LOCAL|id        the local player
--   ACTIVE|bool     whether the local player's turn is active. Holding the
--                   slot is not the same as being on turn: the human holds it
--                   while the built-in AI players move (see
--                   handoff_return_to_human.lua), and a seat still holds it
--                   between its end-turn request and the next player's start.
--                   Left out when it cannot be read.
--   HOOK|bool       true when both handoff listeners are installed and
--                   enabled. Both count: a game armed by an older server has
--                   only the first, and reporting it as not installed makes
--                   the keeper add the second.
--   MANAGED|a,b,c   the managed player ids, when the hook's state exists

print("TURN|" .. tostring(Game.GetCurrentGameTurn()))
local lp = Game.GetLocalPlayer()
print("LOCAL|" .. tostring(lp))
local okActive, active = pcall(function()
    return Players[lp]:IsTurnActive()
end)
if okActive and active ~= nil then
    print("ACTIVE|" .. tostring(active))
end
local h = __civmcp_handoff
print("HOOK|" .. tostring(h ~= nil and h.fn ~= nil
    and h.return_fn ~= nil and h.enabled == true))
if h and h.players then
    local ids = {}
    for pid, on in pairs(h.players) do
        if on then ids[#ids + 1] = tostring(pid) end
    end
    print("MANAGED|" .. table.concat(ids, ","))
end
print("__MCP_SENTINEL_TAG__")
