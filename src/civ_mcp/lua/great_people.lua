-- Great People timeline, emitted as natural text (the Great People section of
-- get_full_game_state).
--
-- This file is a TEMPLATE loaded by build_great_people_query() in great_people.py.
--   __MCP_SENTINEL_TAG__  the response sentinel (see _helpers.SENTINEL).
--
-- The ability texts are the ones the game's Great People screen shows
-- (GreatPeoplePopup.lua): each timeline entry carries ActionNameText,
-- ActionUsageText (where the ability can be used, e.g. "Must be on a
-- completed Holy Site"), ActionEffectText, PassiveNameText and
-- PassiveEffectText. Charges come from GameInfo.GreatPersonIndividuals and the
-- earn conditions from GetEarnConditionsText, as in the same screen.
-- A person with neither action nor passive text gets an MCP_TRACE line, which
-- the Python side logs as a warning.
local me = Game.GetLocalPlayer()
local gp = Game.GetGreatPeople()
local out = {}
local function emit(s) table.insert(out, s) end

-- Game text carries [ICON_x], [NEWLINE] and [COLOR...] markup. Icon tags only
-- duplicate the word that follows them, so drop them with their trailing space.
local function clean(s)
    if s == nil then return "" end
    s = tostring(s)
    if string.sub(s, 1, 4) == "LOC_" then s = tostring(Locale.Lookup(s)) end
    s = s:gsub("%[NEWLINE%]", " "):gsub("[\r\n]", " ")
    s = s:gsub("%[[Ii][Cc][Oo][Nn]_[^%]]*%]%s*", "")
    s = s:gsub("%[COLOR[^%]]*%]", ""):gsub("%[ENDCOLOR%]", "")
    s = s:gsub("%s+", " "):gsub("^%s+", ""):gsub("%s+$", "")
    return s
end

local function validCost(c)
    return c ~= nil and c > 0 and c < 2000000000
end

local timeline = gp and gp:GetTimeline() or nil
if gp == nil or timeline == nil then
    print("MCP_TRACE|great_people: Great People timeline not available")
    print("Great People timeline not available.")
    print("__MCP_SENTINEL_TAG__")
    return
end

-- The default action and passive names ("Activated Effect", "Passive Effect")
-- say nothing, so they are left out. Specific names such as "Retire" stay.
local genericNames = {
    [clean("LOC_GREATPERSON_ACTION_NAME_DEFAULT")] = true,
    [clean("LOC_GREATPERSON_PASSIVE_NAME_DEFAULT")] = true,
}
local function specificName(s)
    s = clean(s)
    if genericNames[s] then return "" end
    return s
end

local pGP = Players[me]:GetGreatPeoplePoints()
local count = 0
for _, entry in ipairs(timeline) do
    local classInfo = entry.Class ~= nil and GameInfo.GreatPersonClasses[entry.Class] or nil
    local indivInfo = entry.Individual ~= nil and GameInfo.GreatPersonIndividuals[entry.Individual] or nil
    if classInfo and indivInfo then
        count = count + 1
        local eraInfo = entry.Era ~= nil and GameInfo.Eras[entry.Era] or nil
        local eraName = eraInfo and clean(eraInfo.Name) or "Unknown era"
        local claimant = "Unclaimed"
        if entry.Claimant ~= nil and entry.Claimant >= 0 then
            local cfg = PlayerConfigurations[entry.Claimant]
            if cfg then claimant = clean(cfg:GetCivilizationShortDescription()) end
        end
        local myPoints = pGP and pGP:GetPointsTotal(entry.Class) or 0
        local threshold = entry.Cost or 0
        local canRecruit, goldCost, faithCost, earn = false, nil, nil, ""
        local okCosts, errCosts = pcall(function()
            canRecruit = gp:CanRecruitPerson(me, entry.Individual)
            goldCost = gp:GetPatronizeCost(me, entry.Individual, YieldTypes.GOLD)
            faithCost = gp:GetPatronizeCost(me, entry.Individual, YieldTypes.FAITH)
            earn = clean(gp:GetEarnConditionsText(me, entry.Individual))
        end)
        if not okCosts then
            print("MCP_TRACE|great_people: cost read failed for " .. indivInfo.GreatPersonIndividualType .. ": " .. tostring(errCosts))
        end

        emit(clean(classInfo.Name) .. ": " .. clean(indivInfo.Name) .. " (" .. eraName .. ") - "
            .. claimant .. " - your points: " .. math.floor(myPoints) .. "/" .. math.floor(threshold)
            .. (canRecruit and " [CAN RECRUIT]" or ""))

        local actionName = specificName(entry.ActionNameText)
        local actionEffect = clean(entry.ActionEffectText)
        local actionUsage = clean(entry.ActionUsageText)
        local passiveName = specificName(entry.PassiveNameText)
        local passiveEffect = clean(entry.PassiveEffectText)
        local charges = indivInfo.ActionCharges or 0

        if actionName ~= "" or actionEffect ~= "" then
            local head = "Active"
            if actionName ~= "" then head = head .. " (" .. actionName .. ")" end
            if charges > 0 then
                head = head .. ", " .. charges .. (charges == 1 and " charge" or " charges")
            end
            emit("    " .. head .. ": " .. actionEffect)
            if actionUsage ~= "" then emit("    Requires: " .. actionUsage) end
        end
        if passiveName ~= "" or passiveEffect ~= "" then
            local head = "Passive"
            if passiveName ~= "" then head = head .. " (" .. passiveName .. ")" end
            emit("    " .. head .. ": " .. passiveEffect)
        end
        if actionName == "" and actionEffect == "" and passiveName == "" and passiveEffect == "" then
            print("MCP_TRACE|great_people: no ability text for " .. indivInfo.GreatPersonIndividualType)
            emit("    Ability: (the game gives no text for it)")
        end
        if earn ~= "" then emit("    Earn condition: " .. earn) end

        local costs = {}
        if validCost(goldCost) then table.insert(costs, math.floor(goldCost) .. "g") end
        if validCost(faithCost) then table.insert(costs, math.floor(faithCost) .. "f") end
        if #costs > 0 then emit("    Patronize: " .. table.concat(costs, " / ")) end
        emit("    (individual_id: " .. entry.Individual .. ")")
    end
end

if count == 0 then
    print("No Great People in timeline.")
else
    print(count .. " Great People:")
    print(table.concat(out, "\n"))
end
print("__MCP_SENTINEL_TAG__")
