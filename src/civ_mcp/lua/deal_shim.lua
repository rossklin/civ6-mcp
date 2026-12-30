-- Deal shim: wraps SendWorkingDeal, IsAutoPropose, UpdateDealStatus and
-- OnContinue in the DiplomacyDealView state for managed player IDs.
--
-- This file is a TEMPLATE loaded by build_deal_shim_install_lua() in
-- handoff.py.  Two tags are substituted before the Lua is sent to the game:
--   __MCP_MANAGED_IDS_TAG__  -> {[p]=true,[q]=true,...} for the managed IDs
--   __MCP_SENTINEL_TAG__     -> the response sentinel (see _helpers.SENTINEL)
--
-- Idempotent re-arm: each wrapped function's original is captured once
-- (when __MCP_orig_* is nil) and called through a LOCAL upvalue, so repeated
-- installs never stack wrappers and can never self-recurse.

-- Per-player lookup table for the managed check (idempotent overwrite).
__MCP_managed_ids = __MCP_MANAGED_IDS_TAG__
__MCP_managed_deal = false

-- Install counter: persists across re-arms within one Lua state, resets on
-- save load. Lets us read re-arm frequency off the log and confirm re-arms
-- no longer stack (each re-arm prints a new count and never crashes).
__MCP_shim_install_count = (__MCP_shim_install_count or 0) + 1

-- IsAutoPropose override ---------------------------------------------------
-- Always return false. With auto-propose off the human always sees a Propose
-- button and must click it explicitly, giving us a clean PROPOSED to
-- intercept. The guard keeps __MCP_orig_IAP pointing at the real function so
-- uninstall/health-check restore the right thing.
if __MCP_orig_IAP == nil then
    __MCP_orig_IAP = IsAutoPropose
end
IsAutoPropose = function()
    return false
end

-- UpdateDealStatus wrapper -------------------------------------------------
-- After the game's UpdateProposalButtons runs and hides Accept (because
-- ms_OtherPlayerIsHuman is false), force the buttons back for managed
-- targets. Find the other player by scanning for the open diplomacy session.
if __MCP_orig_UDS == nil then
    __MCP_orig_UDS = UpdateDealStatus
end
local origUDS = __MCP_orig_UDS
UpdateDealStatus = function()
    origUDS()

    print("MCP_TRACE|UDS|proposal_id=" .. tostring(__MCP_deal_proposal_id or "nil"))

    local me = Game.GetLocalPlayer()
    local other = -1
    for i = 0, 62 do
        if i ~= me then
            local sid = DiplomacyManager.FindOpenSessionID(me, i)
            if sid and sid >= 0 then
                other = i; break
            end
        end
    end

    if other >= 0 and __MCP_managed_ids[other] then
        Controls.RefuseDeal:SetHide(false)
        Controls.EqualizeDeal:SetHide(true)

        if __MCP_deal_proposal_id ~= nil then
            -- The human is reviewing a mailbox proposal from this civ.
            Controls.AcceptDeal:SetHide(false)
            Controls.AcceptDeal:LocalizeAndSetText("LOC_DIPLOMACY_DEAL_ACCEPT_DEAL")
            Controls.RefuseDeal:LocalizeAndSetText("LOC_DIPLOMACY_DEAL_REFUSE_DEAL")

            local cfg = PlayerConfigurations[other]
            local name = cfg and Locale.Lookup(cfg:GetLeaderName()) or ("P" .. tostring(other))
            Controls.LeaderDialog:SetText(name .. ' proposes the following deal:')
        else
            -- The human is composing a deal of their own.  Offer "Propose"
            -- only for a deal that has items and passes the game's own
            -- validation, so an empty deal cannot be filed.
            local pDeal = DealManager.GetWorkingDeal(DealDirection.OUTGOING, me, other)
            local valid = pDeal ~= nil and pDeal:GetItemCount() > 0
                and pDeal:Validate() == DealValidationResult.VALID
            Controls.AcceptDeal:SetHide(not valid)
            Controls.AcceptDeal:SetText("Propose")
            Controls.RefuseDeal:SetText("Never mind")
            -- origUDS left the game's own leader line, unless an earlier
            -- review put "X proposes the following deal" there.
            SetDefaultLeaderDialogText()
        end
        -- origUDS sized the buttons for the labels it had set.
        ResizeDealAndButtons()
    end
end

