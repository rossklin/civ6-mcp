-- choose_artifact: choose which civilization's artifact a finished dig uncovers
-- (InGame context). It is the command part of command_start.lua, which explains
-- start() and report().
--
-- This file is a TEMPLATE loaded by build_choose_artifact() in great_works.py.
--   __MCP_CIV_PLAYER_ID__  the chosen player's id
--   LUA_GAME_TEXT          mcpCleanText / mcpLocText (see _helpers.lua_game_text)
--   LUA_GREAT_WORKS        the shared great work rules (great_works_common.lua)
--
-- Does what a button of the game's ChooseArtifact.lua does: sends the request
-- and hides the popup. The popup only opens when its notification is
-- activated, so it is usually hidden already, and the request does not need
-- it.
__LUA_GAME_TEXT__
__LUA_GREAT_WORKS__

local chosen = __MCP_CIV_PLAYER_ID__

-- The artifacts in our slots: id -> where it is.
local function artifacts()
    local out = {}
    for _, b in ipairs(gwAllBuildings()) do
        for _, s in ipairs(b.slots) do
            if s.work ~= nil and s.work.object == GW_ARTIFACT then
                out[s.work.index] = gwDescribe(s.work) .. " is in " .. b.label .. " slot " .. s.slot
            end
        end
    end
    return out
end

local function start()
    local dig = gwPendingDig()
    if dig == nil then
        return nil, "NO_ARTIFACT_CHOICE|No Archaeologist of yours is waiting for an artifact choice."
    end
    local offered = false
    for _, playerId in ipairs(dig.options) do
        if playerId == chosen then offered = true end
    end
    if not offered then
        return nil, "NOT_AN_OPTION|Player " .. chosen .. " is not a choice for this dig. Choices: " .. gwDigOptions(dig)
    end

    local before = {
        unitId = dig.unitId, artifactIndex = dig.artifactIndex, civ = gwCivName(chosen), known = artifacts(),
    }
    local popup = ContextPtr:LookUpControl("/InGame/ChooseArtifact")
    if popup ~= nil and not popup:IsHidden() then popup:SetHide(true) end
    local params = {}
    params[PlayerOperations.PARAM_PLAYER_ONE] = chosen
    UI.RequestPlayerOperation(Game.GetLocalPlayer(), PlayerOperations.CHOOSE_ARTIFACT_PLAYER, params)
    return before
end

local function report(before)
    local dig = gwPendingDig()
    if dig ~= nil and dig.unitId == before.unitId and dig.artifactIndex == before.artifactIndex then
        return nil, "NOT_CHOSEN|" .. before.civ .. " was chosen, but the game still waits for the choice."
    end
    local new = {}
    for id, text in pairs(artifacts()) do
        if before.known[id] == nil then table.insert(new, text) end
    end
    local text
    if #new > 0 then
        text = "ARTIFACT_CHOSEN|" .. table.concat(new, "; ") .. "."
    else
        text = "ARTIFACT_CHOSEN|The game took the choice of " .. before.civ
            .. ", but shows no new artifact in your slots yet. Check the Great Works section of get_full_game_state."
    end
    if dig ~= nil then
        text = text .. " Another dig waits for a choice, civ_player_id one of: " .. gwDigOptions(dig)
    end
    return text
end
