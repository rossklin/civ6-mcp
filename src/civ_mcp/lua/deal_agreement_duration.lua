-- Duration (in turns) for an agreement deal item, read the way the native
-- trade screen reads it (DiplomacyDealView.lua, PopulateAvailableAgreements):
-- the engine's list of possible agreement items carries a Duration per entry,
-- and the screen passes that value to SetDuration.
--
-- Call this BEFORE adding the item to the deal, as the native screen does.
-- partyA and partyB are the two players of the deal; fromP is the one of them
-- that provides the item.
--
-- Returns nil after printing a __DEAL_DURATION_WARN_PREFIX__ line when the
-- engine lists no entry for the subtype. The caller then leaves the duration
-- unset.
local function mcpAgreementDuration(deal, fromP, partyA, partyB, subType)
    local toP = (fromP == partyA) and partyB or partyA
    local ok, entries = pcall(function()
        return DealManager.GetPossibleDealItems(fromP, toP, DealItemTypes.AGREEMENTS, deal)
    end)
    if not ok or entries == nil then
        print("__DEAL_DURATION_WARN_PREFIX__GetPossibleDealItems failed: " .. tostring(entries)
            .. " (from=" .. tostring(fromP) .. " to=" .. tostring(toP) .. ")")
        return nil
    end
    for _, entry in ipairs(entries) do
        if entry.SubType == subType then return entry.Duration end
    end
    print("__DEAL_DURATION_WARN_PREFIX__no possible agreement entry for subtype " .. tostring(subType)
        .. " (from=" .. tostring(fromP) .. " to=" .. tostring(toP) .. ")")
    return nil
end
