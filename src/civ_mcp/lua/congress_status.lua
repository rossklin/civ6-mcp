-- World Congress status, resolutions and the votes of the last session
-- (InGame context).
--
-- Template tokens (substituted by build_world_congress_query in congress.py):
--   __MCP_SENTINEL_TAG__ -> the response sentinel (see _helpers.SENTINEL)
--
-- Engine behaviour this relies on (live-verified 2026-12-05, see
-- docs/engine-and-project-notes.md, "World Congress"):
--   * GetMeetingStatus().TurnsLeft is one lower than the number the game's
--     own button shows. 0 means the session opens when this turn ends.
--   * Before the era in GlobalParameters.WORLD_CONGRESS_INITIAL_ERA (Medieval)
--     there is no congress, but the meeting counter runs all the same and
--     reads TurnsLeft 0 once it has run out (seen 2026-12-08 on T30 of a
--     quick-speed game in the Ancient era). The game's own UI hides the
--     congress button on the same era check (DiplomacyRibbon_Expansion2.lua).
--   * GetResolutions() is empty before the first session. While a session is
--     open it lists the resolutions to vote on. Afterwards it lists the
--     resolutions that passed, with ChosenLabel ("A" or "B") and ChosenThing.
--     Its Winner field is not the winning option.
--   * GetReview(player) holds every player's votes of the last session.
--
-- Emits:
--   WC_STATUS|inSession|turnsLeft|favor|maxVotes|cost,cost,...|firstEra
--     firstEra is empty once the congress exists; before that it is the name
--     of the era of the first session, and turnsLeft means nothing.
--   WC_NEVER   only when the era of the first session does not exist (a mod
--     that removes the congress); turnsLeft means nothing then either.
--   WC_RES|hash|type|name|targetKind|effectA|effectB|isPassed|winner|chosen|idx:name~idx:name
--   WC_VOTE|type|playerId|civName|optionLabel|votes|target
--   WC_PROP|senderId|senderName|targetId|targetName|type|description
-- or ERR:NO_WORLD_CONGRESS when the game has no World Congress.

local me = Game.GetLocalPlayer()
local pDiplo = Players[me]:GetDiplomacy()
local wc = Game.GetWorldCongress()
if not wc then
    print("ERR:NO_WORLD_CONGRESS|World Congress not available yet")
    print("__MCP_SENTINEL_TAG__")
    return
end

local function clean(s)
    return (tostring(s or ""):gsub("|", "/"):gsub("~", "-"))
end

local function lookup(key)
    if key == nil then return "" end
    local ok, text = pcall(Locale.Lookup, tostring(key))
    if ok and text then return text end
    return tostring(key)
end

local function civName(pid)
    if pid ~= nil and PlayerConfigurations[pid] and (pid == me or pDiplo:HasMet(pid)) then
        return lookup(PlayerConfigurations[pid]:GetCivilizationShortDescription())
    end
    return "Unmet Player"
end

-- A target is a player id for PlayerType resolutions and a text key otherwise.
local function targetName(targetType, value)
    if value == nil then return "" end
    if targetType == "PlayerType" then
        local pid = tonumber(value)
        if pid == nil or pid < 0 then return "" end
        return civName(pid)
    end
    return lookup(value)
end

