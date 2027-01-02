-- purchase_item: buy a unit, building or district with gold or faith (InGame
-- context). It is the command part of command_start.lua, which explains
-- start() and report(). Placeholders set by cities.build_purchase_item:
--   __CITY_ID__      city id
--   __ITEM_KIND__    UNIT, BUILDING, DISTRICT or PROJECT
--   __ITEM_TABLE__   the GameInfo table of that kind
--   __PARAM_KEY__    the CityCommandTypes parameter of that kind
--   __ITEM_NAME__    quoted type name, e.g. "BUILDING_GRANARY"
--   __YIELD_TYPE__   quoted, "YIELD_GOLD" or "YIELD_FAITH"
__LUA_COMMAND_COMMON__

local me = Game.GetLocalPlayer()
local ITEM_NAME = __ITEM_NAME__
local KIND = "__ITEM_KIND__"
local YIELD_TYPE = __YIELD_TYPE__
local isFaith = YIELD_TYPE == "YIELD_FAITH"
local suffix = isFaith and "f" or "g"

-- The ids of our units of this type, as a set.
local function unitIds(unitIndex)
    local ids = {}
    for _, u in Players[me]:GetUnits():Members() do
        if u:GetType() == unitIndex and u:GetX() ~= -9999 then ids[u:GetID()] = true end
    end
    return ids
end

local function start()
    local pCity, refusal = mcpOwnCity(__CITY_ID__)
    if pCity == nil then return nil, refusal end
    local item = GameInfo.__ITEM_TABLE__[ITEM_NAME]
    if item == nil then return nil, "ITEM_NOT_FOUND|" .. ITEM_NAME end
    local yieldRow = GameInfo.Yields[YIELD_TYPE]
    if yieldRow == nil then return nil, "YIELD_NOT_FOUND|" .. YIELD_TYPE end

    local tParams = {}
    tParams[CityCommandTypes.__PARAM_KEY__] = item.Hash
    tParams[CityCommandTypes.PARAM_YIELD_TYPE] = yieldRow.Index
    if KIND == "UNIT" then
        tParams[CityCommandTypes.PARAM_MILITARY_FORMATION_TYPE] = MilitaryFormationTypes.STANDARD_MILITARY_FORMATION
        local existing = Map.GetUnitsAt(pCity:GetX(), pCity:GetY())
        if existing and existing:GetCount() > 0 then
            for u in existing:Units() do
                local uDef = GameInfo.Units[u:GetType()]
                if u:GetOwner() == me and uDef and uDef.FormationClass == item.FormationClass then
                    local uid = u:GetID()
                    return nil, "STACKING_CONFLICT|Cannot purchase " .. ITEM_NAME .. " — " .. uDef.UnitType .. " (unit_id=" .. uid .. ") is on the city tile. Move it with move_unit(unit_id=" .. uid .. ", target_x, target_y) first, then retry the purchase."
                end
            end
        end
    end

    local cost = pCity:GetGold():GetPurchaseCost(yieldRow.Index, item.Hash, MilitaryFormationTypes.STANDARD_MILITARY_FORMATION)
    local balance = mcpBalance(isFaith)
    local canBuy, results = CityManager.CanStartCommand(pCity, CityCommandTypes.PURCHASE, false, tParams, true)
    if not canBuy then
        local reasons = {}
        if results then
            for _, v in pairs(results) do
                if type(v) == "table" then
                    for _, msg in pairs(v) do
                        if type(msg) == "string" then table.insert(reasons, msg) end
                    end
                elseif type(v) == "string" then
                    table.insert(reasons, v)
                end
            end
        end
        if cost > balance then
            table.insert(reasons, 1, "costs " .. math.floor(cost) .. suffix .. " but you only have " .. math.floor(balance) .. suffix)
        end
        return nil, "CANNOT_PURCHASE|" .. (#reasons > 0 and table.concat(reasons, "; ") or "unknown")
    end

    local before = { index = item.Index, cost = cost, balance = balance }
    if KIND == "UNIT" then before.units = unitIds(item.Index) end
    CityManager.RequestCommand(pCity, CityCommandTypes.PURCHASE, tParams)
    return before
end

-- Whether the item is there now; nil for a kind that is not looked up.
local function isThere(before)
    if KIND == "UNIT" then
        for id in pairs(unitIds(before.index)) do
            if not before.units[id] then return true end
        end
        return false
    end
    local pCity = mcpOwnCity(__CITY_ID__)
    if KIND == "BUILDING" and pCity ~= nil then return pCity:GetBuildings():HasBuilding(before.index) end
    return nil
end

local function report(before)
    local balance = mcpBalance(isFaith)
    local there, paid = isThere(before), balance < before.balance
    if not there and not paid then
        return nil, "NOT_PURCHASED|The game accepted the order, but " .. ITEM_NAME .. " was not bought and nothing was paid."
    end
    local text = "PURCHASED|" .. ITEM_NAME .. "|cost=" .. math.floor(before.cost) .. suffix
        .. " (had " .. math.floor(before.balance) .. suffix .. ", now " .. math.floor(balance) .. suffix .. ")"
    if there == false then
        text = text .. "|WARNING: it was paid for, but the game does not show it. Check the game state."
    end
    return text
end
