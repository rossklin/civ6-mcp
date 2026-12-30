-- Shared deal helpers (InGame context). Included by every script that builds,
-- checks, answers or lists deals, so deal items are described one way
-- everywhere.
--
--   mcpEnumName(enum, value)        name of an engine enum member
--   mcpItemText(giver, receiver, itemType, subType, value, amount, duration)
--                                   one readable line for a deal item, from
--                                   its fields: used for deal items and for
--                                   the entries of DealManager.GetPossibleDealItems
--   mcpDealItemValue(item)          a deal item's value, nil for an agreement
--                                   without one
--   mcpDealItemText(item, a, b)     mcpItemText for a deal item of a deal
--                                   between players a and b
--   mcpDealSignature(deal)          a deal's terms as one string, for
--                                   comparing two deals
--   mcpDealProblems(deal, a, b)     nil when the engine would accept the
--                                   deal, else a list of readable problems

-- The name of an engine enum member (DealProposalAction, DealAgreementTypes, ...).
local function mcpEnumName(enum, value)
    for k, v in pairs(enum) do
        if v == value then return k end
    end
    return tostring(value)
end

local function mcpCivName(pid)
    local cfg = PlayerConfigurations[pid]
    if cfg == nil then return "P" .. tostring(pid) end
    return Locale.Lookup(cfg:GetCivilizationShortDescription()) .. " (P" .. tostring(pid) .. ")"
end

-- City items (DiplomacyDealView.lua, OnClickAvailableCity and
-- PopulateAvailableCities): ValueType is the city's ID in its current
-- owner's city list. SubType 1 is a city the receiver holds (occupies) that
-- the giver formally cedes, so its owner is the receiver; any other subtype
-- is the giver's own city.
local function mcpCityText(giver, receiver, subType, cityId)
    local owner = (subType == 1) and receiver or giver
    local city = Players[owner] and Players[owner]:GetCities():FindID(cityId)
    local name = city and Locale.Lookup(city:GetName()) or "unknown city"
    local text = "city " .. name .. " [owner P" .. owner .. ", id " .. tostring(cityId) .. "]"
    if subType == 1 then
        text = text .. ", formally ceded (occupied by P" .. receiver .. ")"
    elseif city and city:GetOriginalOwner() == receiver then
        text = text .. ", returned to its original owner"
    end
    return text
end

local function mcpItemText(giver, receiver, itemType, subType, value, amount, duration)
    local from = " from P" .. tostring(giver)
    amount = amount or 0
    duration = duration or 0
    if itemType == DealItemTypes.GOLD then
        if duration > 0 then return amount .. " gold/turn (" .. duration .. " turns)" .. from end
        return amount .. " gold" .. from
    elseif itemType == DealItemTypes.RESOURCES then
        local res = GameInfo.Resources[value or -1]
        local name = res and res.ResourceType or ("resource " .. tostring(value))
        if duration > 0 then return name .. " (" .. duration .. " turns)" .. from end
        return amount .. " " .. name .. from
    elseif itemType == DealItemTypes.FAVOR then
        return amount .. " diplomatic favor" .. from
    elseif itemType == DealItemTypes.AGREEMENTS then
        local text = mcpEnumName(DealAgreementTypes, subType)
        if value ~= nil then
            if subType == DealAgreementTypes.ALLIANCE then
                local row = GameInfo.Alliances[value]
                text = text .. " " .. (row and row.AllianceType or tostring(value))
            elseif subType == DealAgreementTypes.JOINT_WAR
                    or subType == DealAgreementTypes.THIRD_PARTY_WAR then
                text = text .. " against " .. mcpCivName(value)
            elseif subType == DealAgreementTypes.RESEARCH_AGREEMENT then
                local row = GameInfo.Technologies[value]
                text = text .. " " .. (row and row.TechnologyType or tostring(value))
            end
        end
        if duration > 0 then text = text .. " (" .. duration .. " turns)" end
        return text .. from
    elseif itemType == DealItemTypes.CITIES then
        return mcpCityText(giver, receiver, subType, value) .. from
    elseif itemType == DealItemTypes.GREATWORK then
        local row = GameInfo.GreatWorks[subType]
        local name = row and Locale.Lookup(row.Name) or "great work"
        return "great work " .. name .. " [index " .. tostring(value) .. "]" .. from
    elseif itemType == DealItemTypes.CAPTIVE then
        return "captured spy [id " .. tostring(value) .. "]" .. from
    end
    return "item of type " .. mcpEnumName(DealItemTypes, itemType) .. from
end

-- The item's value, or nil for an agreement that has none. The number does not
-- tell (alliance types are signed hashes), so test the value's name, as the
-- native trade screen does (DiplomacyDealView.lua, SetValueText).
local function mcpDealItemValue(item)
    if item:GetType() == DealItemTypes.AGREEMENTS and item:GetValueTypeNameID() == nil then
        return nil
    end
    return item:GetValueType()
end

local function mcpDealItemText(item, a, b)
    local giver = item:GetFromPlayerID()
    local receiver = (giver == a) and b or a
    return mcpItemText(giver, receiver, item:GetType(), item:GetSubType(),
        mcpDealItemValue(item), item:GetAmount(), item:GetDuration())
end

-- The terms of a deal as one string, the same for the same items in any
-- order: each item's giver, type, subtype, value type, amount and duration.
-- Used to tell whether the AI's adjusted deal is the deal we proposed.
local function mcpDealSignature(deal)
    local keys = {}
    if deal then
        for item in deal:Items() do
            table.insert(keys, table.concat({
                tostring(item:GetFromPlayerID()), tostring(item:GetType()),
                tostring(item:GetSubType()), tostring(item:GetValueType()),
                tostring(item:GetAmount()), tostring(item:GetDuration()),
            }, ","))
        end
    end
    table.sort(keys)
    return table.concat(keys, ";")
end

-- Whether a working deal would go through, checked the way the native trade
-- screen checks it (DiplomacyDealView.lua, UpdateDealStatus): the Accept
-- button is only shown when deal:Validate() returns DealValidationResult.VALID.
-- Our forced Accept/execute paths skip that screen, so they call this first.
-- Returns nil when the deal is valid, otherwise a list of readable problems:
-- each item that fails item:IsValid() (e.g. a resource the giver no longer
-- has), or the validation result when no single item is to blame.
-- An empty deal counts as a problem: the engine drops an item it does not
-- allow without a word, then calls the empty deal VALID, and an AI "accepts"
-- it (live T89, a joint war that was not on offer).
local function mcpDealProblems(deal, a, b)
    local ok, result = pcall(function() return deal:Validate() end)
    if not ok then
        return { "the game could not validate the deal: " .. tostring(result) }
    end
    if deal:GetItemCount() == 0 then
        return { "the deal is empty: no items were given, or the game dropped them as not possible now" }
    end
    if result == DealValidationResult.VALID then return nil end
    local problems = {}
    for item in deal:Items() do
        if not item:IsValid() then
            table.insert(problems, mcpDealItemText(item, a, b) .. " is not valid now")
        end
    end
    if #problems == 0 then
        table.insert(problems, "the game rejects the deal (validation result "
            .. tostring(result) .. ")")
    end
    return problems
end
