-- Propose a deal to a player the game's AI answers (InGame context), step 2
-- of 2: read the answer from the statements propose_deal.lua's handler
-- recorded (the DealAction of the last MAKE_DEAL statement from the target),
-- read the AI's reply deal (INCOMING), and act on it:
--   ACCEPTED  the AI takes the deal as proposed: we enact it;
--   ADJUSTED  the AI's reply is the deal it would agree to. When it has the
--             same terms as the deal we sent, we enact it (live T85: the AI
--             answers ADJUSTED, not ACCEPTED, to a deal it agrees to as is).
--             Otherwise it is a counter-offer: reported, not accepted;
--   anything else (REJECTED, EQUALIZE_FAILED, ...): reported.
-- Then the session is closed.
--
-- Output:
--   DEAL_WAITING                          no answer yet (only when not final;
--                                         the session stays open)
--   DEAL_TRACE|<type>|<subtype>|<deal action>|<responding to>
--     one per statement recorded from the target, for the log
--   DEAL_ANSWER|<answer>|<me>|<target>|<target civ name>
--     <answer> is the DealProposalAction name, NONE when no answer came, or
--     AGREED for an ADJUSTED reply with our terms
--   DEAL_TERMS|SENT                       the deal is enacted but the AI's
--                                         reply was empty: the items below are
--                                         the deal we sent
--   DEAL_ITEM|<giver>|<item type>|<name>|<value>|<amount>|<duration>|<extra>|<text>
--     one per item of the AI's reply; <name> is the resource type or the
--     agreement type, <value> the item's value type, <extra> the city's owner
--     (CITIES) or the tech type (RESEARCH_AGREEMENT)
--   then the sentinel. The effects of an enacted deal (peace, an alliance)
--   show on a later frame, so callers check them on a later round trip.

__MCP_DEAL_HELPERS__

local me = Game.GetLocalPlayer()
local target = __MCP_TARGET__
local pDiplo = Players[me]:GetDiplomacy()
local key = tostring(target) .. ":" .. tostring(me)
local statements = (__MCP_dealStatements and __MCP_dealStatements[key]) or {}
local answer = nil
for _, s in ipairs(statements) do
    if s.type == "MAKE_DEAL" and s.dealAction ~= nil then answer = s.dealAction end
end
if answer == nil and not __MCP_FINAL__ then
    print("DEAL_WAITING")
    print("__MCP_SENTINEL_TAG__")
    return
end
local function actionName(a)
    return a ~= nil and mcpEnumName(DealProposalAction, a) or "nil"
end
for _, s in ipairs(statements) do
    print("DEAL_TRACE|" .. tostring(s.type) .. "|" .. tostring(s.subType)
        .. "|" .. actionName(s.dealAction) .. "|" .. actionName(s.respondingTo))
end

-- Only read once the answer has come: before that INCOMING still holds the
-- reply to an earlier proposal.
local reply = answer and DealManager.GetWorkingDeal(DealDirection.INCOMING, me, target)
local sent = __MCP_dealSent and __MCP_dealSent[key]
local enact = answer == DealProposalAction.ACCEPTED
local answerName = answer and mcpEnumName(DealProposalAction, answer) or "NONE"
if answer == DealProposalAction.ADJUSTED and reply and sent
        and mcpDealSignature(reply) == sent then
    enact = true
    answerName = "AGREED"
end

local name = Locale.Lookup(PlayerConfigurations[target]:GetCivilizationShortDescription())
print("DEAL_ANSWER|" .. answerName .. "|" .. me .. "|" .. target .. "|" .. name)
-- The terms to report. An AI accepting a deal as proposed may send an empty
-- reply (live T95, a peace deal): then the terms are the deal we sent, which
-- the OUTGOING working deal still holds.
local shown = reply
if enact and (reply == nil or reply:GetItemCount() == 0) then
    shown = DealManager.GetWorkingDeal(DealDirection.OUTGOING, me, target)
    print("DEAL_TERMS|SENT")
end
if shown then
    for item in shown:Items() do
        local iType = item:GetType()
        local giver = item:GetFromPlayerID()
        local itemName = ""
        local extra = ""
        if iType == DealItemTypes.RESOURCES then
            local res = GameInfo.Resources[item:GetValueType() or -1]
            itemName = res and res.ResourceType or ""
        elseif iType == DealItemTypes.AGREEMENTS then
            itemName = mcpEnumName(DealAgreementTypes, item:GetSubType())
            if item:GetSubType() == DealAgreementTypes.RESEARCH_AGREEMENT then
                local tech = GameInfo.Technologies[item:GetValueType() or -1]
                extra = tech and tech.TechnologyType or ""
            end
        elseif iType == DealItemTypes.CITIES then
            -- Subtype 1: a city the receiver occupies (see mcpCityText).
            local receiver = (giver == me) and target or me
            extra = tostring((item:GetSubType() == 1) and receiver or giver)
        end
        print("DEAL_ITEM|" .. giver
            .. "|" .. mcpEnumName(DealItemTypes, iType)
            .. "|" .. itemName
            .. "|" .. tostring(item:GetValueType() or -1)
            .. "|" .. tostring(item:GetAmount() or 0)
            .. "|" .. tostring(item:GetDuration() or 0)
            .. "|" .. extra
            .. "|" .. mcpDealItemText(item, me, target))
    end
end
if __MCP_dealStatements then __MCP_dealStatements[key] = nil end
if __MCP_dealSent then __MCP_dealSent[key] = nil end

if enact then
    DealManager.SendWorkingDeal(DealProposalAction.ACCEPTED, me, target)
end
__MCP_CLOSE_SESSION__
print("__MCP_SENTINEL_TAG__")
