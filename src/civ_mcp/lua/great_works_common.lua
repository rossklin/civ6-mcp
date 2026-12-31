-- Shared great work rules, substituted for a template's LUA_GREAT_WORKS
-- placeholder line (see great_works._template). InGame context. Needs
-- mcpCleanText / mcpLocText (game_text.lua) in front of it.
--
-- The Great Works section (great_works.lua) and the move command
-- (move_great_work.lua) both use these, so what is listed as movable is what
-- can be moved.
--
-- The rules mirror the game's own screen, GreatWorksOverview.lua and
-- GreatWorksOverview_Expansion2.lua. The engine has no check for a move: the
-- rules for it exist only in that screen (CanMoveWorkAtAll, CanMoveGreatWork).
-- Whether a building is themed is the engine's verdict
-- (IsBuildingThemedCorrectly); what is missing for a theme is read from the
-- Theming* columns of Building_GreatWorks.
--
-- Slot numbers start at 0, as in the engine.

local GW_ARTIFACT = "GREATWORKOBJECT_ARTIFACT"
local GW_RELIC = "GREATWORKOBJECT_RELIC"
-- Works that cannot be moved for some turns (CanMoveWorkAtAll).
local GW_LOCKED_ART = {
    GREATWORKOBJECT_SCULPTURE = true,
    GREATWORKOBJECT_LANDSCAPE = true,
    GREATWORKOBJECT_PORTRAIT = true,
    GREATWORKOBJECT_RELIGIOUS = true,
}

local gwObjectNames = {}
for row in GameInfo.GreatWorkObjectTypes() do
    gwObjectNames[row.GreatWorkObjectType] = mcpLocText(row.Name)
end
local function gwObjectName(objectType)
    return gwObjectNames[objectType] or objectType
end

-- Slot type -> the object types it takes, as a set and as a list.
local gwAccepts, gwAcceptList = {}, {}
for row in GameInfo.GreatWork_ValidSubTypes() do
    local slotType = row.GreatWorkSlotType
    if gwAccepts[slotType] == nil then
        gwAccepts[slotType], gwAcceptList[slotType] = {}, {}
    end
    gwAccepts[slotType][row.GreatWorkObjectType] = true
    table.insert(gwAcceptList[slotType], row.GreatWorkObjectType)
end

local function gwSlotLabel(slotType)
    return (tostring(slotType):gsub("GREATWORKSLOT_", ""))
end

local function gwCivName(playerId)
    local cfg = playerId ~= nil and PlayerConfigurations[playerId] or nil
    if cfg == nil then return "player " .. tostring(playerId) end
    return mcpLocText(cfg:GetCivilizationShortDescription())
end

local function gwReadWork(blds, index)
    local info = GameInfo.GreatWorks[blds:GetGreatWorkTypeFromIndex(index)]
    local w = {
        index = index,
        type = info.GreatWorkType,
        object = info.GreatWorkObjectType,
        era = info.EraType,
        name = mcpLocText(info.Name),
        turn = blds:GetTurnFromIndex(index),
        creatorKey = blds:GetCreatorNameFromIndex(index),
    }
    -- An artifact is named by its era ("Ancient Artifact"), as in the screen.
    if w.era ~= nil then
        w.kind = mcpLocText("LOC_" .. w.object .. "_" .. w.era)
    else
        w.kind = gwObjectName(w.object)
    end
    if w.object == GW_ARTIFACT then
        w.civ = Game.GetGreatWorkPlayer(index)
        w.origin = "from " .. gwCivName(w.civ)
    else
        local creator = mcpLocText(w.creatorKey)
        w.origin = creator ~= "" and ("by " .. creator) or ""
    end
    return w
end

local function gwDescribe(w)
    return w.name .. " (" .. w.kind .. (w.origin ~= "" and (" " .. w.origin) or "") .. ") [id:" .. w.index .. "]"
end

