-- set_city_production (InGame context): replace a city's production with one
-- item. Placeholders set by cities.build_produce_item:
--   __CITY_ID__      city id
--   __ITEM_KIND__    UNIT, BUILDING, DISTRICT or PROJECT
--   __ITEM_TABLE__   the GameInfo table of that kind
--   __PARAM_KEY__    the CityOperationTypes parameter of that kind
--   __ITEM_NAME__    quoted type name, e.g. "UNIT_WARRIOR"
--   __TARGET_X__ / __TARGET_Y__   placement tile, or nil
-- Prints one result line:
--   OK:PRODUCING|<item>|<n> turns
--   ERR:CANNOT_PRODUCE|...   the item is not offered in this city at all
--   ERR:CANNOT_START|...     offered, but cannot start now; with the reasons
--                            the production tables show (production_check.lua)
--   MAYBE:PRODUCING|<item>|canStart=false[|REASONS:...][|TILES:...][|PILLAGED:...]
--                            requested although the BUILD operation test
--                            failed for the given tile; the caller reads the
--                            queue back to see whether it took
__LUA_PRODUCTION_CHECK__

local ITEM_NAME = __ITEM_NAME__
local KIND = "__ITEM_KIND__"
local TX, TY = __TARGET_X__, __TARGET_Y__

local function produce()
    local me = Game.GetLocalPlayer()
    local pCity = CityManager.GetCity(me, __CITY_ID__)
    if pCity == nil then return "ERR:CITY_NOT_FOUND" end
    local item = GameInfo.__ITEM_TABLE__[ITEM_NAME]
    if item == nil then return "ERR:ITEM_NOT_FOUND|" .. ITEM_NAME end
    local bq = pCity:GetBuildQueue()

    if not bq:CanProduce(item.Hash, true) then
        -- Not offered at all (the exclusion test). The engine gives no
        -- reasons for this, so the common ones are looked up.
        local reason = ""
        local ok, e = pcall(function()
            if KIND == "BUILDING" then
                if item.PrereqDistrict then
                    local hasDistrict = false
                    for _, d in pCity:GetDistricts():Members() do
                        local dInfo = GameInfo.Districts[d:GetType()]
                        if dInfo and dInfo.DistrictType == item.PrereqDistrict then hasDistrict = true; break end
                    end
                    if not hasDistrict then reason = " (requires " .. item.PrereqDistrict .. " district)" end
                end
                if reason == "" and pCity:GetBuildings():HasBuilding(item.Index) then
                    reason = " (already built)"
                end
            end
        end)
        if not ok then reason = " (diagnosis failed: " .. tostring(e) .. ")" end
        return "ERR:CANNOT_PRODUCE|" .. ITEM_NAME .. " cannot be produced in this city" .. reason
    end

    if KIND == "BUILDING" and item.IsWonder and TX == nil then
        return "ERR:MISSING_COORDS|" .. ITEM_NAME .. " is a wonder and requires target_x/target_y for placement. Use place_map_tack to check whether a tile is valid."
    end

    local blocked, note, checkErr, tiles = mcpProductionStartCheck(pCity, KIND, item)
    if blocked then return "ERR:CANNOT_START|" .. ITEM_NAME .. " cannot start: " .. blocked end
    if note then return "ERR:CANNOT_START|" .. ITEM_NAME .. " cannot start: " .. note .. ". Tiles: " .. tostring(tiles) end
    local warning = ""
    if checkErr then warning = "|WARNING: the start check failed (" .. checkErr .. ")" end

    local tParams = {}
    tParams[CityOperationTypes.__PARAM_KEY__] = item.Hash
    if TX ~= nil and TY ~= nil then
        tParams[CityOperationTypes.PARAM_X] = TX
        tParams[CityOperationTypes.PARAM_Y] = TY
    end
    local canStart, opResults = CityManager.CanStartOperation(pCity, CityOperationTypes.BUILD, tParams, true)
    -- Always EXCLUSIVE: set_city_production's contract is "replace the current
    -- build", not "queue alongside existing items". EXCLUSIVE clears the queue
    -- and writes one item, avoiding silent no-ops that hit REPLACE_AT when the
    -- queue is in a degenerate state.
    tParams[CityOperationTypes.PARAM_INSERT_MODE] = CityOperationTypes.VALUE_EXCLUSIVE
    CityManager.RequestOperation(pCity, CityOperationTypes.BUILD, tParams)
    if canStart then
        return "OK:PRODUCING|" .. ITEM_NAME .. "|" .. bq:GetTurnsLeft(item.Hash) .. " turns" .. warning
    end

    local line = "MAYBE:PRODUCING|" .. ITEM_NAME .. "|canStart=false"
    local reasons = mcpFailureReasons(opResults)
    if #reasons > 0 then line = line .. "|REASONS:" .. table.concat(reasons, "; ") end
    if tiles then line = line .. "|TILES:" .. tiles end
    -- Pillaged districts, for an actionable error.
    local pillaged = {}
    for _, d in pCity:GetDistricts():Members() do
        if d:IsPillaged() then
            local dInfo = GameInfo.Districts[d:GetType()]
            if dInfo then table.insert(pillaged, dInfo.DistrictType) end
        end
    end
    if #pillaged > 0 then line = line .. "|PILLAGED:" .. table.concat(pillaged, ",") end
    return line
end

print(produce())
print("__MCP_SENTINEL_TAG__")
