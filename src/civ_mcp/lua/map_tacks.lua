-- List the local player's map tacks, one text line each (InGame context).
--
-- This file is a TEMPLATE loaded by build_map_tacks_query() in
-- lua/map_tacks.py, which replaces three tokens in the code below: the
-- common-helpers token (with map_tack_common.lua), the focus token (with
-- nil, or an {x, y} pair to list only the tack on that tile and the tacks
-- adjacent to it) and the sentinel tag (with the response sentinel,
-- _helpers.SENTINEL).
__LUA_MAP_TACK_COMMON__

local focus = __MCP_TACK_FOCUS__

local subjects, subjErr = tackSubjects()
if subjects == nil then
    print("WARN: could not read the map tack bonuses: " .. tostring(subjErr))
    subjects = {}
end

local n = 0
for _, p in ipairs(tackPins()) do
    if focus == nil or Map.GetPlotDistance(p.x, p.y, focus[1], focus[2]) <= 1 then
        print(describeTack(p, subjects))
        n = n + 1
    end
end
if n == 0 then print("No map tacks.") end
print("__MCP_SENTINEL_TAG__")