-- One building of a city with its slots, or nil when it has none.
-- slots[i] = {slot = i - 1, type = slot type, work = work or nil}
local function gwReadBuilding(city, row)
    local blds = city:GetBuildings()
    if not blds:HasBuilding(row.Index) then return nil end
    local numSlots = blds:GetNumGreatWorkSlots(row.Index)
    if numSlots == nil or numSlots <= 0 then return nil end
    local b = {
        cityId = city:GetID(),
        cityName = mcpLocText(city:GetName()),
        blds = blds,
        row = row,
        numSlots = numSlots,
        filled = 0,
        slots = {},
    }
    b.label = b.cityName .. " " .. row.BuildingType
    for slot = 0, numSlots - 1 do
        local s = {slot = slot}
        local slotTypeIndex = blds:GetGreatWorkSlotType(row.Index, slot)
        local slotRow = slotTypeIndex ~= nil and slotTypeIndex >= 0
            and GameInfo.GreatWorkSlotTypes[slotTypeIndex] or nil
        s.type = slotRow and slotRow.GreatWorkSlotType or "UNKNOWN"
        local index = blds:GetGreatWorkInSlot(row.Index, slot)
        if index ~= nil and index ~= -1 then
            s.work = gwReadWork(blds, index)
            b.filled = b.filled + 1
        end
        table.insert(b.slots, s)
    end
    return b
end

-- Every building of ours with great work slots.
local function gwAllBuildings()
    local out = {}
    local me = Game.GetLocalPlayer()
    for _, city in Players[me]:GetCities():Members() do
        if city ~= nil and city:GetOwner() == me then
            for row in GameInfo.Buildings() do
                local b = gwReadBuilding(city, row)
                if b ~= nil then table.insert(out, b) end
            end
        end
    end
    return out
end

-- Why the work cannot leave its slot, or nil when it can.
local function gwLockReason(b, work)
    if work.object == GW_ARTIFACT and b.filled < b.numSlots then
        return "locked: artifacts can only be swapped between full museums, and this one has an empty slot"
    end
    if GW_LOCKED_ART[work.object] then
        local lockTurns = tonumber(GlobalParameters.GREATWORK_ART_LOCK_TIME) or 10
        local left = work.turn + lockTurns - Game.GetCurrentGameTurn()
        if left > 0 then return "locked for " .. left .. " more turn(s)" end
    end
    return nil
end

-- Why the work in slot s of building b cannot go to slot t of building d, as
-- an error code and a text; nil when it can. A work already in slot t is
-- swapped into slot s, so it must fit there and be movable too.
local function gwMoveError(b, s, d, t)
    local work, other = s.work, t.work
    local locked = gwLockReason(b, work)
    if locked ~= nil then
        return "LOCKED", work.name .. " cannot be moved, " .. locked .. "."
    end
    if gwAccepts[t.type] == nil or not gwAccepts[t.type][work.object] then
        return "WRONG_SLOT_TYPE", d.label .. " slot " .. t.slot .. " has the slot type " .. gwSlotLabel(t.type)
            .. ", which does not take a work of type " .. gwObjectName(work.object) .. "."
    end
    if other == nil then
        if work.object == GW_ARTIFACT then
            return "ARTIFACT_NEEDS_SWAP", "Artifacts cannot be moved to an empty slot, only swapped with an artifact in a full museum."
        end
        return nil
    end
    if gwAccepts[s.type] == nil or not gwAccepts[s.type][other.object] then
        return "CANNOT_SWAP", "The slot holds " .. other.name .. ", which does not fit in the "
            .. gwSlotLabel(s.type) .. " slot it would be swapped into."
    end
    locked = gwLockReason(d, other)
    if locked ~= nil then
        return "CANNOT_SWAP", "The slot holds " .. other.name .. ", which cannot be moved, " .. locked .. "."
    end
    return nil
end

local function gwFlag(v)
    return v == true or v == 1
end

