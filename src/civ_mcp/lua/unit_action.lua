-- unit_action: execute any unit command or operation by its DB id (InGame
-- context).
--
-- This file is a TEMPLATE loaded by build_unit_action() in units.py. It is the
-- command part of command_start.lua, which explains start() and report().
-- Tags substituted before the Lua is sent to the game:
--   __UNIT_ID__            -> engine unit id (UnitManager.GetUnit key)
--   __ACTION_ID__          -> quoted DB action id ("UNITCOMMAND_GIFT" or
--                             "UNITOPERATION_FORTIFY" — the same ids shown in
--                             the unit's unit_action list in game state)
--   __HAS_PLOT__ / __P_X__ / __P_Y__      -> optional target tile
--   __HAS_TARGET_UNIT__ / __TARGET_UNIT_ID__ -> optional partner unit
--   __HAS_IMPROVEMENT__ / __IMPROVEMENT__    -> improvement type to build
--   __HAS_PROMOTION__ / __PROMOTION_TYPE__   -> promotion to apply
--   __HAS_WMD__ / __WMD_TYPE__               -> WMD type to strike with
--   LUA_GAME_TEXT         -> mcpCleanText (see _helpers.lua_game_text)
--   LUA_COMMAND_COMMON    -> the shared lookups (command_common.lua)
--
-- Mirrors the game UI's generic execution path (UnitPanel.OnUnitActionClicked
-- -> UnitManager.RequestCommand / RequestOperation): resolve the id in
-- GameInfo, build the parameter table, validate with the same CanStart call
-- the UI uses, then send the request. The interface-mode layer the UI uses
-- for target selection is bypassed — target plots arrive as PARAM_X/PARAM_Y
-- exactly the way the UI's mode handlers (WorldInput.lua) forward them.
--
-- Parameter-key notes (all repo- or UI-verified):
--   * spy operations take PARAM_X0/PARAM_Y0, not PARAM_X/PARAM_Y (live-
--     verified in the old espionage builders; the game UI's choosers use X/Y
--     but X0/Y0 is what worked through the tuner).
--   * commands take UnitCommandTypes.PARAM_X/Y (airlift); operations take
--     UnitOperationTypes.PARAM_X/Y.
--   * requests always pass a table — for no-param actions the {{}} shape
--     (a table holding an empty table) that the legacy builders verified.
--     Checks pass nil instead when no real parameter was supplied, matching
--     the UI's bare strict check.
--   * FORM_CORPS / FORM_ARMY / ENTER_FORMATION take the partner unit's
--     PARAM_UNIT_PLAYER + PARAM_UNIT_ID (WorldInput.FormCorps shape).
--
-- Actions owned by dedicated commands are refused here (same deny-list as
-- the UACTION enumeration in units.lua) so the generic command can never
-- bypass move_unit/attack_unit/found_city and the chooser flows.
--
-- The report is the same for every action: where the unit went, its movement
-- and charges left, or that it is gone. Whether the action took is checked
-- only for a promotion and an improvement; for the others the engine's own
-- check before the order has to do.

__LUA_GAME_TEXT__
__LUA_COMMAND_COMMON__

local unitId = __UNIT_ID__
local actionId = __ACTION_ID__

local DENY_ACTIONS = {
    UNITOPERATION_MOVE_TO = true,
    UNITOPERATION_RANGE_ATTACK = true,
    UNITOPERATION_AIR_ATTACK = true,
    UNITOPERATION_FOUND_CITY = true,
    UNITOPERATION_FOUND_RELIGION = true,
    UNITOPERATION_EVANGELIZE_BELIEF = true,
    UNITOPERATION_MAKE_TRADE_ROUTE = true,
    UNITOPERATION_SKIP_TURN = true,
    UNITCOMMAND_NAME_UNIT = true,
}

