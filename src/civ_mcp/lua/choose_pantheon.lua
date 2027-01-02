-- choose_pantheon: found a pantheon (InGame context). It is the command part of
-- command_start.lua, which explains start() and report().
--   __MCP_BELIEF__   quoted type name (set by religion.build_choose_pantheon)
--
-- The request is the one of ReligionScreen.lua, insert mode included.

local me = Game.GetLocalPlayer()
local BELIEF = __MCP_BELIEF__

local function start()
    if Players[me]:GetReligion():GetPantheon() >= 0 then
        return nil, "ALREADY_HAS_PANTHEON|You already have a pantheon"
    end
    local belief = GameInfo.Beliefs[BELIEF]
    if belief == nil then return nil, "BELIEF_NOT_FOUND|" .. BELIEF end
    if belief.BeliefClassType ~= "BELIEF_CLASS_PANTHEON" then
        return nil, "NOT_A_PANTHEON|" .. BELIEF .. " is not a pantheon belief. get_pantheon_beliefs lists the available ones."
    end
    local before = { index = belief.Index, name = Locale.Lookup(belief.Name) }
    local params = {}
    params[PlayerOperations.PARAM_BELIEF_TYPE] = belief.Hash
    params[PlayerOperations.PARAM_INSERT_MODE] = PlayerOperations.VALUE_EXCLUSIVE
    UI.RequestPlayerOperation(me, PlayerOperations.FOUND_PANTHEON, params)
    return before
end

local function report(before)
    if Players[me]:GetReligion():GetPantheon() ~= before.index then
        return nil, "PANTHEON_NOT_FOUNDED|The game did not accept " .. before.name
            .. ". You may not have enough faith, or another civilization has the belief (see get_pantheon_beliefs)."
    end
    return "PANTHEON_FOUNDED|" .. before.name
end
