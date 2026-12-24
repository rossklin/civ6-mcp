-- Find and cancel an attack order the unit could not carry out (InGame context).
--
-- This file is a TEMPLATE loaded by build_pending_attack_cancel() in units.py.
-- Tags substituted before the Lua is sent to the game:
--   __MCP_SENTINEL_TAG__ -> the response sentinel (see _helpers.SENTINEL)
--   __UNIT_ID__          -> engine unit id of the attacker (GetUnit key)
--   __TARGET_X__         -> target tile X
--   __TARGET_Y__         -> target tile Y
--
-- Sent by game_state.attack_unit after an attack that moves onto an adjacent
-- tile (melee, capture, displacement, theological) had no effect. The engine
-- accepts such an order from a unit with too few movement points to enter
-- the tile (CanStartOperation is true), does nothing and keeps the order
-- queued, so the unit would attack on a later turn (live-verified T126: a
-- Legion with 1 move left next to a unit on a forest tile that costs 2). An
-- order that was carried out leaves nothing queued.
--
-- Emits PENDING|none when the unit has no queued move to the target tile,
-- else PENDING|x,y|moves|max moves|terrain cost|river (1 or 0) and requests
-- UNITCOMMAND_CANCEL. The cancel lands after this script returns: send the
-- script again to verify it, the reply is then PENDING|none.
--
-- The engine has no call for what entering a tile costs a unit. The terrain
-- cost is the tile's own (plot:GetMovementCost), without the river crossing,
-- roads and the unit's abilities, so it must not be reported as the total.

local function run()
    local me = Game.GetLocalPlayer()
    local unit = UnitManager.GetUnit(me, __UNIT_ID__)
    -- The engine resolves an id by its low bits only, so the result's id
    -- must be checked.
    if unit == nil or unit:GetID() ~= __UNIT_ID__ then
        print("ERR:UNIT_NOT_FOUND|You have no unit with id __UNIT_ID__.")
        return
    end
    local target = Map.GetPlot(__TARGET_X__, __TARGET_Y__)
    if target == nil then
        print("ERR:INVALID_TARGET|(__TARGET_X__,__TARGET_Y__) is not on the map.")
        return
    end
    if UnitManager.GetQueuedDestination(unit) ~= target:GetIndex() then
        print("PENDING|none")
        return
    end
    local x, y = unit:GetX(), unit:GetY()
    local river = Map.GetPlot(x, y):IsRiverCrossingToPlot(target) and 1 or 0
    print("PENDING|" .. x .. "," .. y .. "|" .. unit:GetMovesRemaining() .. "|" .. unit:GetMaxMoves()
        .. "|" .. target:GetMovementCost() .. "|" .. river)
    UnitManager.RequestCommand(unit, UnitCommandTypes.CANCEL, {{}})
end

local ok, err = pcall(run)
if not ok then print("ERR:PENDING_ATTACK_FAILED|" .. tostring(err)) end
print("__MCP_SENTINEL_TAG__")
