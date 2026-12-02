-- Suggested path for a unit to a tile (InGame context).
--
-- This file is a TEMPLATE loaded by build_pathing_estimate_query() in
-- units.py. Tags substituted before the Lua is sent to the game:
--   __MCP_SENTINEL_TAG__   -> the response sentinel (see _helpers.SENTINEL)
--   __MCP_UNIT_ID_TAG__    -> engine unit id (UnitManager.GetUnit key)
--   __MCP_TARGET_X_TAG__   -> destination tile X
--   __MCP_TARGET_Y_TAG__   -> destination tile Y
--
-- Emits "WAYPOINTS: (x,y);(x,y);..." or an ERR: line. The body runs in a
-- function so every early exit still reaches the sentinel print; without
-- the sentinel the caller waits for a socket timeout.
local function estimate()
    local me = Game.GetLocalPlayer()
    local unit = UnitManager.GetUnit(me, __MCP_UNIT_ID_TAG__)
    -- The engine resolves an id by its low bits only (GetUnit(me, 0) returns
    -- the unit whose real id is 589824), so the result's id must be checked.
    if unit == nil or unit:GetID() ~= __MCP_UNIT_ID_TAG__ then
        print("ERR:UNIT_NOT_FOUND|You have no unit with id __MCP_UNIT_ID_TAG__. Use the [id:N] value shown for the unit in the Units section of get_full_game_state.")
        return
    end

    local targetPlot = Map.GetPlot(__MCP_TARGET_X_TAG__, __MCP_TARGET_Y_TAG__)
    if not targetPlot then
        print("ERR:INVALID_TARGET Target (__MCP_TARGET_X_TAG__,__MCP_TARGET_Y_TAG__) is out of bounds")
        return
    end
    local path = UnitManager.GetMoveToPath(unit, targetPlot:GetIndex())
    if not path or #path == 0 then
        print("ERR:PATH_NOT_GENERATED engine failed to generate path to (__MCP_TARGET_X_TAG__,__MCP_TARGET_Y_TAG__)")
        return
    end
    -- Validate path reaches destination (GetMoveToPath returns garbage for unreachable targets)
    local lastPlot = Map.GetPlotByIndex(path[#path])
    if lastPlot:GetX() ~= __MCP_TARGET_X_TAG__ or lastPlot:GetY() ~= __MCP_TARGET_Y_TAG__ then
        print("ERR:PATH_NOT_FOUND Target (__MCP_TARGET_X_TAG__,__MCP_TARGET_Y_TAG__) is unreachable")
        return
    end

    local waypoints = {}
    for i, pIdx in ipairs(path) do
        local plot = Map.GetPlotByIndex(pIdx)
        waypoints[#waypoints + 1] = "(" .. plot:GetX() .. "," .. plot:GetY() .. ")"
    end
    print("WAYPOINTS: " .. table.concat(waypoints, ";"))
end

local ok, err = pcall(estimate)
if not ok then print("ERR:PATHING_FAILED|" .. tostring(err)) end
print("__MCP_SENTINEL_TAG__")