-- Own-tile operations: attach the unit's plot so the engine validates the
-- actual tile (paramless checks are weak — live-verified T85: a builder on
-- a featureless city center passed the strict REMOVE_FEATURE check) and so
-- the request carries the same param shape the legacy builders used. Only
-- applied when the caller supplied no target of its own (build_unit_action
-- enforces the exclusivity).
local OWN_TILE_OPS = {
    UNITOPERATION_REMOVE_FEATURE = true,
    UNITOPERATION_REMOVE_IMPROVEMENT = true,
    UNITOPERATION_REPAIR = true,
    UNITOPERATION_REPAIR_ROUTE = true,
    UNITOPERATION_BUILD_ROUTE = true,
    UNITOPERATION_SPREAD_RELIGION = true,
}

-- Clean an engine failure string for the reply: localize LOC keys
-- (nil-guarded — Locale.Lookup(nil) raises) and remove the delimiters our
-- line format uses. A long reason is cut, without leaving half a markup tag.
local function cleanReason(s)
    if s == nil then return "" end
    local t = tostring(s)
    pcall(function() t = tostring(Locale.Lookup(s)) end)
    t = mcpCleanText(t):gsub("[,;~]", " ")
    if #t > 90 then t = t:sub(1, 90):gsub("%[[^%]]*$", "") .. "..." end
    return t
end

local function collectReasons(results, out, forCommand)
    if results == nil then return end
    local arr = results[UnitOperationResults.FAILURE_REASONS]
    if type(arr) == "table" then
        for _, r in ipairs(arr) do
            local c = cleanReason(r)
            if c ~= "" then table.insert(out, c) end
        end
    end
    -- Only COMMANDS nest reason strings in sub-tables; operation results
    -- nest effect DESCRIPTIONS there (live-verified T85: a disabled
    -- BUILD_IMPROVEMENT surfaced "Provides 0.5 Housing" — effect text, not
    -- the blocker), so the nested scan is commands-only.
    if forCommand then
        for _, v in pairs(results) do
            if type(v) == "table" and v ~= arr then
                for _, s in pairs(v) do
                    if type(s) == "string" and s ~= "" then
                        local c = cleanReason(s)
                        if c ~= "" and #out < 3 then table.insert(out, c) end
                    end
                end
            end
        end
    end
end

-- Build or spread charges, whichever the unit has; nil when unreadable.
local function chargesOf(unit)
    local ok, n = pcall(function()
        local build = unit:GetBuildCharges() or 0
        if build > 0 then return build end
        return unit:GetSpreadCharges() or 0
    end)
    if ok then return n end
    return nil
end

local function hasPromotion(unit, promotionIndex)
    for _, index in ipairs(unit:GetExperience():GetPromotions()) do
        if index == promotionIndex then return true end
    end
    return false
end

