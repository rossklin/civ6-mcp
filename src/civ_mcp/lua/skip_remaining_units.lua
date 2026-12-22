-- skip_remaining_units (InGame context): give every unit that needs orders
-- one, so none is left for the end-turn blocker.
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
-- A unit for which none of these can start is reported, not dropped.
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
local healHash = opHash("UNITOPERATION_HEAL")
local skipHash = opHash("UNITOPERATION_SKIP_TURN")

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
        print("WARN:operation failed for unit " .. unit:GetID() .. ": " .. tostring(started))
        return false
    end
    return started
end

local fortified, healed, skipped = 0, 0, 0
local failed = {}

for _, unit in Players[me]:GetUnits():Members() do
    if unit:GetX() ~= -9999 and unit:IsReadyToMove() then
        local info = GameInfo.Units[unit:GetType()]
        local done = false
        if info and info.Combat > 0 then
            if unit:GetDamage() > 0 and tryOp(unit, healHash) then
                healed = healed + 1
                done = true
            elseif tryOp(unit, UnitOperationTypes.FORTIFY) then
                fortified = fortified + 1
                done = true
            end
        end
        if not done then
            if tryOp(unit, skipHash) then
                skipped = skipped + 1
            else
                table.insert(failed, tostring(unit:GetID()))
            end
        end
    end
end

local msg = fortified .. " fortified, " .. healed .. " healing, " .. skipped .. " skipped"
if #failed > 0 then
    msg = msg .. "; could not skip (id): " .. table.concat(failed, " ")
end
print("OK:" .. msg)
print("__MCP_SENTINEL_TAG__")
