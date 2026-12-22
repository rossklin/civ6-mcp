-- ready_units (InGame context): the units that still need orders, for the
-- units end-turn blocker.
--
-- A unit needs orders when unit:IsReadyToMove() is true, the test
-- skip_remaining_units.lua uses (see the notes there). One finished line per
-- unit, "UNIT|<text>", in the form of the Units section.

__LUA_GAME_TEXT__

local me = Game.GetLocalPlayer()

local function fmtMoves(v)
    if v == math.floor(v) then return tostring(v) end
    return string.format("%.1f", v)
end

for _, unit in Players[me]:GetUnits():Members() do
    if unit:GetX() ~= -9999 and unit:IsReadyToMove() then
        local info = GameInfo.Units[unit:GetType()]
        local typeName = info and info.UnitType or "UNKNOWN"
        local name = info and mcpLocText(info.Name) or typeName
        print("UNIT|" .. name .. " (" .. typeName .. ") at (" .. unit:GetX() .. "," .. unit:GetY()
            .. ") moves " .. fmtMoves(unit:GetMovesRemaining()) .. "/" .. fmtMoves(unit:GetMaxMoves())
            .. " [id:" .. unit:GetID() .. "]")
    end
end
print("__MCP_SENTINEL_TAG__")
