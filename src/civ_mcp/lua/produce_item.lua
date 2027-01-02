-- set_city_production: replace a city's production with one item (InGame
-- context). It is the command part of command_start.lua, which explains
-- start() and report(). Placeholders set by cities.build_produce_item:
--   __CITY_ID__      city id
--   __ITEM_KIND__    UNIT, BUILDING, DISTRICT or PROJECT
--   __ITEM_TABLE__   the GameInfo table of that kind
--   __PARAM_KEY__    the CityOperationTypes parameter of that kind
--   __ITEM_NAME__    quoted type name, e.g. "UNIT_WARRIOR"
--   __TARGET_X__ / __TARGET_Y__   placement tile, or nil
-- A district or wonder needs a tile, unless the city has already placed it:
-- then it is continued (or repaired) where it stands.
--
-- The refusals:
--   CANNOT_PRODUCE   the item is not offered in this city at all
--   MISSING_COORDS   it needs a tile and none was given
--   ALREADY_PLACED   it stands on another tile than the given one
--   CANNOT_START     offered, but cannot start now; with the reasons the
--                    production tables show (production_check.lua), or those
--                    of the BUILD operation's own test with the given tile
--   SILENT_FAILURE   accepted, but not in the queue afterwards
-- Nothing is sent after a refusal: the request clears the city's queue even
-- when the engine then drops the item.
__LUA_PRODUCTION_CHECK__
__LUA_COMMAND_COMMON__

local ITEM_NAME = __ITEM_NAME__
local KIND = "__ITEM_KIND__"
local TX, TY = __TARGET_X__, __TARGET_Y__

-- Why an item is not offered at all. The engine gives no reasons for this, so
-- the common ones are looked up.
local function notOfferedReason(pCity, item)
    local reason = ""
    local ok, e = pcall(function()
        if KIND ~= "BUILDING" then return end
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
    end)
    if not ok then reason = " (diagnosis failed: " .. tostring(e) .. ")" end
    return reason
end

-- What may help when the BUILD operation refuses an item that passed the
-- start check: where it can go, or the pillaged district it may need.
local function refusedHint(pCity, placed, tiles)
    if placed then return " It is already placed at " .. mcpPlacedText(placed) .. "." end
    if TX ~= nil and tiles then
        return " Tried (" .. TX .. "," .. TY .. "). Tiles it can go on: " .. tiles .. ". Use place_map_tack to check another tile."
    end
    if KIND ~= "BUILDING" then return "" end
    local pillaged = {}
    for _, d in pCity:GetDistricts():Members() do
        if d:IsPillaged() then
            local dInfo = GameInfo.Districts[d:GetType()]
            if dInfo then table.insert(pillaged, dInfo.DistrictType) end
        end
    end
    if #pillaged > 0 then
        return " Prerequisite district is pillaged: " .. table.concat(pillaged, ",") .. ". Repair it first via set_city_production (item_type DISTRICT, without target_x/target_y)."
    end
    return " Hint: it may require a completed district or prerequisite building."
end

