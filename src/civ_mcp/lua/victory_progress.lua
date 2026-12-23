-- Victory progress of every major civ, emitted as natural text (the Victory
-- Progress section of get_full_game_state). InGame context.
--
-- This file is a TEMPLATE loaded by build_victory_progress_query() in victory.py.
--   __MCP_SENTINEL_TAG__  the response sentinel (see _helpers.SENTINEL).
--   LUA_PRODUCTION_CHECK  mcpProductionStartCheck, with mcpCleanText and
--                         mcpLocText (see _helpers.lua_production_check).
--   LUA_MAX_RELIGIONS     maxReligions() (see _helpers).
--
-- Follows the game's World Rankings screen: WorldRankings.lua and, for
-- Gathering Storm, WorldRankings_Expansion2.lua. As there:
--   * Civs we have not met are listed without a name, with the same numbers.
--     What the screen only shows in the tooltip of a civ we have met (techs,
--     military strength, tourism and dominance) is left out for them.
--   * A victory type that is not enabled is not shown.
--
-- Each block runs in its own pcall: one that fails says so in the text and
-- prints an MCP_TRACE line, which the Python side logs as a warning.
__LUA_PRODUCTION_CHECK__
__LUA_MAX_RELIGIONS__
local me = Game.GetLocalPlayer()
local myDiplo = Players[me]:GetDiplomacy()
local myCulture = Players[me]:GetCulture()

local function round(x) return math.floor(x + 0.5) end

-- A number without a needless ".0": 50, 33.5
local function num(x)
    if x == math.floor(x) then return string.format("%.0f", x) end
    return string.format("%.1f", x)
end

local function known(pid) return pid == me or myDiplo:HasMet(pid) end

local function civName(pid)
    if not known(pid) then return "Unmet civ" end
    return mcpLocText(PlayerConfigurations[pid]:GetCivilizationShortDescription())
end

