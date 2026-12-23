-- Game overview, emitted as natural text (the Game Overview section of
-- get_full_game_state): turn, score, yields, research, units, exploration,
-- religion slots, enabled victories, era score and score rankings.
--
-- This file is a TEMPLATE loaded by build_overview_query() in overview.py.
--   __MCP_SENTINEL_TAG__  the response sentinel (see _helpers.SENTINEL).
-- The line holding the max-religions snippet placeholder is replaced with the
-- maxReligions() helper (LUA_MAX_RELIGIONS in _helpers.py).
local id = Game.GetLocalPlayer()
local p = Players[id]
local cfg = PlayerConfigurations[id]
local tr = p:GetTreasury()
local te = p:GetTechs()
local cu = p:GetCulture()
local re = p:GetReligion()
local pDiplo = p:GetDiplomacy()

-- Yields are rounded to one decimal before formatting (as the text always
-- was), so a rate of -0.04 shows as 0 and raises no deficit warning.
local function r1(x) return tonumber(string.format("%.1f", x)) end

-- ── Header: turn, civ, score, difficulty, speed ─────────────────────────
local turn = Game.GetCurrentGameTurn()
local maxTurns = GameConfiguration.GetValue("GAME_MAX_TURNS") or 0
local civName = Locale.Lookup(cfg:GetCivilizationShortDescription())
local leaderName = Locale.Lookup(cfg:GetLeaderName())
local myScore = p:GetScore()

local diffName = "Unknown"
pcall(function()
    local diffHash = cfg:GetHandicapTypeID()
    for d in GameInfo.Difficulties() do
        if GameConfiguration.MakeHash(d.DifficultyType) == diffHash then
            diffName = Locale.Lookup(d.Name)
            break
        end
    end
end)

local speedStr = ""
pcall(function()
    local gsRow = GameInfo.GameSpeeds[Game.GetGameSpeedType()]
    if gsRow then
        local gsName = Locale.Lookup(gsRow.Name)
        local gsMult = gsRow.CostMultiplier or 100
        if gsMult ~= 100 then
            speedStr = " | " .. gsName .. " speed (" .. gsMult .. "% costs)"
        else
            speedStr = " | " .. gsName .. " speed"
        end
    end
end)

local turnStr = tostring(turn)
if maxTurns > 0 then turnStr = turnStr .. "/" .. maxTurns end
print("Turn " .. turnStr .. " | " .. civName .. " (" .. leaderName .. ") | Score: " .. myScore
    .. " | " .. diffName .. speedStr)

-- ── Units: count, breakdown by type, maintenance ────────────────────────
local nUnits = 0
local unitCounts = {}
local unitMaint = 0
for _, u in p:GetUnits():Members() do
    nUnits = nUnits + 1
    local entry = GameInfo.Units[u:GetType()]
    if entry then
        local shortName = Locale.Lookup(entry.Name)
        unitCounts[shortName] = (unitCounts[shortName] or 0) + 1
        unitMaint = unitMaint + (entry.Maintenance or 0)
    end
end

-- ── Gold, science, culture, faith, favor ────────────────────────────────
-- Balances are rounded down, as the game's top panel shows them: a balance
-- of 143.9 cannot pay for a 144 purchase.
local gold = math.floor(tr:GetGoldBalance())
local goldIncome = r1(tr:GetGoldYield())
local totalMaint = r1(tr:GetTotalMaintenance())
local goldPerTurn = r1(tr:GetGoldYield() - tr:GetTotalMaintenance())

-- Favor per turn from the engine, as the game's top panel shows it
-- (TopPanel_Expansion2.lua).
local favorPerTurn = p:GetFavorPerTurn()

local goldLine = "Gold: " .. string.format("%d (%+.0f/turn)", gold, goldPerTurn)
if goldPerTurn < 0 then
    goldLine = goldLine .. " !! DEFICIT: treasury empty in ~" .. math.floor(gold / -goldPerTurn) .. " turns"
end
if goldIncome > 0 or totalMaint > 0 then
    goldLine = goldLine .. string.format(" | Income: %.0f | Maintenance: -%.0f", goldIncome, totalMaint)
        .. " (from units: " .. unitMaint .. ")"
