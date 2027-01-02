-- recruit_great_person, patronize_great_person and reject_great_person (InGame
-- context). It is the command part of command_start.lua, which explains
-- start() and report(). Placeholders set by great_people.py:
--   __MCP_OP__              RECRUIT, PATRONIZE or REJECT
--   __MCP_INDIVIDUAL_ID__   the person, as listed in the Great People section
--   __MCP_YIELD__           GOLD or FAITH, what PATRONIZE pays with
--
-- The checks and requests are those of GreatPeoplePopup.lua.
__LUA_COMMAND_COMMON__

local me = Game.GetLocalPlayer()
local OP = "__MCP_OP__"
local individual = __MCP_INDIVIDUAL_ID__
local isFaith = OP == "REJECT" or "__MCP_YIELD__" == "FAITH"
local yield = YieldTypes.__MCP_YIELD__
local currency = isFaith and "faith" or "gold"

local function start()
    local gp = Game.GetGreatPeople()
    local row = GameInfo.GreatPersonIndividuals[individual]
    if row == nil then
        return nil, "PERSON_NOT_FOUND|There is no Great Person with individual_id " .. individual .. ". Use the one shown in the Great People section."
    end
    local name = Locale.Lookup(row.Name)
    local classId = GameInfo.GreatPersonClasses[row.GreatPersonClassType].Index
    local before = { name = name, classId = classId, received = gp:CountPeopleReceivedByPlayer(classId, me) }
    local params = {}
    params[PlayerOperations.PARAM_GREAT_PERSON_INDIVIDUAL_TYPE] = individual

    if OP == "RECRUIT" then
        if not gp:CanRecruitPerson(me, individual) then
            return nil, "CANNOT_RECRUIT|Not enough GP points to recruit " .. name
        end
        UI.RequestPlayerOperation(me, PlayerOperations.RECRUIT_GREAT_PERSON, params)
    elseif OP == "PATRONIZE" then
        before.cost = gp:GetPatronizeCost(me, individual, yield)
        if not gp:CanPatronizePerson(me, individual, yield) then
            return nil, "CANNOT_PATRONIZE|Cannot buy " .. name .. " (cost: " .. before.cost .. " " .. currency .. ", you have " .. math.floor(mcpBalance(isFaith)) .. ")"
        end
        params[PlayerOperations.PARAM_YIELD_TYPE] = yield
        UI.RequestPlayerOperation(me, PlayerOperations.PATRONIZE_GREAT_PERSON, params)
    else
        if not gp:CanRejectPerson(me, individual) then
            return nil, "CANNOT_REJECT|Cannot reject " .. name
        end
        before.cost = gp:GetRejectCost(me, individual)
        UI.RequestPlayerOperation(me, PlayerOperations.REJECT_GREAT_PERSON, params)
    end
    return before
end

local function report(before)
    local gp = Game.GetGreatPeople()
    if OP == "REJECT" then
        if gp:CanRejectPerson(me, individual) then
            return nil, "NOT_REJECTED|The game accepted the order, but " .. before.name .. " is still on offer to you."
        end
        return "REJECTED|" .. before.name .. "|faith_cost:" .. before.cost
    end
    if gp:CountPeopleReceivedByPlayer(before.classId, me) <= before.received then
        return nil, "NOT_RECRUITED|The game accepted the order, but " .. before.name .. " did not join you."
    end
    if OP == "RECRUIT" then return "RECRUITED|" .. before.name end
    return "PATRONIZED|" .. before.name .. "|cost:" .. before.cost .. " " .. currency
end