-- OnContinue wrapper ---------------------------------------------------------
-- OnContinue hides the trade screen; every exit goes through it (the exit
-- animation's end callback and the accept path both call it by name).  Clear
-- the review flag there.  Without this, refusing or escaping out of a
-- reviewed proposal left the flag set, and the next deal the human composed
-- was sent as an acceptance of the old proposal.
if __MCP_orig_OnContinue == nil then
    __MCP_orig_OnContinue = OnContinue
end
local origOnContinue = __MCP_orig_OnContinue
OnContinue = function()
    if __MCP_deal_proposal_id ~= nil then
        -- A reviewed proposal was closed without Accept (the Refuse button,
        -- Escape, or the end of the turn): report it as declined.  An accept
        -- clears the flag before the screen closes, so it never gets here.
        print("MCPDEAL_RESPONDED|" .. tostring(__MCP_deal_proposal_id) .. "|REJECTED")
    end
    __MCP_deal_proposal_id = nil
    __MCP_managed_deal = false
    return origOnContinue()
end

-- Agent-readable item label ------------------------------------------------
-- The mailbox shows the human's items to the agent; raw enum values and
-- indexes are meaningless there. This state has the enums and GameInfo, so
-- the label is made HERE, at serialization time, with the shared
-- mcpDealItemText (deal_helpers.lua, prepended to this script). Appended as
-- |label=... (pipe-sanitized); _format_mailbox_item prefers the label.

__MCP_DEAL_HELPERS__

local function mcp_item_label(item, fromP, toP)
    local ok, label = pcall(mcpDealItemText, item, fromP, toP)
    if not ok then
        print("MCP_TRACE|deal item label failed: " .. tostring(label))
        return ""
    end
    return (tostring(label):gsub("|", "/"))
end

-- SendWorkingDeal wrapper --------------------------------------------------
-- Same guard + local-upvalue pattern: the guard keeps the global pointing at
-- the real function; the local upvalue (origSWD) makes self-recursion
-- impossible even if the guard is removed again.
if __MCP_orig_SWD == nil then
    __MCP_orig_SWD = DealManager.SendWorkingDeal
end
local origSWD = __MCP_orig_SWD
DealManager.SendWorkingDeal = function(action, fromP, toP)
    -- Diagnostic: log every call to trace what fires.
    print("MCP_TRACE|SWD|action=" .. tostring(action)
        .. "|fromP=" .. tostring(fromP)
        .. "|toP=" .. tostring(toP)
        .. "|proposal_id=" .. tostring(__MCP_deal_proposal_id or "nil"))

    -- Only intercept for managed targets.
    if __MCP_managed_ids[toP] or __MCP_managed_ids[fromP] then
        -- INSPECT (7): suppress; we don't want the AI evaluating the deal.
        if action == DealProposalAction.INSPECT then
            print("MCPDEAL|INSPECT|suppressed|from=" .. tostring(fromP) .. "|to=" .. tostring(toP))
            return
        end

        -- PROPOSED (4): if __MCP_deal_proposal_id is set, this is the human
        -- accepting a mailbox deal (print HUMAN_ACCEPTED); otherwise it's a
        -- new proposal from the human (serialise and mailbox it).
        if action == DealProposalAction.PROPOSED then
            if __MCP_deal_proposal_id ~= nil then
                print("MCP_TRACE|HUMAN_ACCEPTED|" .. tostring(__MCP_deal_proposal_id)
                    .. "|from=" .. tostring(fromP)
                    .. "|to=" .. tostring(toP))
                -- Tell the server, so the proposing agent learns the answer.
                print("MCPDEAL_RESPONDED|" .. tostring(__MCP_deal_proposal_id) .. "|ACCEPTED")
                __MCP_deal_proposal_id = nil
                return origSWD(DealProposalAction.ACCEPTED, fromP, toP)
            end

            print("MCPDEAL|PROPOSED|from=" .. tostring(fromP) .. "|to=" .. tostring(toP))

            local pDeal = DealManager.GetWorkingDeal(0, fromP, toP)
            if pDeal then
                for item in pDeal:Items() do
                    local iType = item:GetType()
                    local typeName = "UNKNOWN"
                    if iType == DealItemTypes.GOLD then
                        typeName = "GOLD"
                    elseif iType == DealItemTypes.RESOURCES then
                        typeName = "RESOURCE"
                    elseif iType == DealItemTypes.AGREEMENTS then
                        typeName = "AGREEMENT"
                    elseif iType == DealItemTypes.FAVOR then
                        typeName = "FAVOR"
                    elseif iType == DealItemTypes.CITIES then
                        typeName = "CITY"
                    elseif iType == DealItemTypes.GREATWORK then
                        typeName = "GREAT_WORK"
                    elseif iType == DealItemTypes.CAPTIVE then
                        typeName = "CAPTIVE"
                    end

                    if (typeName == "UNKNOWN") then
                        print("MCP_TRACE|Deal contained unknown item type " .. tostring(iType))
                    end

                    local line = "MCPDEAL_ITEM|" .. typeName
                        .. "|from=" .. tostring(item:GetFromPlayerID())
                        .. "|amount=" .. tostring(item:GetAmount())
                        .. "|duration=" .. tostring(item:GetDuration())
                        .. "|sub=" .. tostring(item:GetSubType() or -1)
                    -- Left out for an agreement without a value (open
                    -- borders, peace).
                    local value = mcpDealItemValue(item)
                    if value ~= nil then line = line .. "|value=" .. tostring(value) end
                    local label = mcp_item_label(item, fromP, toP)
                    if label ~= "" then line = line .. "|label=" .. label end
                    print(line)
                end
            end

            print("MCPDEAL_END")

            -- The proposal is filed; nothing will answer in this session, so
            -- leave the trade screen the way Escape does: OnResumeGame closes
            -- the session and plays the exit animation, which returns the
            -- human to the leader's overview (verified live 2026-12-05).
            local okR, errR = pcall(OnResumeGame)
            if not okR then
                print("MCP_TRACE|DEAL_PROPOSED|close_failed|" .. tostring(errR))
            end
            return
        end
        -- ACCEPTED (1) / REJECTED (2): allow through (forced-deal execution).
    end

    return origSWD(action, fromP, toP)
end

print("DEALSHIM|installed|install_count=" .. tostring(__MCP_shim_install_count))
print("__MCP_SENTINEL_TAG__")