end
goldLine = goldLine
    .. string.format(" | Science: %.1f/turn | Culture: %.1f/turn", r1(te:GetScienceYield()), r1(cu:GetCultureYield()))
    .. string.format(" | Faith: %d (%+.1f/turn)", math.floor(re:GetFaithBalance()), r1(re:GetFaithYield()))
    .. string.format(" | Favor: %d (%+d/turn)", p:GetFavor(), favorPerTurn)
print(goldLine)

-- ── Research and civic ──────────────────────────────────────────────────
local techName = "None"
local techIdx = te:GetResearchingTech()
if techIdx >= 0 then techName = Locale.Lookup(GameInfo.Technologies[techIdx].Name) end
local civicName = "None"
local civicIdx = cu:GetProgressingCivic()
if civicIdx >= 0 then civicName = Locale.Lookup(GameInfo.Civics[civicIdx].Name) end
print("Research: " .. techName .. " | Civic: " .. civicName)

-- ── Cities, population, units ───────────────────────────────────────────
local nCities = 0
local totalPop = 0
for _, c in p:GetCities():Members() do
    nCities = nCities + 1
    totalPop = totalPop + c:GetPopulation()
end
local unitLine = "Cities: " .. nCities .. " | Population: " .. totalPop .. " | Units: " .. nUnits
local breakdown = {}
for name, count in pairs(unitCounts) do
    table.insert(breakdown, {name = name, count = count})
end
if #breakdown > 0 then
    table.sort(breakdown, function(a, b)
        if a.count ~= b.count then return a.count > b.count end
        return a.name < b.name
    end)
    local parts = {}
    for _, e in ipairs(breakdown) do table.insert(parts, e.count .. " " .. e.name) end
    unitLine = unitLine .. " — " .. table.concat(parts, ", ")
end
print(unitLine)

-- ── Exploration ─────────────────────────────────────────────────────────
local pVis = PlayersVisibility[id]
local revLand, totalLand = 0, 0
for i = 0, Map.GetPlotCount() - 1 do
    local plot = Map.GetPlotByIndex(i)
    if not plot:IsWater() then
        totalLand = totalLand + 1
        if pVis:IsRevealed(plot:GetX(), plot:GetY()) then revLand = revLand + 1 end
    end
end
if totalLand > 0 then
    print("Explored: " .. math.floor(revLand * 100 / totalLand) .. "% of land ("
        .. revLand .. "/" .. totalLand .. " tiles)")
end

-- ── Religion slots ──────────────────────────────────────────────────────
__LUA_MAX_RELIGIONS__
local nReligions = 0
local ourReligion = nil
local knownReligions = {}  -- "Civ: Religion" for us and the civs we have met
for i = 0, 62 do
    if Players[i] and Players[i]:IsMajor() and Players[i]:IsAlive() then
        local rType = Players[i]:GetReligion():GetReligionTypeCreated()
        if rType >= 0 then
            nReligions = nReligions + 1
            if i == id or pDiplo:HasMet(i) then
                local rEntry = GameInfo.Religions[rType]
                local rName = rEntry and Locale.Lookup(rEntry.Name) or "Unknown"
                if i == id then ourReligion = rName end
                table.insert(knownReligions,
                    Locale.Lookup(PlayerConfigurations[i]:GetCivilizationShortDescription()) .. ": " .. rName)
            end
        end
    end
end
local relMax = maxReligions()
if relMax > 0 then
    if ourReligion then
        print("Religion: " .. ourReligion .. " (" .. nReligions .. "/" .. relMax .. " slots)")
    elseif nReligions >= relMax then
        print("Religion: NONE — all " .. relMax .. " slots filled (" .. table.concat(knownReligions, ", ") .. ")")
    else
        print("Religion: none yet (" .. (relMax - nReligions) .. "/" .. relMax
            .. " slots remaining — Great Prophet needed)")
    end
end

