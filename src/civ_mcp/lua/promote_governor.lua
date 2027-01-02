-- promote_governor: give a governor a new ability (InGame context). It is the
-- command part of command_start.lua, which explains start() and report().
-- Placeholders set by governance.build_promote_governor:
--   __MCP_GOVERNOR_TYPE__    quoted type name
--   __MCP_PROMOTION_TYPE__   quoted type name
--
-- The operation is PROMOTE_GOVERNOR, not APPOINT_GOVERNOR, and takes the row
-- indices, not the hashes (GovernorDetailsPanel.lua).

local me = Game.GetLocalPlayer()
local GOVERNOR = __MCP_GOVERNOR_TYPE__
local PROMOTION = __MCP_PROMOTION_TYPE__

-- A promotion needs at least one of its prerequisites. Returns whether that
-- holds, and the names of the prerequisites.
local function prerequisitesMet(governor)
    local names = {}
    for row in GameInfo.GovernorPromotionPrereqs() do
        if row.GovernorPromotionType == PROMOTION then
            local req = GameInfo.GovernorPromotions[row.PrereqGovernorPromotion]
            if req then
                if governor:HasPromotion(req.Index) then return true, "" end
                table.insert(names, Locale.Lookup(req.Name))
            end
        end
    end
    return #names == 0, table.concat(names, ", ")
end

local function start()
    local pGovs = Players[me]:GetGovernors()
    local gov = GameInfo.Governors[GOVERNOR]
    if gov == nil then return nil, "GOVERNOR_NOT_FOUND|" .. GOVERNOR end
    if not pGovs:HasGovernor(gov.Hash) then return nil, "NOT_APPOINTED|" .. GOVERNOR .. " not appointed" end
    local promo = GameInfo.GovernorPromotions[PROMOTION]
    if promo == nil then return nil, "PROMOTION_NOT_FOUND|" .. PROMOTION end
    local governor = pGovs:GetGovernor(gov.Hash)
    -- Checked before CanPromoteGovernor, for a specific reason in place of a
    -- generic one.
    if governor:HasPromotion(promo.Index) then return nil, "ALREADY_PROMOTED|" .. PROMOTION .. " already earned" end
    if pGovs:GetGovernorPoints() - pGovs:GetGovernorPointsSpent() <= 0 then
        return nil, "CANNOT_PROMOTE|No governor points available (0 remaining)"
    end
    if not pGovs:CanPromoteGovernor(gov.Hash) then return nil, "CANNOT_PROMOTE|Governor has no available promotions" end
    local met, names = prerequisitesMet(governor)
    if not met then return nil, "PREREQ_NOT_MET|" .. PROMOTION .. " requires one of: " .. names end

    local before = {
        hash = gov.Hash, promotion = promo.Index,
        text = Locale.Lookup(gov.Name) .. " with " .. Locale.Lookup(promo.Name),
    }
    local params = {}
    params[PlayerOperations.PARAM_GOVERNOR_TYPE] = gov.Index
    params[PlayerOperations.PARAM_GOVERNOR_PROMOTION_TYPE] = promo.Index
    UI.RequestPlayerOperation(me, PlayerOperations.PROMOTE_GOVERNOR, params)
    return before
end

local function report(before)
    if not Players[me]:GetGovernors():GetGovernor(before.hash):HasPromotion(before.promotion) then
        return nil, "PROMOTION_FAILED|" .. PROMOTION .. " was not applied"
    end
    return "PROMOTED|" .. before.text
end
