-- Fire the ranged strike of a city center or encampment (InGame context).
--
-- This file is a TEMPLATE loaded by build_city_attack() in cities.py. Tags
-- substituted before the Lua is sent to the game:
--   __MCP_SENTINEL_TAG__    -> the response sentinel (see _helpers.SENTINEL)
--   LUA_ATTACK_RULES tag    -> the shared attack rules (attack_rules.lua with
--                           the occupancyClass helper, see
--                           _helpers.lua_attack_rules). Not spelled with its
--                           double underscores here: the multi-line snippet
--                           would be substituted into this comment and
--                           break the script.
--   __CITY_ID__             -> id of the city that owns the firing district
--   __DISTRICT_X__, __DISTRICT_Y__
--                           -> tile of the firing district, or nil and nil
--                           for the city center
--   __TARGET_X__, __TARGET_Y__
--                           -> target tile
--   __PRESENT_TARGETS__     -> what really stands on the target tile, read
--                           from GameCore just before: a set of "owner:unit
--                           id" keys (see targetGoneError in
--                           attack_rules.lua)
--
-- The command side of district_strikes.lua (the "City and District Strikes"
-- section of the game state), on the same shared rules, so that what is
-- listed there is what this accepts:
--
--   * the firing district is one of strikeAttackers: the city center, or
--     the defensible district of the city on the given tile;
--   * the target is a hostile military unit in view (classifyStrikeTile);
--     districts, civilians, support and religious units and traders are
--     refused with the reason;
--   * the tile must be one the engine marks as a target (strikeTargetPlots:
--     range, line of sight, already fired), and the engine's
--     CanStartCommand with the target must agree.
--
-- The command goes to the city for a city center and to the district
-- otherwise, as in the UI (WorldInput.lua CityRangeAttack and
-- DistrictRangeAttack).
--
-- Prints OK:CITY_RANGE_ATTACK|<attacker> -> <unit type>@x,y[|est_damage:N]
-- or one ERR: line. No HP is printed: right after another attack InGame
-- still shows the old one, so game_state.city_attack reads it from GameCore,
-- as attack_unit does. The body runs in a function so every early exit still
-- reaches the sentinel print.

__LUA_ATTACK_RULES__

local function tileList(plotIds)
    local out = {}
    for _, plotId in ipairs(plotIds) do
        local p = Map.GetPlotByIndex(plotId)
        if p ~= nil then table.insert(out, "(" .. p:GetX() .. "," .. p:GetY() .. ")") end
    end
    return table.concat(out, " ")
end

