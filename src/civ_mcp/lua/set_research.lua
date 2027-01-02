-- set_research and set_civic: choose what to research or which civic to
-- progress (InGame context). It is the command part of command_start.lua,
-- which explains start() and report(). Placeholders set by tech.py:
--   __MCP_KIND__       TECH or CIVIC
--   __MCP_TYPE_NAME__  quoted type name, e.g. "TECH_MINING"
--
-- The request is the one of ResearchChooser.lua and CivicsChooser.lua. It
-- needs the type's hash and the insert mode: the engine ignores one with the
-- row index and no mode (live-verified T122, see "Research and civic requests
-- need the hash and an insert mode" in docs/engine-and-project-notes.md).

local me = Game.GetLocalPlayer()
local isTech = "__MCP_KIND__" == "TECH"
local TYPE_NAME = __MCP_TYPE_NAME__

-- The row index of the current tech or civic, -1 for none.
local function current()
    if isTech then return Players[me]:GetTechs():GetResearchingTech() end
    return Players[me]:GetCulture():GetProgressingCivic()
end

local function start()
    local row = (isTech and GameInfo.Technologies or GameInfo.Civics)[TYPE_NAME]
    if row == nil then return nil, "__MCP_KIND___NOT_FOUND|" .. TYPE_NAME end
    local done, available
    if isTech then
        local techs = Players[me]:GetTechs()
        done, available = techs:HasTech(row.Index), techs:CanResearch(row.Index)
    else
        local culture = Players[me]:GetCulture()
        done, available = culture:HasCivic(row.Index), culture:CanProgress(row.Index)
    end
    if done then return nil, "ALREADY_COMPLETED|" .. TYPE_NAME .. " is already researched" end
    if not available and current() ~= row.Index then
        return nil, "NOT_AVAILABLE|" .. TYPE_NAME .. " cannot be chosen yet: its prerequisites are missing. The Research & Civics section lists the available ones."
    end

    local params = {}
    params[isTech and PlayerOperations.PARAM_TECH_TYPE or PlayerOperations.PARAM_CIVIC_TYPE] = row.Hash
    params[PlayerOperations.PARAM_INSERT_MODE] = PlayerOperations.VALUE_EXCLUSIVE
    UI.RequestPlayerOperation(me, isTech and PlayerOperations.RESEARCH or PlayerOperations.PROGRESS_CIVIC, params)
    return { index = row.Index }
end

-- Close the "choose research" notification, which blocks the end of the turn.
local function dismissChooser()
    local blocking = isTech and EndTurnBlockingTypes.ENDTURN_BLOCKING_RESEARCH or EndTurnBlockingTypes.ENDTURN_BLOCKING_CIVIC
    for _, nid in ipairs(NotificationManager.GetList(me) or {}) do
        local e = NotificationManager.Find(me, nid)
        if e and not e:IsDismissed() and e:GetEndTurnBlocking() == blocking then
            pcall(function() NotificationManager.SendActivated(me, nid) end)
            pcall(function() NotificationManager.Dismiss(me, nid) end)
        end
    end
end

local function report(before)
    local now = current()
    if now ~= before.index then
        local row = now ~= nil and now >= 0 and (isTech and GameInfo.Technologies or GameInfo.Civics)[now] or nil
        local name = row and (isTech and row.TechnologyType or row.CivicType) or "nothing"
        return nil, "NOT_SET|The game did not take " .. TYPE_NAME .. ". In progress: " .. name .. "."
    end
    dismissChooser()
    return (isTech and "RESEARCHING|" or "PROGRESSING|") .. TYPE_NAME
end