-- The theme of a building: nil when it cannot have one, else
--   themed   the engine's verdict
--   auto     themed by being full (Kristina's ability, the British Museum)
--   fits     number of slots that fit the theme
--   rule     the game's text for what is needed
--   misfits  slot -> why the work in it does not fit
local function gwTheme(b)
    local themed = b.blds:IsBuildingThemedCorrectly(b.row.Index)
    local culture = Players[Game.GetLocalPlayer()]:GetCulture()
    local auto = culture:GetAutoThemedBuilding() == b.row.Index
    -- Only there with Gathering Storm.
    if not auto and culture.IsAutoThemedEligible ~= nil then
        auto = culture:IsAutoThemedEligible(b.row.Hash) == true
    end

    local rule = nil
    for row in GameInfo.Building_GreatWorks() do
        if row.BuildingType == b.row.BuildingType and row.ThemingBonusDescription ~= nil then
            rule = row
            break
        end
    end
    -- The screen shows no theming progress for a single slot.
    if not themed and (b.numSlots < 2 or (rule == nil and not auto)) then return nil end

    local t = {themed = themed, auto = auto, fits = b.filled, misfits = {}}
    if auto then
        t.rule = mcpLocText("LOC_BUILDING_THEMINGBONUS_FULL_MUSEUM")
        return t
    end
    t.rule = rule and mcpLocText(rule.ThemingBonusDescription) or ""
    if themed or rule == nil then return t end

    -- The first work sets the theme, as in the screen (GreatWorkFitsTheme).
    local first, creators, civs = nil, {}, {}
    for _, s in ipairs(b.slots) do
        local w = s.work
        if w ~= nil then
            if first == nil then first = w end
            local why = nil
            if gwFlag(rule.ThemingSameObjectType) and w.object ~= first.object then
                why = "not a " .. first.kind
            elseif gwFlag(rule.ThemingSameEras) and w.era ~= first.era then
                why = "not a " .. first.kind
            elseif gwFlag(rule.ThemingUniquePerson) and creators[w.creatorKey] then
                why = "second work by the same artist"
            elseif gwFlag(rule.ThemingUniqueCivs) and w.civ ~= nil and civs[w.civ] then
                why = "second artifact from the same civilization"
            end
            if w.creatorKey ~= nil then creators[w.creatorKey] = true end
            if w.civ ~= nil then civs[w.civ] = true end
            if why ~= nil then
                t.misfits[s.slot] = why
                t.fits = t.fits - 1
            end
        end
    end
    return t
end

-- The theme as one line of text.
local function gwThemeText(b, t)
    if t == nil then return "cannot be themed" end
    if t.themed then return "THEMED" end
    return "not themed, " .. t.fits .. "/" .. b.numSlots .. " slots "
        .. (t.auto and "filled" or "fit the theme") .. ". " .. t.rule
end

-- The dig that waits for its choice of civilization, or nil. As in
-- ChooseArtifact.lua: a tribal village, a barbarian camp and a heroic relic
-- (types 1, 2 and 5) offer only the acting player.
local GW_DIG_TEXTS = {
    [0] = "LOC_CHOOSE_ARTIFACT_EXPLANATION_NO_TYPE",
    [1] = "LOC_CHOOSE_ARTIFACT_EXPLANATION_GOODY_HUT",
    [2] = "LOC_CHOOSE_ARTIFACT_EXPLANATION_BARBARIAN_CAMP",
    [3] = "LOC_CHOOSE_ARTIFACT_EXPLANATION_BATTLE_FOUGHT",
    [4] = "LOC_CHOOSE_ARTIFACT_EXPLANATION_SHIP_SUNK",
    [5] = "LOC_CHOOSE_ARTIFACT_EXPLANATION_HEROIC_RELIC",
}
local GW_SINGLE_CHOICE = {[1] = true, [2] = true, [5] = true}
local function gwPendingDig()
    local unit = Players[Game.GetLocalPlayer()]:GetUnits():GetNextExtractingArchaeologist()
    if unit == nil then return nil end
    local artifactIndex = unit:GetArchaeology():GetArtifactIndex()
    local a = Game.GetArtifactByIndex(artifactIndex)
    if a == nil then return nil end
    local dig = {unitId = unit:GetID(), artifactIndex = artifactIndex, options = {a.ActingPlayerID}}
    if not GW_SINGLE_CHOICE[a.Type] and a.TargetPlayerID ~= a.ActingPlayerID
        and PlayerConfigurations[a.TargetPlayerID] ~= nil then
        table.insert(dig.options, a.TargetPlayerID)
    end
    local era = GameInfo.Eras[a.ActingPlayerEra]
    dig.era = era and mcpLocText(era.Name) or "unknown era"
    dig.text = ""
    if GW_DIG_TEXTS[a.Type] ~= nil then
        local acting = PlayerConfigurations[a.ActingPlayerID]
        local target = PlayerConfigurations[a.TargetPlayerID]
        dig.text = mcpCleanText(Locale.Lookup(GW_DIG_TEXTS[a.Type], unit:GetName(),
            acting and acting:GetPlayerName() or "", target and target:GetPlayerName() or ""))
    end
    return dig
end

-- The choices of a dig: "0 (Rome), 3 (Brazil)".
local function gwDigOptions(dig)
    local out = {}
    for _, playerId in ipairs(dig.options) do
        table.insert(out, playerId .. " (" .. gwCivName(playerId) .. ")")
    end
    return table.concat(out, ", ")
end