local inSession = wc:IsInSession()
local meeting = wc:GetMeetingStatus()
local turnsLeft = meeting and meeting.TurnsLeft or -1
local favor = Players[me]:GetFavor()
local costs = wc:GetVotesandFavorCost()
local maxVotes = costs.MaxVotes or 5
local costParts = {}
for i = 0, maxVotes do
    costParts[#costParts + 1] = tostring(costs[i] or 0)
end
-- No congress before its first era, whatever the meeting counter says. A mod
-- can set an era that does not exist, and then there is never a congress.
local firstEra = ""
local neverHeld = false
local initialEra = tonumber(GlobalParameters.WORLD_CONGRESS_INITIAL_ERA)
if initialEra == nil then
    print("WARN:WC_INITIAL_ERA|GlobalParameters.WORLD_CONGRESS_INITIAL_ERA is not set")
elseif not inSession and Game.GetEras():GetCurrentEra() < initialEra then
    local eraRow = GameInfo.Eras[initialEra]
    if eraRow then firstEra = lookup(eraRow.Name) else neverHeld = true end
end

print("WC_STATUS|" .. tostring(inSession) .. "|" .. turnsLeft .. "|" .. favor
    .. "|" .. maxVotes .. "|" .. table.concat(costParts, ",") .. "|" .. clean(firstEra))
if neverHeld then print("WC_NEVER") end

local ress = wc:GetResolutions()
if ress then
    for _, res in ipairs(ress) do
        local gRes = GameInfo.Resolutions[res.Type]
        local typeName = gRes and gRes.ResolutionType or ("HASH_" .. tostring(res.Type))
        local name = gRes and lookup(gRes.Name) or "Unknown"
        local targetKind = gRes and (gRes.TargetKind or "") or ""
        local effectA = gRes and lookup(gRes.Effect1Description) or ""
        local effectB = gRes and lookup(gRes.Effect2Description) or ""
        local isPassed = "0"
        local winner = -1
        local chosen = ""
        if not inSession then
            isPassed = "1"
            -- ChosenLabel names the option that passed. res.Winner does not:
            -- it was 1 for a resolution that passed as A.
            if res.ChosenLabel == "A" then winner = 0
            elseif res.ChosenLabel == "B" then winner = 1 end
            chosen = targetName(res.TargetType, res.ChosenThing)
        end
        local targets = {}
        if res.PossibleTargets then
            for ti, tgt in ipairs(res.PossibleTargets) do
                -- The vote operation takes the 0-based position in this list.
                targets[#targets + 1] = (ti - 1) .. ":" .. clean(targetName(res.TargetType, tgt))
            end
        end
        print("WC_RES|" .. res.Type .. "|" .. typeName .. "|" .. clean(name) .. "|"
            .. clean(targetKind) .. "|" .. clean(effectA) .. "|" .. clean(effectB) .. "|"
            .. isPassed .. "|" .. winner .. "|" .. clean(chosen) .. "|"
            .. table.concat(targets, "~"))
    end
end

if inSession then
    local props = wc:GetProposals()
    if props then
        for _, prop in ipairs(props) do
            local sid = prop.SenderID or -1
            local tid = prop.TargetID or -1
            local sName = sid >= 0 and civName(sid) or "Unknown"
            local tName = tid >= 0 and civName(tid) or "Unknown"
            print("WC_PROP|" .. sid .. "|" .. clean(sName) .. "|" .. tid .. "|"
                .. clean(tName) .. "|" .. tostring(prop.Type or 0) .. "|"
                .. clean(lookup(prop.Description)))
        end
    end
else
    -- Who voted for what in the last session.
    local ok, review = pcall(function() return wc:GetReview(me) end)
    if not ok then
        print("WARN:WC_REVIEW|" .. clean(review))
    elseif review and review.Resolutions then
        for _, res in pairs(review.Resolutions) do
            local gRes = GameInfo.Resolutions[res.Type]
            local typeName = gRes and gRes.ResolutionType or ("HASH_" .. tostring(res.Type))
            if res.PlayerSelections then
                for _, sel in pairs(res.PlayerSelections) do
                    local pid = tonumber(sel.PlayerID)
                    print("WC_VOTE|" .. typeName .. "|" .. tostring(pid) .. "|"
                        .. clean(civName(pid)) .. "|" .. clean(sel.OptionChosenLabel) .. "|"
                        .. tostring(sel.Votes or 0) .. "|"
                        .. clean(targetName(res.TargetType, sel.ResolutionTarget)))
                end
            end
        end
    end
end
print("__MCP_SENTINEL_TAG__")