local function strike()
    local me = Game.GetLocalPlayer()
    local cityId = __CITY_ID__
    local dx, dy = __DISTRICT_X__, __DISTRICT_Y__
    local tx, ty = __TARGET_X__, __TARGET_Y__
    local where = "(" .. tx .. "," .. ty .. ")"

    local pCity = CityManager.GetCity(me, cityId)
    if pCity == nil or pCity:GetID() ~= cityId then
        print("ERR:CITY_NOT_FOUND|You have no city with id " .. cityId .. ".")
        return
    end

    -- The firing district, from the shared list of districts that can have
    -- a strike.
    local attacker = nil
    local cityDistricts = {}
    for _, a in ipairs(strikeAttackers(me)) do
        if a.cityId == cityId then
            table.insert(cityDistricts, a.type .. " at (" .. a.x .. "," .. a.y .. ")")
            if dx == nil then
                if a.isCityCenter then attacker = a end
            elseif a.x == dx and a.y == dy then
                attacker = a
            end
        end
    end
    if attacker == nil then
        if dx == nil then
            print("ERR:NO_CITY_CENTER|No city center district was found for city " .. cityId .. ".")
        else
            print("ERR:NO_STRIKE_DISTRICT|City " .. cityId .. " has no city center or encampment at (" .. dx .. "," .. dy .. "). Its districts that can have a ranged strike: " .. table.concat(cityDistricts, ", ") .. ". Leave district_x and district_y out to fire from the city center.")
        end
        return
    end
    local label = attacker.cityName
    if not attacker.isCityCenter then label = label .. " " .. attacker.type end
    local ax, ay = attacker.x, attacker.y
    local dist = Map.GetPlotDistance(ax, ay, tx, ty)

    -- What a strike engages on the tile (shared rules).
    local target, tile = classifyStrikeTile(me, tx, ty)
    if not tile.visible then
        print("ERR:NOT_VISIBLE|" .. where .. " is not in view (or not on the map), so nothing there can be targeted.")
        return
    end
    if target == nil then
        if tile.district ~= nil then
            print("ERR:DISTRICT_TARGET|" .. where .. " holds a " .. tile.district.type .. ". City and district strikes hit only military units, never a district or a unit standing in one.")
        elseif tile.civ ~= nil or tile.sup ~= nil or tile.rel ~= nil or tile.trader ~= nil then
            local other = tile.civ or tile.sup or tile.rel or tile.trader
            print("ERR:NOT_MILITARY|" .. other.type .. " at " .. where .. " is not a military unit. City and district strikes hit only military units.")
        elseif tile.sawForeign ~= nil then
            print("ERR:NOT_AT_WAR|" .. tile.sawForeign.type .. " at " .. where .. " belongs to a player you are not at war with.")
        else
            print("ERR:NO_ENEMY|No hostile military unit is in view at " .. where .. ".")
        end
        return
    end

    local goneError = targetGoneError(__PRESENT_TARGETS__, target.target.type, target.target.owner, target.target.unit:GetID(), tx, ty)
    if goneError ~= nil then
        print(goneError)
        return
    end

    -- The engine's targets: range, line of sight and "already fired".
    local targetList, targetSet = strikeTargetPlots(attacker)
    local targetPlot = Map.GetPlot(tx, ty)
    if not targetSet[targetPlot:GetIndex()] then
        if #targetList > 0 then
            print("ERR:NOT_A_TARGET|The game does not accept " .. where .. " as a target for " .. label .. " at (" .. ax .. "," .. ay .. "), distance " .. dist .. ": it is out of range or there is no line of sight. Its target tiles right now: " .. tileList(targetList) .. ".")
            return
        end
        -- No target at all. Without walls there is no strike; otherwise
        -- the game does not say which of the remaining causes it is.
        local wallMax = 0
        local okW, errW = pcall(function()
            wallMax = attacker.district:GetMaxDamage(DefenseTypes.DISTRICT_OUTER) or 0
        end)
        if not okW then attackRulesTrace("wall lookup failed for " .. label .. ": " .. tostring(errW)) end
        if wallMax <= 0 then
            print("ERR:NO_WALLS|" .. label .. " has no walls, and a ranged strike needs them. A city center gets them from Ancient Walls.")
        else
            print("ERR:NO_TARGETS|" .. label .. " at (" .. ax .. "," .. ay .. ") has no strike target right now: it has already fired this turn, or " .. where .. " (distance " .. dist .. ") is out of range or out of line of sight.")
        end
        return
    end

    -- The target params as the UI builds them (UnitOperationTypes keys,
    -- WorldInput.lua). The builder this replaces used the CityCommandTypes
    -- keys; both are set in case the two differ.
    local params = {}
    params[UnitOperationTypes.PARAM_X] = tx
    params[UnitOperationTypes.PARAM_Y] = ty
    if CityCommandTypes.PARAM_X ~= nil and CityCommandTypes.PARAM_Y ~= nil then
        params[CityCommandTypes.PARAM_X] = tx
        params[CityCommandTypes.PARAM_Y] = ty
    end
    if not CityManager.CanStartCommand(attacker.cmd, CityCommandTypes.RANGE_ATTACK, params) then
        print("ERR:CANNOT_ATTACK|The game refuses the strike of " .. label .. " on " .. target.target.type .. " at " .. where .. " and gives no reason.")
        return
    end

    -- The estimate the listing showed, taken before the order.
    local sim = simulateAttack(attacker.district, strikeProfile(), tx, ty)
    CityManager.RequestCommand(attacker.cmd, CityCommandTypes.RANGE_ATTACK, params)
    local line = "OK:CITY_RANGE_ATTACK|" .. label .. " -> " .. target.target.type .. "@" .. tx .. "," .. ty
    if sim ~= nil then line = line .. "|est_damage:" .. sim.dd end
    print(line)
end

local ok, err = pcall(strike)
if not ok then print("ERR:CITY_ATTACK_FAILED|" .. (tostring(err):gsub("|", "/"))) end
print("__MCP_SENTINEL_TAG__")
