-- change_government: switch to another unlocked government (InGame context).
-- It is the command part of command_start.lua, which explains start() and
-- report().
--   __MCP_GOVERNMENT__   quoted type name (set by
--                        governance.build_change_government)
--
-- Returning to a government used before causes anarchy: there is then no
-- government at all for some turns.

local me = Game.GetLocalPlayer()
local GOVERNMENT = __MCP_GOVERNMENT__

local function start()
    local pCulture = Players[me]:GetCulture()
    local row = GameInfo.Governments[GOVERNMENT]
    if row == nil then return nil, "GOV_NOT_FOUND|" .. GOVERNMENT end
    if not pCulture:IsGovernmentUnlocked(row.Index) then return nil, "GOV_LOCKED|" .. GOVERNMENT .. " is not unlocked" end
    if row.Index == pCulture:GetCurrentGovernment() then
        return nil, "ALREADY_CURRENT|" .. GOVERNMENT .. " is already your government"
    end
    local before = { index = row.Index, name = Locale.Lookup(row.Name) }
    pCulture:SetGovernmentChangeConsidered(true)
    -- GovernmentScreen.lua goes by the return value: false means refused.
    if pCulture:RequestChangeGovernment(row.Index) == false then
        return nil, "CANNOT_CHANGE|The game does not allow changing to " .. GOVERNMENT .. " right now (you may have changed government this turn already)."
    end
    return before
end

local function report(before)
    local pCulture = Players[me]:GetCulture()
    if pCulture:GetCurrentGovernment() == before.index then
        return "GOVERNMENT_CHANGED|" .. GOVERNMENT .. "|" .. before.name
    end
    if pCulture:IsInAnarchy() then
        return "ANARCHY|" .. before.name .. " takes over after " .. (pCulture:GetAnarchyEndTurn() - Game.GetCurrentGameTurn()) .. " turn(s) of anarchy"
    end
    return nil, "NOT_CHANGED|The game accepted the order, but your government is not " .. GOVERNMENT .. "."
end
