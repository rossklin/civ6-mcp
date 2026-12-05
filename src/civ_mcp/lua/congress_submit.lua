-- Submit this player's World Congress votes and let the turn go on (InGame
-- context).
--
-- Template tokens (substituted by build_congress_submit in congress.py):
--   __MCP_SENTINEL_TAG__ -> the response sentinel (see _helpers.SENTINEL)
--
-- Mirrors WorldCongressPopup.lua OnAccept(): WORLD_CONGRESS_SUBMIT_TURN, then
-- ACTION_ENDTURN to resume turn processing after the congress stage.
--
-- The game opens its "Begin voting" screen (WorldCongressIntro) for the local
-- player when the session starts. Nobody clicks it for an agent, and it would
-- still be showing when the human's turn begins, so it is hidden here together
-- with the voting popup.
--
-- Emits OK:CONGRESS_SUBMITTED or ERR:NOT_IN_SESSION.

local me = Game.GetLocalPlayer()
local wc = Game.GetWorldCongress()
if not wc or not wc:IsInSession() then
    print("ERR:NOT_IN_SESSION|The World Congress is not in session")
    print("__MCP_SENTINEL_TAG__")
    return
end
local intro = ContextPtr:LookUpControl("/InGame/WorldCongressIntro")
if intro then intro:SetHide(true) end
local popup = ContextPtr:LookUpControl("/InGame/WorldCongressPopup")
if popup then popup:SetHide(true) end
UI.RequestPlayerOperation(me, PlayerOperations.WORLD_CONGRESS_SUBMIT_TURN, {})
UI.RequestAction(ActionTypes.ACTION_ENDTURN)
print("OK:CONGRESS_SUBMITTED")
print("__MCP_SENTINEL_TAG__")
