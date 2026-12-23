-- InGame query: the city-states we have met, with envoy and levy state.
--
-- Template tokens (substituted by build_city_states_query in governance.py):
--   __MCP_ONLY_IDS_TAG__  -> nil for every met city-state, or a Lua table of
--                            player ids ({[7]=true}) to list only those
--   __MCP_SENTINEL_TAG__  -> the response sentinel (see _helpers.SENTINEL)
--   LUA_GAME_TEXT         -> mcpLocText (see _helpers.lua_game_text)
--
-- Emits:
--   TOKENS|<envoy tokens we can give>
--   CS|pid|name|type|envoys|suzerainId|suzerainName|canSend|atWar|canLevy|
--      levyCost|levyLeft|suzerainBonus|otherEnvoys     one per city-state
--   QUEST|pid|<what to do>|<reward>   one per quest the city-state has open
--                                     for us, after its CS line
--   WARN|<text>   a lookup that failed
-- Parsed by parse_city_states_response.
__LUA_GAME_TEXT__
local ONLY_IDS = __MCP_ONLY_IDS_TAG__
local me = Game.GetLocalPlayer()
local pInfluence = Players[me]:GetInfluence()
local pDiplo = Players[me]:GetDiplomacy()
print("TOKENS|" .. pInfluence:GetTokensToGive())
local csTypeMap = {}
csTypeMap["LEADER_MINOR_CIV_SCIENTIFIC"] = "Scientific"
csTypeMap["LEADER_MINOR_CIV_CULTURAL"] = "Cultural"
csTypeMap["LEADER_MINOR_CIV_MILITARISTIC"] = "Militaristic"
csTypeMap["LEADER_MINOR_CIV_RELIGIOUS"] = "Religious"
csTypeMap["LEADER_MINOR_CIV_TRADE"] = "Trade"
csTypeMap["LEADER_MINOR_CIV_INDUSTRIAL"] = "Industrial"
for i = 0, 61 do
    if Players[i] and Players[i]:IsAlive() and Players[i]:IsMajor() == false and Players[i]:IsBarbarian() == false and pDiplo:HasMet(i) and (ONLY_IDS == nil or ONLY_IDS[i]) then
        local cfg = PlayerConfigurations[i]
        local name = Locale.Lookup(cfg:GetPlayerName())
        local leaderType = cfg:GetLeaderTypeName() or ""
        local csType = "Unknown"
        local leader = GameInfo.Leaders[leaderType]
        if leader and leader.InheritFrom then
            csType = csTypeMap[leader.InheritFrom] or leader.InheritFrom
        end
        local csInfluence = Players[i]:GetInfluence()
        local envoys = csInfluence:GetTokensReceived(me)
        local suzID = csInfluence:GetSuzerain() or -1
        local suzName = "None"
        if suzID >= 0 and suzID ~= 63 then
            local sCfg = PlayerConfigurations[suzID]
            if sCfg then suzName = Locale.Lookup(sCfg:GetCivilizationShortDescription()) end
        end
        local canSend = pInfluence:CanGiveTokensToPlayer(i) and "1" or "0"
        -- War and levy state, as the game's CityStates.lua reads them.
        -- levyLeft is the turns left on a running levy, -1 when none runs.
        local atWar, canLevy, levyCost, levyLeft = "0", "0", -1, -1
        local okLevy, errLevy = pcall(function()
            atWar = pDiplo:IsAtWarWith(i) and "1" or "0"
            canLevy = pInfluence:CanLevyMilitary(i) and "1" or "0"
            levyCost = pInfluence:GetLevyMilitaryCost(i)
            local counter = csInfluence:GetLevyTurnCounter()
            if counter ~= nil and counter >= 0 then
                levyLeft = csInfluence:GetLevyTurnLimit() - counter
            end
        end)
        if not okLevy then print("WARN|levy lookup failed for player " .. i .. ": " .. tostring(errLevy):gsub("|", "/")) end
        -- The unique bonus its suzerain gets, as the game's CityStates.lua
        -- (GetSuzerainBonusText) reads it: the Description of every trait
        -- of the city-state's leader.
        local suzBonus = ""
        local okBonus, errBonus = pcall(function()
            local texts = {}
            for lt in GameInfo.LeaderTraits() do
                if lt.LeaderType == leaderType then
                    local trait = GameInfo.Traits[lt.TraitType]
                    if trait and trait.Description ~= nil then
                        local t = mcpLocText(trait.Description)
                        if t ~= "" then texts[#texts + 1] = t end
                    end
                end
            end
            suzBonus = table.concat(texts, " ")
        end)
        if not okBonus then print("WARN|suzerain bonus lookup failed for player " .. i .. ": " .. tostring(errBonus):gsub("|", "/")) end
        -- Envoys of the other major civs, as the game's CityStates.lua
        -- collects them (GetTokensReceived for every alive major). A civ we
        -- have not met is listed without its name, like the game's "Unknown".
        -- Emitted as "name:count;name:count", most envoys first.
        local others = ""
        local okOthers, errOthers = pcall(function()
            local rows = {}
            for _, pid in ipairs(PlayerManager.GetAliveMajorIDs()) do
                if pid ~= me then
                    local n = csInfluence:GetTokensReceived(pid)
                    if n and n > 0 then
                        local who = "an unmet civ"
                        if pDiplo:HasMet(pid) then
                            who = Locale.Lookup(PlayerConfigurations[pid]:GetCivilizationShortDescription()):gsub("[|:;]", "/")
                        end
                        rows[#rows + 1] = {who = who, n = n}
                    end
                end
            end
            table.sort(rows, function(a, b) return a.n > b.n end)
            local parts = {}
            for _, r in ipairs(rows) do parts[#parts + 1] = r.who .. ":" .. r.n end
            others = table.concat(parts, ";")
        end)
        if not okOthers then
            others = "?"
            print("WARN|other civs' envoys lookup failed for player " .. i .. ": " .. tostring(errOthers):gsub("|", "/"))
        end
        print("CS|" .. i .. "|" .. name:gsub("|","/") .. "|" .. csType .. "|" .. envoys .. "|" .. suzID .. "|" .. suzName:gsub("|","/") .. "|" .. canSend .. "|" .. atWar .. "|" .. canLevy .. "|" .. levyCost .. "|" .. levyLeft .. "|" .. suzBonus .. "|" .. others)
        -- Its open quests for us, as the game's CityStates.lua (GetQuests)
        -- reads them. The quests manager returns finished text, which names
        -- the unit, district, tech, ... the quest asks for.
        local okQuests, errQuests = pcall(function()
            local questsManager = Game.GetQuestsManager()
            for quest in GameInfo.Quests() do
                if questsManager:HasActiveQuestFromPlayer(me, i, quest.Index) then
                    local task = mcpCleanText(questsManager:GetActiveQuestDescription(me, i, quest.Index))
                    if task == "" then
                        task = quest.QuestType
                        print("WARN|no description for quest " .. quest.QuestType .. " of player " .. i)
                    end
                    print("QUEST|" .. i .. "|" .. task .. "|" .. mcpCleanText(questsManager:GetActiveQuestReward(me, i, quest.Index)))
                end
            end
        end)
        if not okQuests then print("WARN|quest lookup failed for player " .. i .. ": " .. tostring(errQuests):gsub("|", "/")) end
    end
end
print("__MCP_SENTINEL_TAG__")
