-- What each side can put into a deal with another player (InGame context):
-- the engine's possible deal items, the lists the native trade screen offers
-- (DiplomacyDealView.lua, PopulateAvailable*):
-- DealManager.GetPossibleDealItems(giver, receiver, itemType, deal).
--
-- Output (side is "offer" for what we can give, "request" for what they can):
--   CIV|<name>|<at war 1/0>
--   OPT|<side>|GOLD|<max>|<duration>
--   OPT|<side>|FAVOR|<max>
--   OPT|<side>|RESOURCE|<ResourceType>|<lump 1/0>|<max>|<valid 1/0>
--   OPT|<side>|AGREEMENT|<DealAgreementTypes name>|<duration>|<usable 1/0>
--   OPT|<side>|AGREEMENT_OPTION|<DealAgreementTypes name>|<value>|<name>
--   OPT|<side>|CITY|<owner>|<id>|<usable 1/0>|<text>
--   OPT|<side>|GREATWORK|<index>|<usable 1/0>|<text>
--   OPT|<side>|CAPTIVE|<id>|<usable 1/0>|<text>
--   ERR:<code>|<text>
-- then the sentinel. Every text is mcpItemText (deal_helpers.lua).

__MCP_DEAL_HELPERS__

local me = Game.GetLocalPlayer()
local target = __MCP_TARGET__
if Players[target] == nil or not Players[target]:IsAlive() then
    print("ERR:INVALID_PLAYER|Player " .. target .. " not found")
    print("__MCP_SENTINEL_TAG__")
    return
end
local pDiplo = Players[me]:GetDiplomacy()
if not pDiplo:HasMet(target) then
    print("ERR:NOT_MET|Have not met player " .. target)
    print("__MCP_SENTINEL_TAG__")
    return
end
local name = Locale.Lookup(PlayerConfigurations[target]:GetCivilizationShortDescription())
-- The engine lists deal items for a city-state too, but it cannot trade.
if not Players[target]:IsMajor() then
    print("ERR:NOT_MAJOR|" .. name .. " (P" .. target .. ") is not a major civilization: only major civilizations trade")
    print("__MCP_SENTINEL_TAG__")
    return
end
print("CIV|" .. name:gsub("|", "/") .. "|" .. (pDiplo:IsAtWarWith(target) and "1" or "0"))

local function usable(e)
    return (e.IsValid or e.ValidationResult == DealValidationResult.MISSING_DEPENDENCY) and "1" or "0"
end

-- Agreements whose item needs an option (DiplomacyDealView.lua,
-- ShowAgreementOptionPopup: war target, research tech, alliance type).
local withOptions = {
    [DealAgreementTypes.JOINT_WAR] = true,
    [DealAgreementTypes.THIRD_PARTY_WAR] = true,
    [DealAgreementTypes.RESEARCH_AGREEMENT] = true,
    [DealAgreementTypes.ALLIANCE] = true,
}

for _, dir in ipairs({{"offer", me, target}, {"request", target, me}}) do
    local side, giver, receiver = dir[1], dir[2], dir[3]
    local function each(itemType, fn)
        local ok, entries = pcall(function()
            return DealManager.GetPossibleDealItems(giver, receiver, itemType, nil)
        end)
        if not ok then
            print("ERR:OPTIONS|GetPossibleDealItems(" .. mcpEnumName(DealItemTypes, itemType)
                .. ") failed: " .. tostring(entries))
            return
        end
        for _, e in ipairs(entries or {}) do fn(e) end
    end
    local prefix = "OPT|" .. side .. "|"
    each(DealItemTypes.GOLD, function(e)
        print(prefix .. "GOLD|" .. tostring(e.MaxAmount) .. "|" .. tostring(e.Duration or 0))
    end)
    each(DealItemTypes.FAVOR, function(e)
        print(prefix .. "FAVOR|" .. tostring(e.MaxAmount))
    end)
    each(DealItemTypes.RESOURCES, function(e)
        local res = GameInfo.Resources[e.ForType]
        if res and e.MaxAmount > 0 then
            local cons = GameInfo.Resource_Consumption and GameInfo.Resource_Consumption[res.ResourceType]
            local lump = (cons ~= nil and cons.Accumulate) and "1" or "0"
            print(prefix .. "RESOURCE|" .. res.ResourceType .. "|" .. lump .. "|"
                .. e.MaxAmount .. "|" .. (e.IsValid and "1" or "0"))
        end
    end)
    each(DealItemTypes.AGREEMENTS, function(e)
        local subName = mcpEnumName(DealAgreementTypes, e.SubType)
        print(prefix .. "AGREEMENT|" .. subName .. "|" .. tostring(e.Duration or 0) .. "|" .. usable(e))
        if withOptions[e.SubType] then
            local ok, options = pcall(function()
                return DealManager.GetPossibleDealItems(giver, receiver, DealItemTypes.AGREEMENTS, e.SubType, nil)
            end)
            if ok then
                for _, o in ipairs(options or {}) do
                    if o.IsValid then
                        local value = o.ForType
                        local optName = Locale.Lookup(o.ForTypeDisplayName or "")
                        if e.SubType == DealAgreementTypes.RESEARCH_AGREEMENT then
                            local tech = GameInfo.Technologies[value]
                            value = tech and tech.TechnologyType or value
                        elseif e.SubType == DealAgreementTypes.ALLIANCE then
                            local row = GameInfo.Alliances[value]
                            value = row and row.AllianceType:gsub("^ALLIANCE_", "") or value
                        end
                        print(prefix .. "AGREEMENT_OPTION|" .. subName .. "|" .. tostring(value)
                            .. "|" .. optName:gsub("|", "/"))
                    end
                end
            else
                print("ERR:OPTIONS|" .. subName .. " options failed: " .. tostring(options))
            end
        end
    end)
    each(DealItemTypes.CITIES, function(e)
        local owner = (e.SubType == 1) and receiver or giver
        print(prefix .. "CITY|" .. owner .. "|" .. e.ForType .. "|" .. usable(e) .. "|"
            .. mcpItemText(giver, receiver, DealItemTypes.CITIES, e.SubType, e.ForType))
    end)
    each(DealItemTypes.GREATWORK, function(e)
        print(prefix .. "GREATWORK|" .. e.ForType .. "|" .. usable(e) .. "|"
            .. mcpItemText(giver, receiver, DealItemTypes.GREATWORK, e.ForTypeDescriptionID, e.ForType))
    end)
    each(DealItemTypes.CAPTIVE, function(e)
        print(prefix .. "CAPTIVE|" .. e.ForType .. "|" .. usable(e) .. "|"
            .. mcpItemText(giver, receiver, DealItemTypes.CAPTIVE, 0, e.ForType))
    end)
end
print("__MCP_SENTINEL_TAG__")
