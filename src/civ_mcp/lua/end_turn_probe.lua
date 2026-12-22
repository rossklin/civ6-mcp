-- InGame probe: did the ACTION_ENDTURN we sent take effect?
--
-- Template tokens (substituted by build_end_turn_probe in notifications.py):
--   __MCP_SENTINEL_TAG__ -> the response sentinel (see _helpers.SENTINEL)
--   __MCP_SEAT__         -> player id whose turn is being ended (a Lua
--                           expression; Game.GetLocalPlayer() when unseated)
--   __MCP_TURN_BEFORE__  -> game turn when the request was sent (a Lua
--                           expression)
--   __MCP_RESEND__       -> true to re-send the request when it was
--                           swallowed, false to only report it
--   __MCP_RESEND_IN_FLIGHT__ -> true to re-send it also when it still looks
--                           in flight (the fallback for a request that
--                           stays in flight and never goes through)
--
-- Must run with perspective=False: it needs the real local player.
--
-- The engine can accept an end-turn request and then take it back: it fires
-- LocalPlayerTurnEnd, then immediately re-activates the same player's turn
-- (live-verified T85, 2026-11-29, with empty policy slots). Afterwards
-- UI.HasSentTurnComplete() is false again and the turn is active, which is
-- exactly the state before the request. A request that sticks keeps
-- HasSentTurnComplete() true until the player's turn deactivates.
--
-- The re-send is decided and issued inside this one script, so it can never
-- land after play has passed to another player.
--
-- Emits TURN|n, LOCAL|id and one ENDTURN|<state> line:
--   ADVANCED  - another player is local, or the game turn moved on
--   ENDED     - still the seat's slot, but its turn is no longer active as
--               far as InGame knows. While a popup holds the event queue
--               InGame does not learn of a re-activation; GameCore does
--               (seat_turn_active.lua)
--   IN_FLIGHT - turn-complete sent, turn still active (not settled yet)
--   SWALLOWED - turn active and no turn-complete sent; nothing re-sent
--   RESENT    - turn active, and the request was sent again
-- or ERR|message if the probe itself failed.

local ok, err = pcall(function()
    local seat = __MCP_SEAT__
    local turnBefore = __MCP_TURN_BEFORE__
    local resend = __MCP_RESEND__
    local resendInFlight = __MCP_RESEND_IN_FLIGHT__
    local lp = Game.GetLocalPlayer()
    local turn = Game.GetCurrentGameTurn()
    print("TURN|" .. tostring(turn))
    print("LOCAL|" .. tostring(lp))
    if lp ~= seat or turn > turnBefore then
        print("ENDTURN|ADVANCED")
    elseif not Players[seat]:IsTurnActive() then
        print("ENDTURN|ENDED")
    elseif UI.HasSentTurnComplete() and not resendInFlight then
        print("ENDTURN|IN_FLIGHT")
    elseif resend or resendInFlight then
        UI.RequestAction(ActionTypes.ACTION_ENDTURN)
        print("ENDTURN|RESENT")
    else
        print("ENDTURN|SWALLOWED")
    end
end)
if not ok then print("ERR|" .. tostring(err)) end
print("__MCP_SENTINEL_TAG__")
