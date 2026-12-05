-- Leader message: shows free text from a managed civ on the native leader
-- screen, with a "Respond" and an "Ignore" button.  Runs in the
-- DiplomacyActionView state while the human is the local player.
--
-- This file is a TEMPLATE loaded by build_show_leader_message() in
-- leader_message.py.  Four tags are substituted before it is sent:
--   __MCP_AGENT_ID__      -> player id of the civ that speaks
--   __MCP_ANIMATION__     -> a LeaderAnimations name, or nothing for the idle
--                            pose of the engine's mood
--   __MCP_TEXT__          -> the message as a quoted Lua string
--   __MCP_SENTINEL_TAG__  -> the response sentinel (see _helpers.SENTINEL)
--
-- No diplomacy session is opened, so the built-in AI has nothing to answer.
-- The recipe (docs/engine-and-project-notes.md, "Showing free text on the
-- leader screen without a session"):
--   1. OnOpenDiplomacyActionView opens the view as a portrait click does.
--   2. SelectPlayer(agent, 1) switches to the conversation layout.
--   3. The game's own ApplyStatement, given a handler of ours, builds the
--      option buttons and the "X says" header.
--   4. The bubble text is set afterwards.
-- Both buttons close the view through its own Close(); "Respond" then
-- fires LuaEvents.MCP_ChatRespond, which the chat shim (ChatPanel state)
-- answers by putting the leader's name in the chat box and focusing it.
--
-- The view is still hidden when this script returns; it appears once the
-- leader has loaded.

local agent = __MCP_AGENT_ID__
local text = __MCP_TEXT__
local chosenAnim = "__MCP_ANIMATION__"
local me = Game.GetLocalPlayer()

-- 1 is CONVERSATION_MODE, a file-local constant of DiplomacyActionView.lua.
local MCP_CONVERSATION_MODE = 1

if not ContextPtr:IsHidden() then
    print("ERR:LEADER_SCREEN_BUSY")
    print("__MCP_SENTINEL_TAG__")
    return
end
if me == nil or me < 0 or me == agent
    or Players[agent] == nil or PlayerConfigurations[agent] == nil then
    print("ERR:BAD_PLAYER|local=" .. tostring(me) .. "|agent=" .. tostring(agent))
    print("__MCP_SENTINEL_TAG__")
    return
end

local function mcp_on_click(key)
    print("MCP_TRACE|LEADER_MESSAGE|" .. tostring(key) .. "|from=" .. tostring(agent))
    -- Close() is the only safe way to dismiss the view (a raw hide skips its
    -- teardown and freezes the UI).  If it fails the view stays open for the
    -- human to close.
    local okC, errC = pcall(Close)
    if not okC then
        print("MCP_TRACE|LEADER_MESSAGE|close_failed|" .. tostring(errC))
        return
    end
    if key == "MCP_RESPOND" then
        local okE, errE = pcall(function() LuaEvents.MCP_ChatRespond(agent) end)
        if not okE then
            print("MCP_TRACE|LEADER_MESSAGE|respond_event_failed|" .. tostring(errE))
        end
    end
end

local ok, err = pcall(function()
    OnOpenDiplomacyActionView(agent)
    if ms_SelectedPlayerID ~= agent then
        error("the view did not select player " .. tostring(agent))
    end
    SelectPlayer(agent, MCP_CONVERSATION_MODE)

    -- Only a real session sets this global; ApplyStatement reads it for the
    -- leader animation.
    ms_OtherLeaderName = PlayerConfigurations[agent]:GetLeaderTypeName()

    local mood = DiplomacySupport_GetPlayerMood(Players[agent], me)
    local anim = "NEUTRAL_IDLE"
    if mood == DiplomacyMoodTypes.HAPPY then
        anim = "HAPPY_IDLE"
    elseif mood == DiplomacyMoodTypes.UNHAPPY then
        anim = "UNHAPPY_IDLE"
    end
    -- The sender's choice.  A gesture plays once to its end; the leader then
    -- settles into the idle pose of the engine's mood, which the view queues
    -- itself when the leader has loaded (seen live with UNHAPPY_NEGATIVE).
    if chosenAnim ~= "" then
        anim = chosenAnim
    end

    local handler = {
        ExtractStatement = function()
            return {
                Selections = {
                    { Key = "MCP_RESPOND", Text = "Respond" },
                    { Key = "MCP_IGNORE", Text = "Ignore" },
                },
                LeaderAnimation = anim,
            }
        end,
        RemoveInvalidSelections = function() end,
        OnSelectionButtonClicked = mcp_on_click,
    }
    ApplyStatement(handler, "MCP_MESSAGE", "NONE", me, {
        FromPlayer = agent,
        FromPlayerMood = mood,
        FromMood = mood,
        Initiator = agent,
    })
    Controls.LeaderResponseText:SetText(text)
    Controls.LeaderReasonText:SetText("")
end)

if ok then
    print("LEADER_MESSAGE_SHOWN|" .. tostring(agent))
else
    -- The view may be left open in its overview layout, which the human can
    -- close normally.
    print("ERR:LEADER_MESSAGE_FAILED|" .. tostring(err))
end
print("__MCP_SENTINEL_TAG__")
