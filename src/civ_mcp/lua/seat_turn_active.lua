-- Has the seat's turn become active again without the game turn moving on?
-- (GameCore context)
--
-- Template tokens (substituted by build_seat_turn_active in congress.py):
--   __MCP_SENTINEL_TAG__ -> the response sentinel (see _helpers.SENTINEL)
--   __MCP_SEAT__         -> player id of the seat (a Lua expression;
--                           Game.GetLocalPlayer() when unseated)
--   __MCP_TURN_BEFORE__  -> game turn when the end-turn request was sent
--
-- Must run with perspective=False: it needs the real local player.
--
-- After a seat ends its turn the built-in AI players move, and on a World
-- Congress turn the engine then re-activates the same turn for the local
-- player with the session open (live-verified 2026-12-05). The turn is also
-- still active when the engine did not carry out the end-turn request, for
-- instance because a popup held it up. GameCore has no World Congress or
-- popup API, but it can see that the turn is active, and unlike an InGame
-- query it is safe to send while other players are still processing.
--
-- Emits SEAT_TURN|true or SEAT_TURN|false, or ERR|message.

local ok, err = pcall(function()
    local seat = __MCP_SEAT__
    local active = Game.GetLocalPlayer() == seat
        and Game.GetCurrentGameTurn() == __MCP_TURN_BEFORE__
        and Players[seat]:IsTurnActive()
    print("SEAT_TURN|" .. tostring(active))
end)
if not ok then print("ERR|" .. tostring(err)) end
print("__MCP_SENTINEL_TAG__")
