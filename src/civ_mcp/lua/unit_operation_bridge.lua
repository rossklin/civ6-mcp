-- Bridge that lets InGame scripts read a unit's standing operation
-- (GameCore context).
--
-- This file is a TEMPLATE loaded by build_unit_operation_bridge_lua() in
-- handoff.py. Tags substituted before the Lua is sent to the game:
--   __MCP_SENTINEL_TAG__  -> the response sentinel (see _helpers.SENTINEL)
--
-- unit:GetOperationType() exists only on the GameCore unit object, while
-- the units query (units.lua) has to run in InGame. ExposedMembers is one
-- table shared by both Lua states, and a function stored in it from here
-- runs in GameCore when InGame calls it (live-verified T32: called from
-- InGame it returned the heal, auto-explore and alert operations of three
-- units and -1 for two without one).
--
-- ExposedMembers.MCP_UnitOperation(playerId, unitId) returns
--   the OperationType string ("UNITOPERATION_HEAL", ...),
--   "" for a unit that is carrying out no operation,
--   nil plus a reason when the unit or the operation row is not found.
-- The function is lost when a save is loaded, so the install is repeated
-- by the handoff keeper. Installing again replaces the function.
--
-- Prints UNITOPBRIDGE|installed.
local opByHash = {}
for row in GameInfo.UnitOperations() do opByHash[row.Hash] = row.OperationType end

ExposedMembers.MCP_UnitOperation = function(playerId, unitId)
    local player = Players[playerId]
    if player == nil then return nil, "no player " .. tostring(playerId) end
    local unit = player:GetUnits():FindID(unitId)
    -- FindID resolves an id by its low bits, so compare the full id.
    if unit == nil or unit:GetID() ~= unitId then
        return nil, "no unit " .. tostring(unitId)
    end
    local op = unit:GetOperationType()
    if op == nil or op == -1 then return "" end
    local name = opByHash[op]
    if name == nil then return nil, "unknown operation hash " .. tostring(op) end
    return name
end
print("UNITOPBRIDGE|installed")
print("__MCP_SENTINEL_TAG__")