-- ── Enabled victories (only shown when some are disabled) ───────────────
local victoryTypes = {
    {"VICTORY_TECHNOLOGY", "Science"},
    {"VICTORY_CONQUEST", "Domination"},
    {"VICTORY_CULTURE", "Culture"},
    {"VICTORY_RELIGIOUS", "Religious"},
    {"VICTORY_DIPLOMATIC", "Diplomatic"},
}
local vEnabled, vDisabled = {}, {}
for _, v in ipairs(victoryTypes) do
    local row = GameInfo.Victories[v[1]]
    local ok, en = false, false
    if row then ok, en = pcall(function() return Game.IsVictoryEnabled(row.Index) end) end
    if ok and en then table.insert(vEnabled, v[2]) else table.insert(vDisabled, v[2]) end
end
if #vEnabled == 0 then
    print("Victory: all disabled (" .. table.concat(vDisabled, ", ") .. ")")
elseif #vDisabled > 0 then
    print("Victory: " .. table.concat(vEnabled, ", ") .. " only (disabled: " .. table.concat(vDisabled, ", ") .. ")")
end

-- ── Era score ───────────────────────────────────────────────────────────
-- Same comparisons as the game's EraProgressPanel.lua: a score equal to the
-- golden threshold is a Golden Age, and a score equal to the dark threshold
-- is a Normal Age (only below it is a Dark Age).
local eraManager = Game.GetEras()
local eraEntry = GameInfo.Eras[eraManager:GetCurrentEra()]
local eraName = eraEntry and Locale.Lookup(eraEntry.Name) or "Unknown"
local eraScore = eraManager:GetPlayerCurrentScore(id)
local darkThresh = eraManager:GetPlayerDarkAgeThreshold(id)
local goldenThresh = eraManager:GetPlayerGoldenAgeThreshold(id)
local eraStatus = ""
if eraScore >= goldenThresh then
    eraStatus = " -> GOLDEN AGE"
elseif eraScore < darkThresh then
    eraStatus = " !! " .. (darkThresh - eraScore) .. " short of avoiding Dark Age"
end
-- Turns left, as EraProgressPanel.lua shows them: exact once the countdown to
-- the next era has started, before that a range from the era's earliest to its
-- latest end (the earliest end still has the whole countdown ahead of it).
local eraTurns
local eraCountdown = eraManager:GetNextEraCountdown() + 1  -- 0 is the last turn
if eraManager:GetCurrentEra() == eraManager:GetFinalEra() then
    eraTurns = "final era"
elseif eraCountdown > 0 then
    eraTurns = "ends in " .. eraCountdown .. (eraCountdown == 1 and " turn" or " turns")
else
    local minLeft = math.max(eraManager:GetCurrentEraMinimumEndTurn() - turn,
        GlobalParameters.NEXT_ERA_TURN_COUNTDOWN)
    local maxLeft = math.max(eraManager:GetCurrentEraMaximumEndTurn() - turn, 0)
    eraTurns = "ends in " .. (minLeft == maxLeft and minLeft or (minLeft .. "-" .. maxLeft)) .. " turns"
end
print("Era: " .. eraName .. " (" .. eraTurns .. ") | Score: " .. eraScore .. " (Dark Age: below " .. darkThresh
    .. ", Golden Age: " .. goldenThresh .. " or more)" .. eraStatus)

-- ── Score rankings among us and the civs we have met ────────────────────
local scores = {{name = civName, score = myScore, order = 0}}
for i = 0, 62 do
    if i ~= id and Players[i] and Players[i]:IsAlive() and Players[i]:IsMajor() and pDiplo:HasMet(i) then
        table.insert(scores, {
            name = Locale.Lookup(PlayerConfigurations[i]:GetCivilizationShortDescription()),
            score = Players[i]:GetScore(),
            order = i + 1,
        })
    end
end
if #scores > 1 then
    table.sort(scores, function(a, b)
        if a.score ~= b.score then return a.score > b.score end
        return a.order < b.order
    end)
    local parts = {}
    for _, s in ipairs(scores) do table.insert(parts, s.name .. " " .. s.score) end
    print("Rankings: " .. table.concat(parts, " > "))
end

print("__MCP_SENTINEL_TAG__")
