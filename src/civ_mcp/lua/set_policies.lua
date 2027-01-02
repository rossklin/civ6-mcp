-- set_policies: fill EVERY government slot in one atomic change (InGame
-- context). It is the command part of command_start.lua, which explains
-- start() and report().
--
-- This file is a TEMPLATE loaded by build_set_policies() in governance.py,
-- which injects the {slot, PolicyType} assignment pairs. A government is only
-- valid with all slots filled, so the assignment must cover every slot; all
-- slots are cleared and refilled in a single RequestPolicyChanges batch.
-- Partial assignments are refused.
--
-- The engine's CanSlotPolicy first checks !IsPolicyActive (see the game's
-- own GovernmentScreen.lua), so it rejects ANY policy that is currently
-- slotted, whatever the target slot. Since this batch clears every slot, a
-- move of an already-active card is legal, so a slot's assignment is valid
-- when CanSlotPolicy accepts it OR the policy is currently active in any
-- slot.
--
-- Changing policies may have to be unlocked first, for gold (or faith, by a
-- game rule). The engine charges that even when we cannot pay it (live-
-- verified T122: 195 gold from a treasury of 11.71), so the price is checked
-- here, as GovernmentScreen.lua does.

local me = Game.GetLocalPlayer()
local slotNames = {[0]="Economic", [1]="Military", [2]="Diplomatic", [3]="Wildcard", [4]="Wildcard"}
local slotTypeMap = {SLOT_ECONOMIC=0, SLOT_MILITARY=1, SLOT_DIPLOMATIC=2, SLOT_WILDCARD=3, SLOT_GREAT_PERSON=4}

local assignments = {
    __MCP_ASSIGNMENTS__
}

local function start()
    local pCulture = Players[me]:GetCulture()
    local numSlots = pCulture:GetNumPolicySlots()
    if numSlots <= 0 then return nil, "NO_GOVERNMENT|No government selected" end

    -- Structural check: every government slot must be assigned. Duplicate
    -- indices are impossible (the builder injects unique dict keys).
    local assigned = {}
    for _, a in ipairs(assignments) do
        local k = a[1]
        if k < 0 or k >= numSlots then
            return nil, "SLOT_OUT_OF_RANGE|slot " .. k .. " - this government has " .. numSlots .. " slots (0-" .. (numSlots - 1) .. ")"
        end
        assigned[k] = true
    end
    for k = 0, numSlots - 1 do
        if not assigned[k] then
            return nil, "MISSING_SLOT|slot " .. k .. " (" .. (slotNames[pCulture:GetSlotType(k)] or "unknown") .. ") - assignments must fill ALL " .. numSlots .. " slots"
        end
    end

    local clearList, addList = {}, {}
    for k = 0, numSlots - 1 do table.insert(clearList, k) end
    for _, a in ipairs(assignments) do
        local slot, policyType = a[1], a[2]
        local pe = GameInfo.Policies[policyType]
        if pe == nil then return nil, "POLICY_NOT_FOUND|" .. policyType end
        -- Static type gate: catches e.g. a military card in the economic slot
        -- before the engine silently no-ops the change.
        local sType = pCulture:GetSlotType(slot)
        local pSlot = slotTypeMap[pe.GovernmentSlotType] or -1
        if sType < 3 and pSlot ~= sType and pe.GovernmentSlotType ~= "SLOT_WILDCARD" then
            return nil, "SLOT_MISMATCH|" .. policyType .. " (" .. pe.GovernmentSlotType .. ") cannot go in slot " .. slot .. " (" .. slotNames[sType] .. ")"
        end
        -- Engine gate, rescued for cards currently active in ANY slot.
        if not pCulture:CanSlotPolicy(pe.Index, slot) then
            local active = false
            for k = 0, numSlots - 1 do
                if pCulture:GetSlotPolicy(k) == pe.Index then active = true; break end
            end
            if not active then
                return nil, "CANNOT_SLOT|" .. policyType .. " (" .. (pe.GovernmentSlotType or "unknown") .. ") rejected for slot " .. slot .. " (" .. (slotNames[sType] or "unknown") .. ") - not slottable and not currently active in any slot"
            end
        end
        addList[slot] = pe.Hash
    end

    local cost = pCulture:GetCostToUnlockPolicies() or 0
    local currency, balance = "gold", Players[me]:GetTreasury():GetGoldBalance()
    if GlobalParameters.GOVERNMENT_UNLOCK_WITH_FAITH ~= 0 and GlobalParameters.GOVERNMENT_UNLOCK_WITH_FAITH ~= nil then
        currency, balance = "faith", Players[me]:GetReligion():GetFaithBalance()
    end
    if cost > balance then
        return nil, "CANNOT_AFFORD_UNLOCK|Changing policies costs " .. cost .. " " .. currency .. " this turn and you have "
            .. math.floor(balance) .. ". It is free right after completing a civic or changing government. Nothing was changed."
    end

    UI.RequestPlayerOperation(me, PlayerOperations.UNLOCK_POLICIES, {})
    pCulture:RequestPolicyChanges(clearList, addList)
    return { paid = cost > 0 and ("|paid " .. cost .. " " .. currency .. " to unlock") or "" }
end

local function report(before)
    local pCulture = Players[me]:GetCulture()
    local shown, wrong = {}, {}
    for _, a in ipairs(assignments) do
        local index = pCulture:GetSlotPolicy(a[1])
        local row = index ~= nil and index >= 0 and GameInfo.Policies[index] or nil
        local card = row and row.PolicyType or "EMPTY"
        table.insert(shown, "slot " .. a[1] .. ": " .. card)
        if card ~= a[2] then table.insert(wrong, "slot " .. a[1] .. " has " .. card .. " instead of " .. a[2]) end
    end
    if #wrong > 0 then
        return nil, "POLICIES_NOT_SET|The game did not take the change: " .. table.concat(wrong, ", ") .. before.paid
    end
    return "POLICIES_SET|" .. table.concat(shown, ", ") .. before.paid
end
