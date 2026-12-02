-- City-state operations: classify a player, levy its military, declare war
-- on it or make peace with it (InGame context).
--
-- This file is a TEMPLATE loaded by build_city_state_op() in governance.py.
-- Tags substituted before the Lua is sent to the game:
--   __MCP_SENTINEL_TAG__  -> the response sentinel (see _helpers.SENTINEL)
--   __MCP_PLAYER_ID__     -> the target player id
--   __MCP_OP__            -> KIND | LEVY | WAR | PEACE
--
-- City-states do not use diplomacy sessions. The game's own UI sends plain
-- player operations for them (CityStates.lua OnLevyMilitary /
-- OnChangeWarPeaceStatus, DeclareWarPopup.lua DeclareWar's non-full-civ
-- branch), live-verified at T42 on 2026-12-02:
--   LEVY_MILITARY          PARAM_PLAYER_ONE = city-state
--   DIPLOMACY_DECLARE_WAR  PARAM_PLAYER_ONE = us, PARAM_PLAYER_TWO = city-state
--   DIPLOMACY_MAKE_PEACE   PARAM_PLAYER_ONE = us, PARAM_PLAYER_TWO = city-state
-- The effect of a request is NOT visible in the same script: the caller
-- confirms it on a later round-trip with city_state_status.lua.
--
-- Output, one line:
--   KIND|MAJOR, KIND|CITY_STATE|<name>, KIND|OTHER|<why>   (op KIND, and op
--       WAR / PEACE on a player that is not a city-state)
--   OK:LEVY_REQUESTED|<name>|<gold cost>|<turns>
--   OK:WAR_REQUESTED|<name>
--   OK:PEACE_REQUESTED|<name>
--   ERR:<CODE>|<reason>

local me = Game.GetLocalPlayer()
local target = __MCP_PLAYER_ID__
local op = "__MCP_OP__"

local function run()
    local p = Players[target]
    if p == nil or not p:IsAlive() then
        return "KIND|OTHER|there is no living player with id " .. target
    end
    if target == me then return "KIND|OTHER|player " .. target .. " is yourself" end
    if p:IsMajor() then return "KIND|MAJOR" end
    -- Players 62 (free cities) and 63 (barbarians) are non-major too.
    if target >= 62 or p:IsBarbarian() then
        return "KIND|OTHER|player " .. target .. " is not a city-state (free cities or barbarians)"
    end
    local pDiplo = Players[me]:GetDiplomacy()
    if not pDiplo:HasMet(target) then
        return "KIND|OTHER|you have not met player " .. target
    end
    local name = Locale.Lookup(PlayerConfigurations[target]:GetCivilizationShortDescription()):gsub("|", "/")
    if op == "KIND" then return "KIND|CITY_STATE|" .. name end

    if op == "LEVY" then
        local pInfluence = Players[me]:GetInfluence()
        local csInfluence = p:GetInfluence()
        local suzerain = csInfluence:GetSuzerain()
        if suzerain ~= me then
            return "ERR:NOT_SUZERAIN|Only the suzerain can levy " .. name .. "'s military, and you are not its suzerain."
        end
        local counter = csInfluence:GetLevyTurnCounter()
        local limit = csInfluence:GetLevyTurnLimit()
        if counter ~= nil and counter >= 0 then
            return "ERR:ALREADY_LEVIED|" .. name .. "'s military is already levied (" .. (limit - counter) .. " turns left)."
        end
        local cost = pInfluence:GetLevyMilitaryCost(target)
        local gold = Players[me]:GetTreasury():GetGoldBalance()
        if cost > gold then
            return "ERR:NOT_ENOUGH_GOLD|Levying " .. name .. "'s military costs " .. cost .. " gold, you have " .. math.floor(gold) .. "."
        end
        if not pInfluence:CanLevyMilitary(target) then
            return "ERR:CANNOT_LEVY|The game does not allow levying " .. name .. "'s military right now (it may have no military units)."
        end
        local params = {}
        params[PlayerOperations.PARAM_PLAYER_ONE] = target
        UI.RequestPlayerOperation(me, PlayerOperations.LEVY_MILITARY, params)
        return "OK:LEVY_REQUESTED|" .. name .. "|" .. cost .. "|" .. limit
    end

    local params = {}
    params[PlayerOperations.PARAM_PLAYER_ONE] = me
    params[PlayerOperations.PARAM_PLAYER_TWO] = target
    if op == "WAR" then
        if pDiplo:IsAtWarWith(target) then
            return "ERR:ALREADY_AT_WAR|You are already at war with " .. name .. "."
        end
        if not pDiplo:CanDeclareWarOn(target) then
            return "ERR:CANNOT_DECLARE_WAR|The game does not allow declaring war on " .. name .. " right now (for example shortly after making peace with it)."
        end
        UI.RequestPlayerOperation(me, PlayerOperations.DIPLOMACY_DECLARE_WAR, params)
        return "OK:WAR_REQUESTED|" .. name
    end
    if op == "PEACE" then
        -- CanMakePeaceWith is also true while at peace, so test the war first.
        if not pDiplo:IsAtWarWith(target) then
            return "ERR:NOT_AT_WAR|You are not at war with " .. name .. "."
        end
        if not pDiplo:CanMakePeaceWith(target) then
            return "ERR:CANNOT_MAKE_PEACE|" .. name .. " cannot be offered peace yet (peace is locked for some turns after war is declared)."
        end
        UI.RequestPlayerOperation(me, PlayerOperations.DIPLOMACY_MAKE_PEACE, params)
        return "OK:PEACE_REQUESTED|" .. name
    end
    return "ERR:UNKNOWN_OP|" .. op
end

local ok, res = pcall(run)
if ok then
    print(res)
else
    print("ERR:CITY_STATE_OP_FAILED|" .. tostring(res):gsub("|", "/"))
end
print("__MCP_SENTINEL_TAG__")
