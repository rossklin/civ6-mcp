-- Levy a city-state's military, declare war on it or make peace with it
-- (InGame context). It is the command part of command_start.lua, which
-- explains start() and report().
--
-- This file is a TEMPLATE loaded by build_city_state_op() in governance.py.
--   __MCP_PLAYER_ID__     -> the city-state's player id. The caller has
--                            checked that it is one we have met
--                            (player_kind.lua).
--   __MCP_OP__            -> LEVY | WAR | PEACE
--
-- City-states do not use diplomacy sessions. The game's own UI sends plain
-- player operations for them (CityStates.lua OnLevyMilitary /
-- OnChangeWarPeaceStatus, DeclareWarPopup.lua DeclareWar's non-full-civ
-- branch), live-verified at T42 on 2026-12-02:
--   LEVY_MILITARY          PARAM_PLAYER_ONE = city-state
--   DIPLOMACY_DECLARE_WAR  PARAM_PLAYER_ONE = us, PARAM_PLAYER_TWO = city-state
--   DIPLOMACY_MAKE_PEACE   PARAM_PLAYER_ONE = us, PARAM_PLAYER_TWO = city-state
__LUA_COMMAND_COMMON__

local me = Game.GetLocalPlayer()
local target = __MCP_PLAYER_ID__
local op = "__MCP_OP__"
local name = Locale.Lookup(PlayerConfigurations[target]:GetCivilizationShortDescription())

local function atWar() return Players[me]:GetDiplomacy():IsAtWarWith(target) end

local function startLevy()
    local influence = Players[me]:GetInfluence()
    local csInfluence = Players[target]:GetInfluence()
    if csInfluence:GetSuzerain() ~= me then
        return nil, "NOT_SUZERAIN|Only the suzerain can levy " .. name .. "'s military, and you are not its suzerain."
    end
    local counter = csInfluence:GetLevyTurnCounter()
    local limit = csInfluence:GetLevyTurnLimit()
    if counter ~= nil and counter >= 0 then
        return nil, "ALREADY_LEVIED|" .. name .. "'s military is already levied (" .. (limit - counter) .. " turns left)."
    end
    local cost = influence:GetLevyMilitaryCost(target)
    local gold = mcpBalance(false)
    if cost > gold then
        return nil, "NOT_ENOUGH_GOLD|Levying " .. name .. "'s military costs " .. cost .. " gold, you have " .. math.floor(gold) .. "."
    end
    if not influence:CanLevyMilitary(target) then
        return nil, "CANNOT_LEVY|The game does not allow levying " .. name .. "'s military right now (it may have no military units)."
    end
    local params = {}
    params[PlayerOperations.PARAM_PLAYER_ONE] = target
    UI.RequestPlayerOperation(me, PlayerOperations.LEVY_MILITARY, params)
    return { cost = cost, turns = limit }
end

local function start()
    if op == "LEVY" then return startLevy() end
    local diplomacy = Players[me]:GetDiplomacy()
    local operation
    if op == "WAR" then
        if atWar() then return nil, "ALREADY_AT_WAR|You are already at war with " .. name .. "." end
        if not diplomacy:CanDeclareWarOn(target) then
            return nil, "CANNOT_DECLARE_WAR|The game does not allow declaring war on " .. name .. " right now (for example shortly after making peace with it)."
        end
        operation = PlayerOperations.DIPLOMACY_DECLARE_WAR
    else
        -- CanMakePeaceWith is also true while at peace, so test the war first.
        if not atWar() then return nil, "NOT_AT_WAR|You are not at war with " .. name .. "." end
        if not diplomacy:CanMakePeaceWith(target) then
            return nil, "CANNOT_MAKE_PEACE|" .. name .. " cannot be offered peace yet (peace is locked for some turns after war is declared)."
        end
        operation = PlayerOperations.DIPLOMACY_MAKE_PEACE
    end
    local params = {}
    params[PlayerOperations.PARAM_PLAYER_ONE] = me
    params[PlayerOperations.PARAM_PLAYER_TWO] = target
    UI.RequestPlayerOperation(me, operation, params)
    return {}
end

local function report(before)
    if op == "WAR" then
        if atWar() then return "WAR_DECLARED|Surprise war on the city-state " .. name .. " — now at war" end
        return nil, "WAR_NOT_DECLARED|War on " .. name .. " was requested but the game does not report a state of war."
    elseif op == "PEACE" then
        if not atWar() then return "ACCEPTED|Peace established with the city-state " .. name end
        return nil, "PEACE_NOT_MADE|Peace with " .. name .. " was requested but the game still reports a state of war."
    end

    local gold = math.floor(mcpBalance(false))
    local counter = Players[target]:GetInfluence():GetLevyTurnCounter()
    if counter == nil or counter < 0 then
        return nil, "LEVY_FAILED|The game did not start the levy of " .. name .. " (gold now " .. gold .. ")."
    end
    -- The units themselves are listed by the batch-wide world watch
    -- (world_watch.lua): they get new ids when they change hands.
    local levied = 0
    for _, u in Players[me]:GetUnits():Members() do
        if u:GetX() ~= -9999 and u:GetOriginalOwner() == target then levied = levied + 1 end
    end
    return "LEVIED|" .. name .. "'s military is yours for " .. before.turns .. " turns, for " .. before.cost
        .. " gold (gold now " .. gold .. "). The " .. levied .. " unit(s) cannot move this turn."
end
