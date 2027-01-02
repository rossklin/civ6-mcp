-- appoint_governor: appoint a new governor (InGame context). It is the command
-- part of command_start.lua, which explains start() and report().
--   __MCP_GOVERNOR_TYPE__   quoted type name (set by
--                           governance.build_appoint_governor)

local me = Game.GetLocalPlayer()
local GOVERNOR = __MCP_GOVERNOR_TYPE__

local function start()
    local pGovs = Players[me]:GetGovernors()
    local gov = GameInfo.Governors[GOVERNOR]
    if gov == nil then return nil, "GOVERNOR_NOT_FOUND|" .. GOVERNOR end
    if pGovs:HasGovernor(gov.Hash) then return nil, "ALREADY_APPOINTED|" .. Locale.Lookup(gov.Name) .. " is already appointed" end
    if not pGovs:CanAppoint() then return nil, "CANNOT_APPOINT|No governor points available" end
    local before = { hash = gov.Hash, name = Locale.Lookup(gov.Name) .. " (" .. Locale.Lookup(gov.Title) .. ")" }
    local params = {}
    params[PlayerOperations.PARAM_GOVERNOR_TYPE] = gov.Index
    UI.RequestPlayerOperation(me, PlayerOperations.APPOINT_GOVERNOR, params)
    return before
end

local function report(before)
    if not Players[me]:GetGovernors():HasGovernor(before.hash) then
        return nil, "NOT_APPOINTED|The game accepted the order, but " .. before.name .. " was not appointed."
    end
    return "APPOINTED|" .. before.name
end
