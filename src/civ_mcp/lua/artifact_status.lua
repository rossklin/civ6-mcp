-- Has a choose_artifact request taken effect? (InGame context)
--
-- This file is a TEMPLATE loaded by build_artifact_status() in great_works.py.
--   __MCP_SENTINEL_TAG__  the response sentinel (see _helpers.SENTINEL)
--   LUA_GAME_TEXT         mcpCleanText / mcpLocText (see _helpers.lua_game_text)
--   LUA_GREAT_WORKS       the shared great work rules (great_works_common.lua)
--
-- Output:
--   PENDING|<unit id>|<artifact index>|<choices>   the dig that waits for its
--                                                  choice now; NONE without one
--   ARTIFACT|<id>|<text>                           each artifact in our slots
--   ERR:ARTIFACT_STATUS_FAILED|<reason>
__LUA_GAME_TEXT__
__LUA_GREAT_WORKS__
local function run()
    local dig = gwPendingDig()
    local lines = {}
    if dig == nil then
        table.insert(lines, "NONE")
    else
        table.insert(lines, "PENDING|" .. dig.unitId .. "|" .. dig.artifactIndex .. "|" .. gwDigOptions(dig))
    end
    for _, b in ipairs(gwAllBuildings()) do
        for _, s in ipairs(b.slots) do
            if s.work ~= nil and s.work.object == GW_ARTIFACT then
                table.insert(lines, "ARTIFACT|" .. s.work.index .. "|" .. gwDescribe(s.work)
                    .. " is in " .. b.label .. " slot " .. s.slot)
            end
        end
    end
    return lines
end

-- One print per line: a multi-line print reaches the caller as one string.
local ok, res = pcall(run)
if ok then
    for _, line in ipairs(res) do print(line) end
else
    print("ERR:ARTIFACT_STATUS_FAILED|" .. mcpCleanText(res))
end
print("__MCP_SENTINEL_TAG__")
