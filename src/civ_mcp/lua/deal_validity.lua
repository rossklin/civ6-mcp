-- Whether a working deal would go through, checked the way the native trade
-- screen checks it (DiplomacyDealView.lua, UpdateDealStatus): the Accept
-- button is only shown when deal:Validate() returns DealValidationResult.VALID.
-- Our forced Accept/execute paths skip that screen, so they call this first.
--
-- mcpDealProblems(deal) returns nil when the deal is valid, otherwise a list
-- of readable problems: each item that fails item:IsValid() (e.g. a resource
-- the giver no longer has), or the validation result when no single item is
-- to blame.
--
-- Also defines mcpEnumName and mcpDealItemText, used to describe deal items,
-- and mcpDealSignature, used to compare two deals' terms.

-- The name of an engine enum member (DealProposalAction, DealAgreementTypes, ...).
local function mcpEnumName(enum, value)
    for k, v in pairs(enum) do
        if v == value then return k end
    end
    return tostring(value)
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

local function mcpDealItemText(item)
    local from = "P" .. tostring(item:GetFromPlayerID())
    local iType = item:GetType()
    local amount = item:GetAmount() or 0
    local duration = item:GetDuration() or 0
    if iType == DealItemTypes.GOLD then
        if duration > 0 then
            return amount .. " gold/turn from " .. from
        end
        return amount .. " gold from " .. from
    elseif iType == DealItemTypes.RESOURCES then
        local res = GameInfo.Resources[item:GetValueType() or -1]
        local name = res and res.ResourceType or ("resource " .. tostring(item:GetValueType()))
        if duration > 0 then
            return name .. " (" .. duration .. " turns) from " .. from
        end
        return amount .. " " .. name .. " from " .. from
    elseif iType == DealItemTypes.FAVOR then
        return amount .. " diplomatic favor from " .. from
    elseif iType == DealItemTypes.AGREEMENTS then
        local text = mcpEnumName(DealAgreementTypes, item:GetSubType())
        if duration > 0 then text = text .. " (" .. duration .. " turns)" end
        return text .. " from " .. from
    elseif iType == DealItemTypes.CITIES then
        return "city from " .. from
    elseif iType == DealItemTypes.GREATWORK then
        return "great work from " .. from
    end
    return "item of type " .. tostring(iType) .. " from " .. from
end

local function mcpDealProblems(deal)
    local ok, result = pcall(function() return deal:Validate() end)
    if not ok then
        return { "the game could not validate the deal: " .. tostring(result) }
    end
    if result == DealValidationResult.VALID then return nil end
    local problems = {}
    for item in deal:Items() do
        if not item:IsValid() then
            table.insert(problems, mcpDealItemText(item) .. " is not valid now")
        end
    end
    if #problems == 0 then
        table.insert(problems, "the game rejects the deal (validation result "
            .. tostring(result) .. ")")
    end
    return problems
end
