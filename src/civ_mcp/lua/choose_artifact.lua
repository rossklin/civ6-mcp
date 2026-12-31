-- Choose which civilization's artifact a finished dig uncovers (InGame
-- context).
--
-- This file is a TEMPLATE loaded by build_choose_artifact() in great_works.py.
--   __MCP_SENTINEL_TAG__   the response sentinel (see _helpers.SENTINEL)
--   __MCP_CIV_PLAYER_ID__  the chosen player's id
--   LUA_GAME_TEXT          mcpCleanText / mcpLocText (see _helpers.lua_game_text)
--   LUA_GREAT_WORKS        the shared great work rules (great_works_common.lua)
--
-- Does what a button of the game's ChooseArtifact.lua does: sends the request
-- and hides the popup. The popup only opens when its notification is
-- activated, so it is usually hidden already, and the request does not need
-- it. The effect is NOT visible in this script: the caller confirms it with
-- artifact_status.lua.
--
-- Output, one line:
--   OK:ARTIFACT_REQUESTED|<unit id>|<artifact index>|<civ>|<ids of the artifacts in our slots, comma separated>
--   ERR:<CODE>|<reason>
__LUA_GAME_TEXT__
__LUA_GREAT_WORKS__
local function run()
    local chosen = __MCP_CIV_PLAYER_ID__
    local dig = gwPendingDig()
    if dig == nil then
        return "ERR:NO_ARTIFACT_CHOICE|No Archaeologist of yours is waiting for an artifact choice."
    end
    local offered = false
    for _, playerId in ipairs(dig.options) do
        if playerId == chosen then offered = true end
    end
    if not offered then
        return "ERR:NOT_AN_OPTION|Player " .. chosen .. " is not a choice for this dig. Choices: " .. gwDigOptions(dig)
    end

    local before = {}
    for _, b in ipairs(gwAllBuildings()) do
        for _, s in ipairs(b.slots) do
            if s.work ~= nil and s.work.object == GW_ARTIFACT then table.insert(before, s.work.index) end
        end
    end

    local params = {}
    params[PlayerOperations.PARAM_PLAYER_ONE] = chosen
    UI.RequestPlayerOperation(Game.GetLocalPlayer(), PlayerOperations.CHOOSE_ARTIFACT_PLAYER, params)
    local popup = ContextPtr:LookUpControl("/InGame/ChooseArtifact")
    if popup ~= nil and not popup:IsHidden() then popup:SetHide(true) end

    return "OK:ARTIFACT_REQUESTED|" .. dig.unitId .. "|" .. dig.artifactIndex .. "|" .. gwCivName(chosen)
        .. "|" .. table.concat(before, ",")
end

local ok, res = pcall(run)
if ok then
    print(res)
else
    print("ERR:CHOOSE_ARTIFACT_FAILED|" .. mcpCleanText(res))
end
print("__MCP_SENTINEL_TAG__")