local function start()
    local pCity, refusal = mcpOwnCity(__CITY_ID__)
    if pCity == nil then return nil, refusal end
    local item = GameInfo.__ITEM_TABLE__[ITEM_NAME]
    if item == nil then return nil, "ITEM_NOT_FOUND|" .. ITEM_NAME end

    if not pCity:GetBuildQueue():CanProduce(item.Hash, true) then
        return nil, "CANNOT_PRODUCE|" .. ITEM_NAME .. " cannot be produced in this city" .. notOfferedReason(pCity, item)
    end

    local placed = mcpPlacedTiles(pCity, KIND, item)
    if placed then
        if TX ~= nil and #placed > 0 then
            local given = TX .. "," .. TY
            local found = false
            for _, tile in ipairs(placed) do
                if tile == given then found = true; break end
            end
            if not found then
                return nil, "ALREADY_PLACED|" .. ITEM_NAME .. " is already placed at " .. mcpPlacedText(placed) .. " and cannot be built at " .. given .. ". Leave out target_x/target_y to continue it there."
            end
        end
    elseif TX == nil then
        if KIND == "DISTRICT" then
            return nil, "MISSING_COORDS|" .. ITEM_NAME .. " is a district and requires target_x/target_y for placement. Use place_map_tack to compare tiles."
        elseif KIND == "BUILDING" and item.IsWonder then
            return nil, "MISSING_COORDS|" .. ITEM_NAME .. " is a wonder and requires target_x/target_y for placement. Use place_map_tack to check whether a tile is valid."
        end
    end

    local before = { hash = item.Hash, suffix = "" }
    if placed then before.suffix = "|continued at " .. mcpPlacedText(placed) end
    local blocked, note, checkErr, tiles = mcpProductionStartCheck(pCity, KIND, item)
    if blocked then return nil, "CANNOT_START|" .. ITEM_NAME .. " cannot start: " .. blocked end
    if note then return nil, "CANNOT_START|" .. ITEM_NAME .. " cannot start: " .. note .. ". Tiles: " .. tostring(tiles) end
    if checkErr then before.suffix = before.suffix .. "|WARNING: the start check failed (" .. checkErr .. ")" end

    local tParams = {}
    tParams[CityOperationTypes.__PARAM_KEY__] = item.Hash
    -- No tile for an item that is already placed (see mcpPlacedTiles).
    if not placed and TX ~= nil and TY ~= nil then
        tParams[CityOperationTypes.PARAM_X] = TX
        tParams[CityOperationTypes.PARAM_Y] = TY
    end
    local canStart, opResults = CityManager.CanStartOperation(pCity, CityOperationTypes.BUILD, tParams, true)
    if not canStart then
        local reasons = mcpFailureReasons(opResults)
        local text = ITEM_NAME .. " cannot start"
        if #reasons > 0 then text = text .. ": " .. table.concat(reasons, "; ") end
        if text:sub(-1) ~= "." then text = text .. "." end
        return nil, "CANNOT_START|" .. text .. refusedHint(pCity, placed, tiles)
    end
    -- Always EXCLUSIVE: set_city_production's contract is "replace the current
    -- build", not "queue alongside existing items". EXCLUSIVE clears the queue
    -- and writes one item, avoiding silent no-ops that hit REPLACE_AT when the
    -- queue is in a degenerate state.
    tParams[CityOperationTypes.PARAM_INSERT_MODE] = CityOperationTypes.VALUE_EXCLUSIVE
    CityManager.RequestOperation(pCity, CityOperationTypes.BUILD, tParams)
    return before
end

-- The type name of what a city produces, from the hash its queue gives.
local function producedType(hash)
    if hash == nil or hash == 0 then return "nothing" end
    local row = GameInfo.Units[hash]
    if row then return row.UnitType end
    row = GameInfo.Buildings[hash]
    if row then return row.BuildingType end
    row = GameInfo.Districts[hash]
    if row then return row.DistrictType end
    row = GameInfo.Projects[hash]
    if row then return row.ProjectType end
    return "an unknown item (" .. tostring(hash) .. ")"
end

local function report(before)
    local pCity, refusal = mcpOwnCity(__CITY_ID__)
    if pCity == nil then return nil, refusal end
    local queue = pCity:GetBuildQueue()
    local current = queue:GetCurrentProductionTypeHash()
    if current ~= before.hash then
        return nil, "SILENT_FAILURE|The game accepted " .. ITEM_NAME .. " but did not put it in the queue. The city now produces "
            .. producedType(current) .. ". The request clears the city's previous production, so if that is nothing, set another item."
    end
    return "PRODUCING|" .. ITEM_NAME .. "|" .. queue:GetTurnsLeft(before.hash) .. " turns" .. before.suffix
end
