-- send_envoy: send one envoy to a city-state (InGame context). It is the
-- command part of command_start.lua, which explains start() and report().
--   __MCP_PLAYER_ID__   the city-state's player id (set by
--                       governance.build_send_envoy)

local me = Game.GetLocalPlayer()
local target = __MCP_PLAYER_ID__

-- Our envoys left to send, and those we have at the city-state.
local function counts()
    return Players[me]:GetInfluence():GetTokensToGive(), Players[target]:GetInfluence():GetTokensReceived(me)
end

local function start()
    if Players[target] == nil or not Players[target]:IsAlive() then
        return nil, "CANNOT_SEND|There is no living player with id " .. target
    end
    local influence = Players[me]:GetInfluence()
    if influence:GetTokensToGive() <= 0 then return nil, "NO_ENVOYS|No envoy tokens available" end
    if not influence:CanGiveTokensToPlayer(target) then
        return nil, "CANNOT_SEND|Cannot send envoy to player " .. target
    end
    local left, there = counts()
    local params = {}
    params[PlayerOperations.PARAM_PLAYER_ONE] = target
    params[PlayerOperations.PARAM_FLAGS] = 0
    UI.RequestPlayerOperation(me, PlayerOperations.GIVE_INFLUENCE_TOKEN, params)
    return { left = left, there = there }
end

local function report(before)
    local left, there = counts()
    local name = Locale.Lookup(PlayerConfigurations[target]:GetPlayerName())
    if left >= before.left and there <= before.there then
        return nil, "ENVOY_NOT_SENT|The game accepted the order, but no envoy went to " .. name .. "."
    end
    return "ENVOY_SENT|" .. name .. "|your envoys there: " .. there .. "|left to send: " .. left
end
