-- Cast this player's votes on one World Congress resolution (InGame context).
--
-- Template tokens (substituted by build_congress_vote in congress.py):
--   __MCP_SENTINEL_TAG__    -> the response sentinel (see _helpers.SENTINEL)
--   __MCP_RESOLUTION_HASH__ -> resolution type hash (integer)
--   __MCP_OPTION__          -> 1 for option A, 2 for option B
--   __MCP_TARGET_INDEX__    -> 0-based position in the resolution's target list
--   __MCP_NUM_VOTES__       -> how many votes to cast
--
-- Live-verified 2026-12-05: the vote registers at once (the favor is charged
-- on the next round-trip) and counts even if WORLD_CONGRESS_SUBMIT_TURN is
-- never sent. The operation is silently ignored for a player that is not the
-- local player, so this only works for the seat the session opened for.
--
-- Emits OK:VOTED|name|optionLabel|targetName|votes|cost or ERR:<reason>|text.

local function bail(msg)
    print(msg)
    print("__MCP_SENTINEL_TAG__")
end

local me = Game.GetLocalPlayer()
local hash = __MCP_RESOLUTION_HASH__
local option = __MCP_OPTION__
local targetIndex = __MCP_TARGET_INDEX__
local numVotes = __MCP_NUM_VOTES__

local wc = Game.GetWorldCongress()
if not wc then bail("ERR:NO_WORLD_CONGRESS|This game has no World Congress") return end
if not wc:IsInSession() then
    bail("ERR:NOT_IN_SESSION|The World Congress is not in session. It opens after end_turn() on the turn the game state announces it.")
    return
end
if option ~= 1 and option ~= 2 then
    bail("ERR:BAD_OPTION|option must be 1 (A) or 2 (B)")
    return
end

local found = nil
local known = {}
for _, res in ipairs(wc:GetResolutions() or {}) do
    known[#known + 1] = tostring(res.Type)
    if res.Type == hash then found = res end
end
if not found then
    bail("ERR:UNKNOWN_RESOLUTION|No resolution with hash " .. tostring(hash)
        .. " in this session. Hashes: " .. table.concat(known, ", "))
    return
end

local nTargets = found.PossibleTargets and #found.PossibleTargets or 0
if nTargets > 0 and (targetIndex < 0 or targetIndex >= nTargets) then
    bail("ERR:BAD_TARGET|target_index must be between 0 and " .. (nTargets - 1))
    return
end

-- costs[v - 1] is the total favor for v votes on one resolution.
local costs = wc:GetVotesandFavorCost()
local cost = costs[numVotes - 1]
if numVotes < 1 or cost == nil then
    bail("ERR:BAD_VOTES|num_votes must be between 1 and " .. ((costs.MaxVotes or 0) + 1))
    return
end
local favor = Players[me]:GetFavor()
if cost > favor then
    bail("ERR:NOT_ENOUGH_FAVOR|" .. numVotes .. " votes cost " .. cost
        .. " favor, you have " .. favor)
    return
end

local kParams = {}
kParams[PlayerOperations.PARAM_RESOLUTION_TYPE] = hash
kParams[PlayerOperations.PARAM_WORLD_CONGRESS_VOTES] = numVotes
kParams[PlayerOperations.PARAM_RESOLUTION_OPTION] = option
kParams[PlayerOperations.PARAM_RESOLUTION_SELECTION] = targetIndex
UI.RequestPlayerOperation(me, PlayerOperations.WORLD_CONGRESS_RESOLUTION_VOTE, kParams)

local gRes = GameInfo.Resolutions[hash]
local name = gRes and Locale.Lookup(gRes.Name) or tostring(hash)
local targetText = ""
if nTargets > 0 then
    local tgt = found.PossibleTargets[targetIndex + 1]
    if found.TargetType == "PlayerType" then
        local pid = tonumber(tgt)
        if pid and PlayerConfigurations[pid] then
            targetText = Locale.Lookup(PlayerConfigurations[pid]:GetCivilizationShortDescription())
        end
    else
        local ok, text = pcall(Locale.Lookup, tostring(tgt))
        targetText = ok and text or tostring(tgt)
    end
end
print("OK:VOTED|" .. name:gsub("|", "/") .. "|" .. (option == 1 and "A" or "B") .. "|"
    .. targetText:gsub("|", "/") .. "|" .. numVotes .. "|" .. cost)
print("__MCP_SENTINEL_TAG__")
