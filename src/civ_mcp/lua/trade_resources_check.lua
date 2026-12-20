-- How each resource in a proposed trade is traded, and how much its giver
-- can give, read the way the native trade screen reads it (InGame context).
--
-- Kind (DiplomacyDealView_Expansion2.lua, OnClickAvailableResource): a
-- resource whose GameInfo.Resource_Consumption row has Accumulate set
-- (strategic resources in Gathering Storm) is traded as a lump sum with
-- duration 0; any other resource is traded one copy for 30 turns.
--
-- Stock (DiplomacyDealView.lua, PopulateAvailableResources): the entries of
-- DealManager.GetPossibleDealItems(giver, receiver, RESOURCES, deal) carry
-- ForType (resource index), MaxAmount (what the giver can give) and IsValid
-- (false when the receiver has no room under its cap).
--
-- Output, one line per item:
--   RES|<name>|<giver>|<lump 1/0>|<ResourceClassType>|<max>|<valid 1/0>
--   RES_UNKNOWN|<name>                    no such resource
--   RES_NOSTOCK|<name>|<giver>|<reason>   GetPossibleDealItems failed
-- <max> is 0 when the giver has none to trade (no entry for the resource).

local proposer = __MCP_PROPOSER__
local target = __MCP_TARGET__
local items = __MCP_ITEMS__

-- Possible resource entries by giver, keyed by resource index.
local possibleByGiver = {}
local function possibleFor(giver)
    if possibleByGiver[giver] ~= nil then return possibleByGiver[giver] end
    local receiver = (giver == proposer) and target or proposer
    local ok, entries = pcall(function()
        return DealManager.GetPossibleDealItems(giver, receiver, DealItemTypes.RESOURCES, nil)
    end)
    if not ok or entries == nil then
        possibleByGiver[giver] = tostring(entries)
        return possibleByGiver[giver]
    end
    local byType = {}
    for _, entry in ipairs(entries) do
        byType[entry.ForType] = entry
    end
    possibleByGiver[giver] = byType
    return byType
end

for _, it in ipairs(items) do
    local res = GameInfo.Resources[it.name]
    if res == nil then
        print("RES_UNKNOWN|" .. it.name)
    else
        local cons = GameInfo.Resource_Consumption and GameInfo.Resource_Consumption[res.ResourceType]
        local lump = (cons ~= nil and cons.Accumulate) and "1" or "0"
        local possible = possibleFor(it.from)
        if type(possible) ~= "table" then
            print("RES_NOSTOCK|" .. it.name .. "|" .. it.from .. "|" .. possible)
        else
            local entry = possible[res.Index]
            local maxAmount = entry and entry.MaxAmount or 0
            local valid = (entry == nil or entry.IsValid ~= false) and "1" or "0"
            print("RES|" .. it.name .. "|" .. it.from .. "|" .. lump .. "|"
                .. res.ResourceClassType .. "|" .. maxAmount .. "|" .. valid)
        end
    end
end
print("__MCP_SENTINEL_TAG__")