local function start()
    local unit, refusal = mcpOwnUnit(unitId)
    if unit == nil then return nil, refusal end

    if DENY_ACTIONS[actionId] then
        return nil, "ACTION_DENIED|" .. actionId .. " is owned by a dedicated command (move_unit, attack_unit, found_city, religion/trade/spy flows). Use the documented command instead."
    end
    -- Great Prophets don't use the generic activation — their path is the
    -- religion-founding flow (unit op + belief PlayerOperations), all handled
    -- by the found_religion command. Refuse with a pointer instead of letting
    -- the engine produce a confusing failure.
    local uEntry = GameInfo.Units[unit:GetType()]
    if actionId == "UNITCOMMAND_ACTIVATE_GREAT_PERSON"
        and uEntry ~= nil and uEntry.UnitType == "UNIT_GREAT_PROPHET" then
        return nil, "ACTION_DENIED|Great Prophets found religions instead of activating — use the found_religion command (the prophet must be on a completed Holy Site)."
    end

    local row = GameInfo.UnitCommands[actionId]
    local isCommand = row ~= nil
    if row == nil then row = GameInfo.UnitOperations[actionId] end
    if row == nil then
        return nil, "ACTION_NOT_FOUND|" .. actionId .. " is not a UnitCommand or UnitOperation. Use an action id from this unit's unit_action list in get_full_game_state."
    end
    local h = row.Hash
    local isSpyOp = (not isCommand) and (string.find(actionId, "^UNITOPERATION_SPY_") ~= nil)

    -- Parameter table (always non-nil; {{}} when empty — see header)
    local params = {{}}
    local nReal = 0
    local before = {
        x = unit:GetX(), y = unit:GetY(), moves = unit:GetMovesRemaining(), charges = chargesOf(unit),
    }

    if __HAS_PLOT__ then
        if isSpyOp then
            params[UnitOperationTypes.PARAM_X0] = __P_X__
            params[UnitOperationTypes.PARAM_Y0] = __P_Y__
        elseif isCommand then
            params[UnitCommandTypes.PARAM_X] = __P_X__
            params[UnitCommandTypes.PARAM_Y] = __P_Y__
        else
            params[UnitOperationTypes.PARAM_X] = __P_X__
            params[UnitOperationTypes.PARAM_Y] = __P_Y__
        end
        nReal = nReal + 2
    end

    if __HAS_TARGET_UNIT__ then
        -- Direct lookup by the engine's (owner, id) pair.
        local target = mcpOwnUnit(__TARGET_UNIT_ID__)
        if target == nil then
            return nil, "TARGET_UNIT_NOT_FOUND|No owned unit with id __TARGET_UNIT_ID__"
        end
        params[UnitCommandTypes.PARAM_UNIT_PLAYER] = target:GetOwner()
        params[UnitCommandTypes.PARAM_UNIT_ID] = target:GetID()
        nReal = nReal + 2
    end

    if __HAS_IMPROVEMENT__ then
        -- Buildable only on the unit's own tile. The owning build_unit_action()
        -- guarantees improvement is never combined with plot coords or a target
        -- unit, so overwriting PARAM_X/PARAM_Y here cannot clobber another
        -- branch's values.
        local imp = GameInfo.Improvements[__IMPROVEMENT__]
        if imp == nil then
            return nil, "IMPROVEMENT_NOT_FOUND|" .. __IMPROVEMENT__ .. " is not in the Improvements database"
        end
        params[UnitOperationTypes.PARAM_X] = unit:GetX()
        params[UnitOperationTypes.PARAM_Y] = unit:GetY()
        params[UnitOperationTypes.PARAM_IMPROVEMENT_TYPE] = imp.Hash
        before.improvement = imp.Index
        nReal = nReal + 3
    end

    if __HAS_PROMOTION__ then
        local promo = GameInfo.UnitPromotions[__PROMOTION_TYPE__]
        if promo == nil then
            return nil, "PROMOTION_NOT_FOUND|" .. __PROMOTION_TYPE__ .. " is not in the UnitPromotions database"
        end
        params[UnitCommandTypes.PARAM_PROMOTION_TYPE] = promo.Index
        before.promotion = promo.Index
        nReal = nReal + 1
    end

    if __HAS_WMD__ then
        local wmdRow = GameInfo.WMDs[__WMD_TYPE__]
        if wmdRow == nil then
            return nil, "WMD_NOT_FOUND|" .. __WMD_TYPE__ .. " is not in the WMDs database"
        end
        params[UnitOperationTypes.PARAM_WMD_TYPE] = wmdRow.Index
        nReal = nReal + 1
    end

    if OWN_TILE_OPS[actionId] and nReal == 0 then
        params[UnitOperationTypes.PARAM_X] = unit:GetX()
        params[UnitOperationTypes.PARAM_Y] = unit:GetY()
        nReal = nReal + 2
    end

    -- BUILD_IMPROVEMENT is executed through its improvement= param (which also
    -- carries the own-tile plot coords); without it the request has no target
    -- improvement and would silently no-op in the engine.
    if (not isCommand) and h == UnitOperationTypes.BUILD_IMPROVEMENT and nReal == 0 then
        return nil, "MISSING_PARAM|UNITOPERATION_BUILD_IMPROVEMENT requires improvement=IMPROVEMENT_X (the types buildable on the unit's tile are shown in its Can build list)"
    end

    -- PROMOTE: validate the promotion is in the unit's takeable list (the engine
    -- accepts RequestCommand for promotions the unit cannot take and silently
    -- no-ops — same authoritative-membership gate the legacy promote builder and
    -- the UI's promotion popup use).
    if isCommand and h == UnitCommandTypes.PROMOTE then
        local allowed = false
        pcall(function()
            local bCan, tRes = UnitManager.CanStartCommand(unit, h, true, true)
            if bCan and tRes then
                local list = tRes[UnitCommandResults.PROMOTIONS]
                if list then
                    for _, pidx in pairs(list) do
                        if pidx == params[UnitCommandTypes.PARAM_PROMOTION_TYPE] then
                            allowed = true
                            break
                        end
                    end
                end
            end
        end)
        if not allowed then
            return nil, "CANNOT_PROMOTE|" .. __PROMOTION_TYPE__ .. " is not available to this unit now (insufficient XP, missing prereq, wrong class, or no moves). Available promotions are shown in the Units section of get_full_game_state."
        end
    end

    -- Strict validation with the same call shapes the UI uses
    local canStart, results
    if isCommand then
        if nReal > 0 then
            canStart, results = UnitManager.CanStartCommand(unit, h, params, true)
        else
            canStart, results = UnitManager.CanStartCommand(unit, h, false, true)
        end
    else
        if nReal > 0 then
            canStart, results = UnitManager.CanStartOperation(unit, h, nil, params, true)
        else
            canStart, results = UnitManager.CanStartOperation(unit, h, nil, false, OperationResultsTypes.NO_TARGETS)
        end
    end
    if not canStart then
        local reasons = {}
        pcall(function() collectReasons(results, reasons, isCommand) end)
        local rstr = ""
        if #reasons > 0 then rstr = "|" .. table.concat(reasons, "; ") end
        return nil, "CANNOT_START|" .. actionId .. " cannot be started now" .. rstr
    end

    if isCommand then
        UnitManager.RequestCommand(unit, h, params)
    else
        UnitManager.RequestOperation(unit, h, params)
    end
    return before
