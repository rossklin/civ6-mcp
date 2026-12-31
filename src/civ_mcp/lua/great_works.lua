-- The Great Works section of get_full_game_state, as finished text (InGame
-- context).
--
-- This file is a TEMPLATE loaded by build_great_works_query() in great_works.py.
--   __MCP_SENTINEL_TAG__  the response sentinel (see _helpers.SENTINEL)
--   LUA_GAME_TEXT         mcpCleanText / mcpLocText (see _helpers.lua_game_text)
--   LUA_GREAT_WORKS       the shared great work rules (great_works_common.lua)
--
-- Lists each building with great work slots, what is in them, whether each
-- work can be moved and what a theme still needs; then the units that can
-- create works and the free slots for them. A read that fails prints an
-- MCP_TRACE line, which the Python side logs as a warning.
__LUA_GAME_TEXT__
__LUA_GREAT_WORKS__
local out = {}
local function emit(s) table.insert(out, s) end

local function yieldText(b)
    local parts = {}
    for row in GameInfo.Yields() do
        local v = b.blds:GetBuildingYieldFromGreatWorks(row.Index, b.row.Index)
        if v ~= nil and v > 0 then table.insert(parts, "+" .. v .. " " .. mcpLocText(row.Name)) end
    end
    local tourism = (b.blds:GetBuildingTourismFromGreatWorks(false, b.row.Index) or 0)
        + (b.blds:GetBuildingTourismFromGreatWorks(true, b.row.Index) or 0)
    if tourism > 0 then table.insert(parts, "+" .. tourism .. " Tourism") end
    return table.concat(parts, ", ")
end

local function listBuildings(buildings)
    local slots, works, seenTypes = 0, 0, {}
    for _, b in ipairs(buildings) do
        slots = slots + b.numSlots
        works = works + b.filled
        for _, s in ipairs(b.slots) do
            if gwAcceptList[s.type] ~= nil then seenTypes[s.type] = true end
        end
    end
    emit(works .. " great works in " .. slots .. " slots.")
    if slots == 0 then return end

    local legend = {}
    for slotType in pairs(seenTypes) do
        local names = {}
        for _, objectType in ipairs(gwAcceptList[slotType]) do
            table.insert(names, gwObjectName(objectType))
        end
        table.insert(legend, gwSlotLabel(slotType) .. " takes " .. table.concat(names, ", "))
    end
    table.sort(legend)
    emit("Slot types: " .. table.concat(legend, "; ") .. ".")

    for _, b in ipairs(buildings) do
        local theme = gwTheme(b)
        if theme ~= nil and not theme.themed and theme.fits == b.numSlots then
            print("MCP_TRACE|great_works: " .. b.label .. " meets our reading of its theme, but the engine says it is not themed")
        end
        local yields = yieldText(b)
        emit(b.cityName .. " (city_id " .. b.cityId .. ") " .. b.row.BuildingType .. ": "
            .. gwThemeText(b, theme) .. (yields ~= "" and (" [works give in total " .. yields .. "]") or ""))
        for _, s in ipairs(b.slots) do
            local line = "    slot " .. s.slot .. " [" .. gwSlotLabel(s.type) .. "]: "
            if s.work == nil then
                line = line .. "empty"
            else
                local movable = s.work.object == GW_ARTIFACT
                    and "can be swapped with an artifact in a full museum" or "free to move"
                line = line .. gwDescribe(s.work) .. " - " .. (gwLockReason(b, s.work) or movable)
                local misfit = theme ~= nil and theme.misfits[s.slot] or nil
                if misfit ~= nil then line = line .. " - does not fit the theme: " .. misfit end
            end
            emit(line)
        end
    end
end

-- The empty slots that take one of the object types, in one city or in all.
local function freeSlots(buildings, objectTypes, cityId)
    local found = {}
    for _, b in ipairs(buildings) do
        if cityId == nil or b.cityId == cityId then
            for _, s in ipairs(b.slots) do
                local fits = false
                for objectType in pairs(objectTypes) do
                    if gwAccepts[s.type] ~= nil and gwAccepts[s.type][objectType] then fits = true end
                end
                if s.work == nil and fits then table.insert(found, b.label .. " slot " .. s.slot) end
            end
        end
    end
    return #found > 0 and table.concat(found, ", ") or "none"
end

local function listCreators(buildings)
    local slotted = {}
    for _, b in ipairs(buildings) do
        for _, s in ipairs(b.slots) do
            if s.work ~= nil then slotted[s.work.type] = true end
        end
    end
    local lines = {}
    local me = Game.GetLocalPlayer()
    for _, u in Players[me]:GetUnits():Members() do
        local entry = GameInfo.Units[u:GetType()]
        if u:GetX() ~= -9999 and entry ~= nil then
            local head = "    " .. mcpLocText(u:GetName()) .. " (" .. entry.UnitType .. ") at ("
                .. u:GetX() .. "," .. u:GetY() .. ") [id:" .. u:GetID() .. "]: "
            local gp = u:GetGreatPerson()
            local person = gp ~= nil and gp:IsGreatPerson()
                and GameInfo.GreatPersonIndividuals[gp:GetIndividual()] or nil
            if person ~= nil then
                local objectTypes, names = {}, {}
                for row in GameInfo.GreatWorks() do
                    if row.GreatPersonIndividualType == person.GreatPersonIndividualType then
                        objectTypes[row.GreatWorkObjectType] = true
                        table.insert(names, mcpLocText(row.Name) .. " (" .. gwObjectName(row.GreatWorkObjectType)
                            .. (slotted[row.GreatWorkType] and ", already in one of your slots" or "") .. ")")
                    end
                end
                if gwFlag(person.ActionRequiresPlayerRelicSlot) then
                    objectTypes[GW_RELIC] = true
                    table.insert(names, "a " .. gwObjectName(GW_RELIC))
                end
                if #names > 0 then
                    table.insert(lines, head .. table.concat(names, ", ") .. ". Free slots: "
                        .. freeSlots(buildings, objectTypes, nil))
                end
            elseif gwFlag(entry.ExtractsArtifacts) then
                local homeId = u:GetArchaeologyHomeCity()
                local home = homeId ~= nil and homeId ~= 0 and Players[me]:GetCities():FindID(homeId) or nil
                local text = "digs up Artifacts for its home city"
                if home ~= nil then
                    text = text .. ", " .. mcpLocText(home:GetName()) .. ". Free slots there: "
                        .. freeSlots(buildings, {[GW_ARTIFACT] = true}, home:GetID())
                end
                table.insert(lines, head .. text)
            end
        end
    end
    if #lines == 0 then return end
    emit("Units that can create works:")
    for _, line in ipairs(lines) do emit(line) end
end

local function guarded(what, f, ...)
    local ok, res = pcall(f, ...)
    if ok then return res end
    print("MCP_TRACE|great_works: " .. what .. " failed: " .. mcpCleanText(res))
    emit("(" .. what .. " could not be read)")
    return nil
end

local dig = guarded("the pending artifact choice", gwPendingDig)
if dig ~= nil then
    emit("ARTIFACT CHOICE NEEDED for Archaeologist [id:" .. dig.unitId .. "]: " .. dig.text .. " Era: " .. dig.era
        .. ". Use choose_artifact with civ_player_id one of: " .. gwDigOptions(dig))
end
local buildings = guarded("the great work slots", gwAllBuildings)
if buildings ~= nil then
    guarded("the list of great works", listBuildings, buildings)
    guarded("the units that can create works", listCreators, buildings)
end
print(table.concat(out, "\n"))
print("__MCP_SENTINEL_TAG__")
