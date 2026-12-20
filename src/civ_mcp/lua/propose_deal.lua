-- Propose a deal to a player the game's AI answers (InGame context), step 1
-- of 2: build and send the deal. Used by propose_trade and form_alliance.
--
-- The AI's answer (a DealProposalAction: ACCEPTED, ADJUSTED, REJECTED, ...)
-- comes as the DealAction of a MAKE_DEAL diplomacy statement
-- (Events.DiplomacyStatement; the deal screen gets it from
-- DiplomacyActionView.lua MakeDeal_ApplyStatement through
-- DiploPopup_DealUpdated), and its reply deal replaces the INCOMING working
-- deal at the same time. Both arrive after this script has returned (live
-- T85): until then INCOMING still holds the reply to an earlier proposal.
-- Events.DiplomacyIncomingDeal did not fire for an AI answer. So a handler
-- that stays installed records every statement in __MCP_dealStatements, and
-- deal_answer.lua (step 2) reads them, and INCOMING, on a later round trip.
-- The session stays open until step 2 closes it.
--
-- Output: ERR:<CODE>|<text> when a check failed and nothing was sent,
-- otherwise DEAL_SENT; then the sentinel.

__MCP_AGREEMENT_DURATION_HELPER__
__MCP_DEAL_VALIDITY_HELPER__

local me = Game.GetLocalPlayer()
local target = __MCP_TARGET__
local pDiplo = Players[me]:GetDiplomacy()
__MCP_PRECHECK__

-- Always clear: the working deal persists across calls, and a leftover deal
-- would stack its items underneath ours and silently double the amounts
-- actually traded.
DealManager.ClearWorkingDeal(DealDirection.OUTGOING, me, target)
local deal = DealManager.GetWorkingDeal(DealDirection.OUTGOING, me, target)
if not deal then
    print("ERR:NO_DEAL_OBJECT|Failed to get working deal")
    print("__MCP_SENTINEL_TAG__")
    return
end
__MCP_ITEMS__
__MCP_VALIDITY_GATE__

-- Record every diplomacy statement, in order, keyed "<from>:<to>". Installed
-- once per Lua state (a loaded save starts a new one).
if __MCP_dealStatementHandler == nil then
    __MCP_dealStatements = {}
    __MCP_dealStatementHandler = function(fromP, toP, kVariants)
        pcall(function()
            local key = tostring(fromP) .. ":" .. tostring(toP)
            local list = __MCP_dealStatements[key]
            if list == nil then
                list = {}
                __MCP_dealStatements[key] = list
            end
            table.insert(list, {
                type = DiplomacyManager.GetKeyName(kVariants.StatementType),
                subType = DiplomacyManager.GetKeyName(kVariants.StatementSubType),
                dealAction = kVariants.DealAction,
                respondingTo = kVariants.RespondingToDealAction,
            })
        end)
    end
    Events.DiplomacyStatement.Add(__MCP_dealStatementHandler)
end
__MCP_dealStatements[tostring(target) .. ":" .. tostring(me)] = nil
-- The terms we send, for deal_answer.lua to compare an ADJUSTED reply with.
__MCP_dealSent = __MCP_dealSent or {}
__MCP_dealSent[tostring(target) .. ":" .. tostring(me)] = mcpDealSignature(deal)

local sendOk, sendErr = pcall(function()
    DiplomacyManager.RequestSession(me, target, "MAKE_DEAL")
    DealManager.SendWorkingDeal(DealProposalAction.PROPOSED, me, target)
end)
if not sendOk then
    print("ERR:SEND_FAILED|" .. tostring(sendErr))
    __MCP_CLOSE_SESSION__
    print("__MCP_SENTINEL_TAG__")
    return
end
print("DEAL_SENT")
print("__MCP_SENTINEL_TAG__")
