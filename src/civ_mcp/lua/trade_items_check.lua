-- Resolve the items an agent named for a deal against the engine's list of
-- possible deal items (InGame context), the list the native trade screen
-- offers (DiplomacyDealView.lua, PopulateAvailable*):
-- DealManager.GetPossibleDealItems(giver, receiver, itemType, deal). Each
-- entry carries ForType (the item: resource index, city ID, great work
-- index, agreement option), SubType, MaxAmount and IsValid. The values a
-- deal item needs are taken from the matching entry, so no item rule is
-- re-implemented here.
--
-- Resources (DiplomacyDealView_Expansion2.lua, OnClickAvailableResource): a
-- resource whose GameInfo.Resource_Consumption row has Accumulate set
-- (strategic resources in Gathering Storm) is traded as a lump sum with
-- duration 0; any other resource one copy for 30 turns.
--
-- Input: __MCP_REFS__, a list of {i, kind, from, to, ...}:
--   RESOURCE   name
--   CITY       owner, id      (the city's ID in its owner's city list)
--   GREATWORK  id             (the great work's index)
--   CAPTIVE    id
--   AGREEMENT  sub (DealAgreementTypes name), value (player ID) or tech
--              (TECH_ type, for a research agreement)
--
-- Output, one line per ref:
--   REF|<i>|RES|<lump 1/0>|<ResourceClassType>|<max>|<valid 1/0>
--   REF|<i>|OK|<subtype>|<value>|<war type>|<duration>|<text>
--   REF|<i>|NO|<reason>
-- then the sentinel.

__MCP_DEAL_HELPERS__

local refs = __MCP_REFS__

local possibleCache = {}
local function possible(giver, receiver, itemType, subType)
    local key = table.concat({giver, receiver, itemType, tostring(subType)}, ":")
    if possibleCache[key] ~= nil then return possibleCache[key] end
    local ok, entries = pcall(function()
        if subType ~= nil then
            return DealManager.GetPossibleDealItems(giver, receiver, itemType, subType, nil)
        end
        return DealManager.GetPossibleDealItems(giver, receiver, itemType, nil)
    end)
    if not ok then error("GetPossibleDealItems failed: " .. tostring(entries)) end
    possibleCache[key] = entries or {}
    return possibleCache[key]
end

local function usable(entry)
    return entry.IsValid or entry.ValidationResult == DealValidationResult.MISSING_DEPENDENCY
end

local function names(entries, describe)
    local t = {}
    for _, e in ipairs(entries) do table.insert(t, describe(e)) end
    if #t == 0 then return "none" end
    return table.concat(t, ", ")
end

local function resolveResource(r)
    local res = GameInfo.Resources[r.name]
    if res == nil then return "NO|" .. r.name .. " is not a resource type" end
    local cons = GameInfo.Resource_Consumption and GameInfo.Resource_Consumption[res.ResourceType]
    local lump = (cons ~= nil and cons.Accumulate) and "1" or "0"
    local entry = nil
    for _, e in ipairs(possible(r.from, r.to, DealItemTypes.RESOURCES)) do
        if e.ForType == res.Index then entry = e end
    end
    local maxAmount = entry and entry.MaxAmount or 0
    local valid = (entry == nil or entry.IsValid ~= false) and "1" or "0"
    return "RES|" .. lump .. "|" .. res.ResourceClassType .. "|" .. maxAmount .. "|" .. valid
end

local function ok(r, itemType, subType, value, warType, duration)
    return "OK|" .. tostring(subType) .. "|" .. tostring(value) .. "|" .. tostring(warType)
        .. "|" .. tostring(duration) .. "|"
        .. mcpItemText(r.from, r.to, itemType, subType, value, 0, duration)
end

local function resolveCity(r)
    local entries = possible(r.from, r.to, DealItemTypes.CITIES)
    for _, e in ipairs(entries) do
        local owner = (e.SubType == 1) and r.to or r.from
        if e.ForType == r.id and owner == r.owner then
            if not usable(e) then
                return "NO|" .. mcpItemText(r.from, r.to, DealItemTypes.CITIES, e.SubType, e.ForType)
                    .. " cannot be traded now"
            end
            return ok(r, DealItemTypes.CITIES, e.SubType, e.ForType, -1, 0)
        end
    end
    local city = Players[r.owner] and Players[r.owner]:GetCities():FindID(r.id)
    if city == nil then
        return "NO|P" .. r.owner .. " has no city with id " .. r.id
    end
    local listed = names(entries, function(e)
        return mcpItemText(r.from, r.to, DealItemTypes.CITIES, e.SubType, e.ForType)
    end)
    return "NO|" .. Locale.Lookup(city:GetName()) .. " [owner P" .. r.owner .. ", id " .. r.id
        .. "] is not a city P" .. r.from .. " can give P" .. r.to .. " (capitals never can)."
        .. " Cities P" .. r.from .. " can give: " .. listed
end

local function resolveByForType(r, itemType, label, subTypeOf)
    local entries = possible(r.from, r.to, itemType)
    for _, e in ipairs(entries) do
        if e.ForType == r.id then
            if not usable(e) then return "NO|" .. label .. " " .. r.id .. " cannot be traded now" end
            return ok(r, itemType, subTypeOf(e), e.ForType, -1, 0)
        end
    end
    return "NO|P" .. r.from .. " has no tradeable " .. label .. " " .. r.id
        .. "; tradeable: " .. names(entries, function(e) return tostring(e.ForType) end)
end

local function resolveAgreement(r)
    local subType = DealAgreementTypes[r.sub]
    if subType == nil then return "NO|" .. tostring(r.sub) .. " is not an agreement type" end
    local top = nil
    for _, e in ipairs(possible(r.from, r.to, DealItemTypes.AGREEMENTS)) do
        if e.SubType == subType then top = e end
    end
    if top == nil then
        -- Same text from either side: a joint war is checked for both.
        return "NO|" .. r.sub .. " is not offered between P" .. math.min(r.from, r.to)
            .. " and P" .. math.max(r.from, r.to) .. " now"
    end
    local value = r.value
    if r.tech ~= nil then
        local tech = GameInfo.Technologies[r.tech]
        if tech == nil then return "NO|" .. r.tech .. " is not a technology" end
        value = tech.Index
    end
    local options = possible(r.from, r.to, DealItemTypes.AGREEMENTS, subType)
    for _, o in ipairs(options) do
        if o.ForType == value then
            if not o.IsValid then return "NO|" .. r.sub .. " option " .. tostring(value) .. " is not valid now" end
            local warType = (o.Parameters and o.Parameters.WarType) or -1
            return ok(r, DealItemTypes.AGREEMENTS, subType, value, warType, top.Duration or 0)
        end
    end
    return "NO|" .. tostring(value) .. " is not an option for " .. r.sub .. "; options: "
        .. names(options, function(o) return tostring(o.ForType) .. " (" .. Locale.Lookup(o.ForTypeDisplayName or "") .. ")" end)
end

for _, r in ipairs(refs) do
    local okCall, result = pcall(function()
        if r.kind == "RESOURCE" then return resolveResource(r)
        elseif r.kind == "CITY" then return resolveCity(r)
        elseif r.kind == "GREATWORK" then
            return resolveByForType(r, DealItemTypes.GREATWORK, "great work",
                function(e) return e.ForTypeDescriptionID end)
        elseif r.kind == "CAPTIVE" then
            return resolveByForType(r, DealItemTypes.CAPTIVE, "captured spy",
                function(e) return 0 end)
        elseif r.kind == "AGREEMENT" then return resolveAgreement(r)
        end
        return "NO|unknown item kind " .. tostring(r.kind)
    end)
    if not okCall then result = "ERR|" .. tostring(result) end
    print("REF|" .. r.i .. "|" .. result)
end
print("__MCP_SENTINEL_TAG__")
