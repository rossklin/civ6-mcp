-- skip_remaining_units (InGame context): give every unit that needs orders
-- one, so none is left for the end-turn blocker. It is the command part of
-- command_start.lua, which explains start() and report().
--
-- A unit needs orders when the engine says it is ready to move
-- (unit:IsReadyToMove(), the test behind GetFirstReadyUnit, which the
-- native End Turn button uses in ActionPanel.lua). It is false for units
-- with a queued move or a standing order (auto-explore, alert, a trade
-- route), so those keep their orders (live-verified T85, see
-- docs/engine-and-project-notes.md). For each ready unit:
--   * a damaged combat unit heals, an undamaged one fortifies;
--   * anything else, or a unit that can do neither, skips its turn with
--     UNITOPERATION_SKIP_TURN, the operation behind the unit panel's
--     Skip Turn button.
-- The report names the units that are still ready afterwards: those for which
-- none of these can start, and those whose order the engine dropped.
--
-- An operation counts only when the strict check passes
-- (CanStartOperation with false as fourth argument). The loose check (true)
-- is the one UnitPanel.lua uses to decide whether to show a button: it only
-- fails when the unit could never do the operation, and a request for an
-- operation that passes it but cannot start is dropped without a word.

local me = Game.GetLocalPlayer()

local function opHash(name)
    local row = GameInfo.UnitOperations[name]
    return row and row.Hash
end

local function tryOp(unit, hash)
    if hash == nil then return false end
    local ok, started = pcall(function()
        if UnitManager.CanStartOperation(unit, hash, nil, false) then
            UnitManager.RequestOperation(unit, hash)
            return true
        end
        return false
    end)
    if not ok then
        print("MCP_TRACE|skip_remaining_units: operation failed for unit " .. unit:GetID() .. ": " .. tostring(started))
        return false
    end
    return started
end

-- The units that need orders, as a list.
local function readyUnits()
    local out = {}
    for _, unit in Players[me]:GetUnits():Members() do
        if unit:GetX() ~= -9999 and unit:IsReadyToMove() then table.insert(out, unit) end
    end
    return out
end

local function start()
    local healHash, skipHash = opHash("UNITOPERATION_HEAL"), opHash("UNITOPERATION_SKIP_TURN")
    local before = { fortified = 0, healed = 0, skipped = 0 }
    for _, unit in ipairs(readyUnits()) do
        local info = GameInfo.Units[unit:GetType()]
        local fights = info ~= nil and info.Combat > 0
        if fights and unit:GetDamage() > 0 and tryOp(unit, healHash) then
            before.healed = before.healed + 1
        elseif fights and tryOp(unit, UnitOperationTypes.FORTIFY) then
            before.fortified = before.fortified + 1
        elseif tryOp(unit, skipHash) then
            before.skipped = before.skipped + 1
        end
    end
    return before
end

local function report(before)
    local text = before.fortified .. " fortified, " .. before.healed .. " healing, " .. before.skipped .. " skipped"
    local left = {}
    for _, unit in ipairs(readyUnits()) do table.insert(left, tostring(unit:GetID())) end
    if #left > 0 then text = text .. "; still need orders (id): " .. table.concat(left, " ") end
    return text
end