end

local function report(before)
    local unit = mcpOwnUnit(unitId)
    if before.improvement ~= nil
        and Map.GetPlot(before.x, before.y):GetImprovementType() ~= before.improvement then
        return nil, "NOT_BUILT|The game accepted the order, but there is no " .. __IMPROVEMENT__ .. " at ("
            .. before.x .. "," .. before.y .. "). Check the unit and the tile in the game state."
    end
    if before.promotion ~= nil and (unit == nil or not hasPromotion(unit, before.promotion)) then
        return nil, "NOT_PROMOTED|The game accepted the order, but the unit does not have " .. __PROMOTION_TYPE__ .. "."
    end

    local text = "ACTION|" .. actionId .. " done"
    if unit == nil then
        if actionId == "UNITCOMMAND_UPGRADE" then return text .. "|the upgraded unit has a new id" end
        return text .. "|the unit is no longer on the map"
    end
    local x, y = unit:GetX(), unit:GetY()
    if x ~= before.x or y ~= before.y then
        text = text .. "|from:" .. before.x .. "," .. before.y .. "|now_at:" .. x .. "," .. y
    elseif actionId == "UNITOPERATION_AUTOMATE_EXPLORE" then
        text = text .. "|at:" .. x .. "," .. y .. "|has not moved yet"
    end
    local charges = chargesOf(unit)
    if charges ~= before.charges and charges ~= nil then text = text .. "|charges_left:" .. charges end
    local moves = unit:GetMovesRemaining()
    if moves ~= before.moves then text = text .. string.format("|moves_left:%g", moves) end
    return text
end