local majors = {}
for _, pid in ipairs(PlayerManager.GetAliveMajorIDs()) do
    majors[#majors + 1] = {id = pid, p = Players[pid], known = known(pid), name = civName(pid)}
end

-- The majors ordered by key(m), highest first; ties keep the player order.
local function ranked(key)
    local rows = {}
    for i, m in ipairs(majors) do rows[i] = {m = m, k = key(m), i = i} end
    table.sort(rows, function(a, b)
        if a.k ~= b.k then return a.k > b.k end
        return a.i < b.i
    end)
    local out = {}
    for i, r in ipairs(rows) do out[i] = r.m end
    return out
end

local function row(m, fields)
    print("  " .. m.name .. ": " .. table.concat(fields, " | ") .. (m.id == me and " <--" or ""))
end

local function enabled(victoryType)
    return GameInfo.Victories[victoryType] ~= nil and Game.IsVictoryEnabled(victoryType)
end

local function block(title, fn)
    local ok, err = pcall(fn)
    if not ok then
        print("MCP_TRACE|" .. title .. " failed: " .. tostring(err))
        print("  (" .. title .. " could not be read completely)")
    end
    print("")
end

-- ── Science ─────────────────────────────────────────────────────────────
-- The project milestones in order. Gathering Storm replaces the three Mars
-- projects of the base game with one and adds the Exoplanet Expedition, so
-- only the projects that exist in the running game are used.
local milestones = {}
for _, projectType in ipairs({
    "PROJECT_LAUNCH_EARTH_SATELLITE",
    "PROJECT_LAUNCH_MOON_LANDING",
    "PROJECT_LAUNCH_MARS_REACTOR",
    "PROJECT_LAUNCH_MARS_HABITATION",
    "PROJECT_LAUNCH_MARS_HYDROPONICS",
    "PROJECT_LAUNCH_MARS_BASE",
    "PROJECT_LAUNCH_EXOPLANET_EXPEDITION",
}) do
    local info = GameInfo.Projects[projectType]
    if info then milestones[#milestones + 1] = info end
end
local exoplanet = GameInfo.Projects["PROJECT_LAUNCH_EXOPLANET_EXPEDITION"]

local function projectDone(p, info)
    return p:GetStats():GetNumProjectsAdvanced(info.Index) > 0
end

-- Percentage done of an unfinished project in the city that is furthest.
local function projectPercent(p, info)
    local best = 0
    for _, city in p:GetCities():Members() do
        local bq = city:GetBuildQueue()
        local cost = bq:GetProjectCost(info.Index)
        if cost > 0 then best = math.max(best, bq:GetProjectProgress(info.Index) / cost) end
    end
    return math.floor(best * 100)
end

local function spaceportCount(p)
    local n = 0
    local spaceport = GameInfo.Districts["DISTRICT_SPACEPORT"].Index
    for _, d in p:GetDistricts():Members() do
        if d:GetType() == spaceport and d:IsComplete() then n = n + 1 end
    end
    return n
end

local function milestonesDone(p)
    local n = 0
    for _, info in ipairs(milestones) do
        if projectDone(p, info) then n = n + 1 end
    end
    return n
end

-- One line on an own project: done, in production, startable, or what is missing.
local function ownProjectLine(p, info, spaceports)
    local name = mcpLocText(info.Name)
    if projectDone(p, info) then return "[DONE] " .. name end

    local percent = projectPercent(p, info)
    for _, city in p:GetCities():Members() do
        local bq = city:GetBuildQueue()
        if bq:GetSize() > 0 and bq:GetCurrentProductionTypeHash() == info.Hash then
            return "[BUILDING] " .. name .. " in " .. mcpLocText(city:GetName()) .. ": "
                .. percent .. "%, " .. bq:GetTurnsLeft(info.Hash) .. " turns left"
        end
    end
    if percent > 0 then name = name .. " (" .. percent .. "% done)" end

    local missing = {}
    for prereq in GameInfo.ProjectPrereqs() do
        if prereq.ProjectType == info.ProjectType then
            local before = GameInfo.Projects[prereq.PrereqProjectType]
            if before and not projectDone(p, before) then
                missing[#missing + 1] = "project " .. mcpLocText(before.Name)
            end
        end
    end
    local tech = info.PrereqTech and GameInfo.Technologies[info.PrereqTech]
    if tech and not p:GetTechs():HasTech(tech.Index) then
        missing[#missing + 1] = "tech " .. mcpLocText(tech.Name)
    end
    if spaceports == 0 then missing[#missing + 1] = "a Spaceport" end
    if #missing > 0 then return "[LOCKED] " .. name .. ": needs " .. table.concat(missing, ", ") end

    -- Nothing is missing, so some city should be able to start it. The
    -- verdict and the reasons are the ones the production tables give.
    local reasons, cities = {}, {}
    for _, city in p:GetCities():Members() do
        local bq = city:GetBuildQueue()
        if bq:CanProduce(info.Hash, true) then
            local cityName = mcpLocText(city:GetName())
            local blocked, _, err = mcpProductionStartCheck(city, "PROJECT", info)
            if err then
                print("MCP_TRACE|start check of " .. info.ProjectType .. " in " .. cityName .. " failed: " .. err)
            elseif blocked then
                reasons[#reasons + 1] = cityName .. ": " .. blocked
            else
                cities[#cities + 1] = cityName .. " (cost " .. round(bq:GetProjectCost(info.Index)) .. ")"
            end
        end
    end
    if #cities > 0 then return "[READY] " .. name .. ": can start in " .. table.concat(cities, ", ") end
    if #reasons == 0 then reasons[1] = "no city can produce it now" end
    return "[BLOCKED] " .. name .. ": " .. table.concat(reasons, "; ")
end

local function science()
    if #milestones == 0 then error("no space project found in GameInfo.Projects") end
    local header = "SCIENCE (complete the " .. #milestones .. " space projects"
    if exoplanet then
        header = header .. ", then the Exoplanet Expedition must travel "
            .. num(Players[me]:GetStats():GetScienceVictoryPointsTotalNeeded()) .. " light years"
    end
    print(header .. ")")

    local order = ranked(function(m)
        return milestonesDone(m.p) * 1000 + m.p:GetStats():GetScienceVictoryPoints()
    end)
    for _, m in ipairs(order) do
        local st = m.p:GetStats()
        local fields = {milestonesDone(m.p) .. "/" .. #milestones .. " projects"}
        for _, info in ipairs(milestones) do
            if not projectDone(m.p, info) then
                local percent = projectPercent(m.p, info)
                if percent > 0 then fields[#fields + 1] = mcpLocText(info.Name) .. " " .. percent .. "%" end
            end
        end
        if exoplanet and projectDone(m.p, exoplanet) then
            fields[#fields + 1] = num(st:GetScienceVictoryPoints()) .. "/"
                .. num(st:GetScienceVictoryPointsTotalNeeded()) .. " light years (+"
                .. num(st:GetScienceVictoryPointsPerTurn()) .. "/turn)"
        end
        local spaceports = spaceportCount(m.p)
        fields[#fields + 1] = spaceports .. (spaceports == 1 and " spaceport" or " spaceports")
        if m.known then fields[#fields + 1] = st:GetNumTechsResearched() .. " techs" end
        row(m, fields)
    end

    print("  Your space projects:")
    local spaceports = spaceportCount(Players[me])
    for _, info in ipairs(milestones) do
        print("    " .. ownProjectLine(Players[me], info, spaceports))
    end
end

-- ── Culture ─────────────────────────────────────────────────────────────
local function culture()
    print("CULTURE (attract more visiting tourists than any other civ has domestic tourists)")
    local visiting, needed = {}, {}
    for _, m in ipairs(majors) do
        visiting[m.id] = m.p:GetCulture():GetTouristsTo()
        -- One more than the most domestic tourists of any civ outside the team
        needed[m.id] = 1
        for _, other in ipairs(majors) do
            if other.p:GetTeam() ~= m.p:GetTeam() then
                needed[m.id] = math.max(needed[m.id], other.p:GetCulture():GetStaycationers() + 1)
            end
        end
    end
    for _, m in ipairs(ranked(function(m) return visiting[m.id] / needed[m.id] end)) do
        local cu = m.p:GetCulture()
        local fields = {
            visiting[m.id] .. "/" .. needed[m.id] .. " visiting tourists",
            cu:GetStaycationers() .. " domestic",
        }
        if m.known then fields[#fields + 1] = num(m.p:GetStats():GetTourism()) .. " tourism/turn" end
        local turns = cu.GetTurnsUntilVictory and cu:GetTurnsUntilVictory() or -1
        if turns > 0 then fields[#fields + 1] = "culture victory in about " .. turns .. " turns" end
        if m.id ~= me then
            fields[#fields + 1] = "visiting us from there: " .. myCulture:GetTouristsFrom(m.id)
            if m.known then
                if myCulture:IsDominantOver(m.id) then
                    fields[#fields + 1] = "we are culturally dominant over them"
                elseif cu:IsDominantOver(me) then
                    fields[#fields + 1] = "they are culturally dominant over us"
                end
            end
        end
        row(m, fields)
    end
end

-- ── Domination ──────────────────────────────────────────────────────────
-- Without the treasury, as the World Rankings and the diplomacy ribbon show it
local function military(m)
    return "military " .. round(m.p:GetStats():GetMilitaryStrengthWithoutTreasury())
end

local function domination()
    print("DOMINATION (capture the original capital of every other major civ)")
    local own, captured = {}, {}
    for _, m in ipairs(majors) do
        captured[m.id] = {}
        for _, city in m.p:GetCities():Members() do
            local founder = city:GetOriginalOwner()
            if city:IsOriginalCapital() and Players[founder]:IsMajor() then
                if founder == m.id then
                    own[m.id] = true
                else
                    table.insert(captured[m.id], civName(founder))
                end
            end
        end
    end
    for _, m in ipairs(ranked(function(m) return #captured[m.id] end)) do
        local fields = {}
        if own[m.id] then
            fields[1] = "holds its original capital"
        elseif m.p:GetCities():GetCount() == 0 then
            fields[1] = "no city"
        else
            fields[1] = "does NOT hold its original capital"
        end
        if #captured[m.id] > 0 then
            fields[#fields + 1] = #captured[m.id] .. " captured: " .. table.concat(captured[m.id], ", ")
        end
        if m.known then fields[#fields + 1] = military(m) end
        row(m, fields)
    end
end

-- ── Religion ────────────────────────────────────────────────────────────
-- A pantheon is a row of GameInfo.Religions too, but not a founded religion.
local function isReligion(religion)
    local info = religion >= 0 and GameInfo.Religions[religion]
    return info and not info.Pantheon
end

local function religion()
    print("RELIGION (your religion must be followed by more than half of the cities of every major civ)")
    local founders = {}
    for _, m in ipairs(majors) do
        local created = m.p:GetReligion():GetReligionTypeCreated()
        if isReligion(created) then
            local converted = {}
            for _, other in ipairs(majors) do
                if other.p:GetReligion():GetReligionInMajorityOfCities() == created then
                    converted[#converted + 1] = other.name
                end
            end
            founders[m.id] = {religion = created, converted = converted}
        end
    end
    local nFounded = 0
    for _, m in ipairs(ranked(function(m) return founders[m.id] and #founders[m.id].converted or -1 end)) do
        local f = founders[m.id]
        if f then
            nFounded = nFounded + 1
            local summary = #f.converted .. "/" .. #majors .. " civs converted"
            if #f.converted > 0 then summary = summary .. " (" .. table.concat(f.converted, ", ") .. ")" end
            local fields = {"founded " .. mcpLocText(Game.GetReligion():GetName(f.religion)), summary}
            if m.known then
                fields[#fields + 1] = m.p:GetStats():GetNumCitiesFollowingReligion() .. " cities follow it"
            end
            row(m, fields)
        end
    end
    if nFounded == 0 then print("  No religion has been founded yet.") end
    local maxFounded = maxReligions()
    if maxFounded > 0 then
        print("  Religions founded: " .. nFounded .. "/" .. maxFounded
            .. (nFounded >= maxFounded and " (no more can be founded)" or ""))
    end
end

-- ── Diplomatic ──────────────────────────────────────────────────────────
local function diplomatic()
    local needed = GlobalParameters.DIPLOMATIC_VICTORY_POINTS_REQUIRED
    print("DIPLOMATIC (" .. needed .. " diplomatic points)")
    local function points(m) return m.p:GetStats():GetDiplomaticVictoryPoints() end
    for _, m in ipairs(ranked(points)) do
        local fields = {points(m) .. "/" .. needed .. " points"}
        -- Where the points come from, as in the tooltip of the screen
        if points(m) > 0 then
            local sources = mcpCleanText(m.p:GetStats():GetDiplomaticVictoryPointsTooltip())
            if sources ~= "" then fields[#fields + 1] = sources end
        end
        row(m, fields)
    end
end

-- ── Score ───────────────────────────────────────────────────────────────
local function score()
    local maxTurns = Game.GetMaxGameTurns()
    print("SCORE (highest score wins"
        .. (maxTurns > 0 and (" at turn " .. maxTurns) or " at the end of the game")
        .. " if nobody has won before)")
    for _, m in ipairs(ranked(function(m) return m.p:GetScore() end)) do
        row(m, {tostring(m.p:GetScore())})
    end
end

-- ── Rivals we have met ──────────────────────────────────────────────────
local function rivals()
    print("RIVALS (civs you have met)")
    local count = 0
    for _, m in ipairs(ranked(function(m) return m.p:GetScore() end)) do
        if m.known and m.id ~= me then
            count = count + 1
            local treasury = m.p:GetTreasury()
            row(m, {
                m.p:GetCities():GetCount() .. " cities",
                "science " .. round(m.p:GetTechs():GetScienceYield()) .. "/turn",
                "culture " .. round(m.p:GetCulture():GetCultureYield()) .. "/turn",
                string.format("gold %+.0f/turn", treasury:GetGoldYield() - treasury:GetTotalMaintenance()),
                military(m),
            })
        end
    end
    if count == 0 then print("  none") end
end

local disabled = {}
for _, v in ipairs({
    {"VICTORY_TECHNOLOGY", "Science", science},
    {"VICTORY_CULTURE", "Culture", culture},
    {"VICTORY_CONQUEST", "Domination", domination},
    {"VICTORY_RELIGIOUS", "Religion", religion},
    {"VICTORY_DIPLOMATIC", "Diplomatic", diplomatic},
    {"VICTORY_SCORE", "Score", score},
}) do
    if enabled(v[1]) then block(v[2], v[3]) else disabled[#disabled + 1] = v[2] end
end
if #disabled > 0 then
    print("Victory types not enabled in this game: " .. table.concat(disabled, ", "))
    print("")
end
block("Rivals", rivals)
print("__MCP_SENTINEL_TAG__")
