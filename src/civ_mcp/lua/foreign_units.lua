-- Foreign units currently in view (InGame context), as ready-to-show text.
--
-- This file is a TEMPLATE loaded by build_foreign_units_query() in units.py.
-- Tags substituted before the Lua is sent to the game:
--   __MCP_SENTINEL_TAG__  -> the response sentinel (see _helpers.SENTINEL)
--
-- Lists every unit of another player that the local player can see right
-- now: military, civilian, religious and support units, of major civs,
-- city-states, free cities and barbarians. Visibility is the game's own
-- test for showing a unit (MapSearchPanel.lua, WorldInput.lua): the tile is
-- currently visible AND PlayersVisibility:IsUnitVisible(unit), so stealth
-- units we cannot see are left out.
--
-- Output: one header line per owner with the relation to us, then one line
-- per unit, nearest to our cities first:
--   Rome (P3) - AT WAR
--     UNIT_SWORDSMAN at (12,8) HP 80/100 CS:35 promotions:1 - 3 tiles from Coba
-- or the single line "No foreign units in view."
-- A failed lookup prints a WARN: line instead of being skipped silently.

local me = Game.GetLocalPlayer()
local vis = PlayersVisibility[me]
local pDiplo = Players[me]:GetDiplomacy()

local myCities = {}
for _, c in Players[me]:GetCities():Members() do
    table.insert(myCities, {name = Locale.Lookup(c:GetName()), x = c:GetX(), y = c:GetY()})
end

local function nearestCity(x, y)
    local bestName, bestDist = nil, nil
    for _, c in ipairs(myCities) do
        local d = Map.GetPlotDistance(c.x, c.y, x, y)
        if bestDist == nil or d < bestDist then bestName, bestDist = c.name, d end
    end
    return bestName, bestDist
end

local function unitVisible(u)
    local x, y = u:GetX(), u:GetY()
    if x == -9999 then return false end
    local plot = Map.GetPlot(x, y)
    if plot == nil or not vis:IsVisible(plot:GetIndex()) then return false end
    return vis:IsUnitVisible(u)
end

local function ownerHeader(pid)
    local p = Players[pid]
    local name = "player " .. pid
    local cfg = PlayerConfigurations[pid]
    if cfg then
        local raw = cfg:GetCivilizationShortDescription()
        if raw ~= nil and raw ~= "" then name = Locale.Lookup(raw) end
    end
    local relation
    if p:IsBarbarian() then
        name = "Barbarians"
        relation = "always hostile"
    elseif p:IsMajor() then
        relation = pDiplo:IsAtWarWith(pid) and "AT WAR" or "at peace"
    else
        -- City-states and free cities
        local kind = "city-state"
        local okFree, isFree = pcall(function() return p:IsFreeCities() end)
        if okFree and isFree then kind = "free cities" end
        relation = kind .. ", " .. (pDiplo:IsAtWarWith(pid) and "AT WAR" or "at peace")
    end
    return name .. " (P" .. pid .. ") - " .. relation
end

local total = 0
for pid = 0, 63 do
    local p = Players[pid]
    if pid ~= me and p and p:IsAlive() then
        local ok, err = pcall(function()
            local rows = {}
            local pUnits = p:GetUnits()
            if pUnits == nil then return end
            for _, u in pUnits:Members() do
                if unitVisible(u) then
                    local info = GameInfo.Units[u:GetType()]
                    local x, y = u:GetX(), u:GetY()
                    local line = "  " .. (info and info.UnitType or "UNKNOWN") .. " at (" .. x .. "," .. y .. ")"
                    line = line .. " HP " .. (u:GetMaxDamage() - u:GetDamage()) .. "/" .. u:GetMaxDamage()
                    local cs = info and info.Combat or 0
                    local rs = info and info.RangedCombat or 0
                    local rel = info and info.ReligiousStrength or 0
                    -- A ranged attack uses the bombard strength when it is
                    -- the higher one (siege units have Bombard and no
                    -- RangedCombat), so that is shown in place of RS - the
                    -- rule of attack_rules.lua, here on the GameInfo values.
                    local bs = info and info.Bombard or 0
                    local fireLabel = " RS:"
                    if bs > rs then
                        rs = bs
                        fireLabel = " bombard:"
                    end
                    if cs > 0 then line = line .. " CS:" .. cs end
                    if rs > 0 then
                        -- Range as the unit panel shows it for a target
                        -- (UnitPanel.lua: pkDefender:GetRange()), else the
                        -- GameInfo base value.
                        local range = info.Range or 0
                        local okRng, liveRng = pcall(function() return u:GetRange() end)
                        if okRng and liveRng ~= nil then
                            range = liveRng
                        elseif not okRng then
                            print("WARN: could not read the range of a unit of player " .. pid .. ": " .. tostring(liveRng))
                        end
                        line = line .. fireLabel .. rs .. " range:" .. range
                    end
                    if rel > 0 then line = line .. " religious:" .. rel end
                    if cs <= 0 and rs <= 0 and rel <= 0 then line = line .. " (no combat strength)" end
                    -- Promotion class of a fighting unit: decides whether a
                    -- "vs melee units" style bonus applies against it.
                    if (cs > 0 or rs > 0) and info.PromotionClass ~= nil then
                        line = line .. " class:" .. tostring(info.PromotionClass):gsub("^PROMOTION_CLASS_", "")
                    end
                    -- Fortified, as the game draws the unit's flag
                    -- (UnitFlagManager.lua UpdateFlagType).
                    local okFort, fortTurns = pcall(function() return u:GetFortifyTurns() end)
                    if okFort then
                        if fortTurns ~= nil and fortTurns > 0 then line = line .. " fortified" end
                    else
                        print("WARN: could not read the fortify state of a unit of player " .. pid .. ": " .. tostring(fortTurns))
                    end
                    -- Number of promotions: all the game shows for a foreign
                    -- unit (the number on its flag, UnitFlagManager.lua
                    -- UpdatePromotions). Which promotions is not shown.
                    local okPromo, errPromo = pcall(function()
                        local exp = u:GetExperience()
                        if exp == nil then return end
                        local n = #exp:GetPromotions()
                        if n > 0 then line = line .. " promotions:" .. n end
                    end)
                    if not okPromo then
                        print("WARN: could not read promotions of a unit of player " .. pid .. ": " .. tostring(errPromo))
                    end
                    local cName, cDist = nearestCity(x, y)
                    if cName then
                        line = line .. " - " .. cDist .. " tiles from " .. cName
                    end
                    table.insert(rows, {dist = cDist or 0, text = line})
                end
            end
            if #rows > 0 then
                table.sort(rows, function(a, b) return a.dist < b.dist end)
                print(ownerHeader(pid))
                for _, r in ipairs(rows) do print(r.text) end
                total = total + #rows
            end
        end)
        if not ok then
            print("WARN: could not list units of player " .. pid .. ": " .. tostring(err))
        end
    end
end
if total == 0 then print("No foreign units in view.") end
print("__MCP_SENTINEL_TAG__")
