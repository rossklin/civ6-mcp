-- Shared attack rules (InGame context).
--
-- This file is a SNIPPET, not a script: _helpers.lua_attack_rules() puts
-- the occupancyClass helper in front of it and the builders substitute the
-- result for the LUA_ATTACK_RULES placeholder of a template. It defines the
-- rules that units.lua (the attack targets of the Units section) and
-- attack_unit.lua (the attack command) must agree on, so that what is listed
-- is what can be attacked:
--
--   attackProfile(unit)            how the unit attacks
--   classifyAttackTile(me, x, y, attackerIsReligious)
--                                  what stands on a tile and which of it
--                                  the attacker engages
--   simulateAttack(unit, profile, x, y)
--                                  the engine's combat estimate
--
-- Pass the local player as an argument instead of reading it here: the
-- callers already hold it.

local function attackRulesTrace(msg)
    print("MCP_TRACE|attack_rules|" .. (tostring(msg):gsub("|", "/")))
end

-- How a unit attacks. Ranged and bombard strength and the range are the
-- unit's live values, the calls the unit panel uses (UnitPanel.lua
-- ReadUnitData), with the GameInfo base value when a call fails.
--   firesRanged  the unit attacks with RANGE_ATTACK. Siege units count: they
--                have Bombard and no RangedCombat in GameInfo.Units (a
--                Catapult is Combat 25, Bombard 35, Range 2).
--   combatType   the type to simulate with, by the rule of the UI's
--                range-attack preview (UnitPanel.lua GetCombatResults):
--                RANGED, or BOMBARD when the bombard strength is the higher
--                one. nil for every other attacker, so the engine picks
--                melee or theological combat.
local function attackProfile(unit)
    local entry = GameInfo.Units[unit:GetType()]
    local function live(method, base)
        local ok, v = pcall(function() return unit[method](unit) end)
        if ok and v ~= nil then return v end
        attackRulesTrace(method .. " failed for unit " .. tostring(unit:GetID()) .. ": " .. tostring(v))
        return base or 0
    end
    local p = {}
    p.entry = entry
    p.cs = entry and entry.Combat or 0
    p.rs = live("GetRangedCombat", entry and entry.RangedCombat)
    p.bs = live("GetBombardCombat", entry and entry.Bombard)
    p.range = live("GetRange", entry and entry.Range)
    p.isReligious = occupancyClass(entry) == "RELIGIOUS"
    p.isAir = entry ~= nil and entry.Domain == "DOMAIN_AIR"
    p.firesRanged = (p.rs > 0 or p.bs > 0) and not p.isReligious
    p.combatType = nil
    if p.firesRanged then
        p.combatType = CombatTypes.RANGED
        if p.bs > p.rs then p.combatType = CombatTypes.BOMBARD end
    end
    return p
end

-- One unit on a tile: {unit, owner, type, hp, max, class}. class is the
-- promotion class without its PROMOTION_CLASS_ prefix, "" when it has none.
local function attackUnitRecord(u)
    local info = GameInfo.Units[u:GetType()]
    local max = u:GetMaxDamage()
    local pc = info and info.PromotionClass or nil
    return {
        unit = u,
        owner = u:GetOwner(),
        type = info and info.UnitType or "UNKNOWN",
        hp = max - u:GetDamage(),
        max = max,
        class = pc and (tostring(pc):gsub("^PROMOTION_CLASS_", "")) or "",
    }
end

-- What stands on a tile, as far as player `me` can see, and what an attacker
-- engages there. Returns a table:
--
--   visible        false when the tile is off the map or not in view now;
--                  nothing else is filled in then. Only what is in view is a
--                  target: a tile in the fog, or a unit the player cannot
--                  see (PlayersVisibility:IsUnitVisible, the game's own test
--                  for showing a unit - a stealth unit fails it), tells
--                  nothing.
--   def, civ, sup, rel, trader
--                  the first HOSTILE unit of each kind (unit records, see
--                  attackUnitRecord): military defender, civilian, support
--                  unit, religious unit, trader. Occupancy rules allow one
--                  of each per tile.
--   sawForeign, sawRel
--                  the first foreign unit, and the first foreign religious
--                  unit, hostile or not - for explaining a refusal.
--   district       a hostile defensible district on the tile (city center,
--                  encampment - GameInfo HitPoints > 0): {type, owner, city,
--                  hp, max, wHP, wMax, gHP, gMax}. hp/max is the defense
--                  layer that takes the damage: the walls (w) when it has
--                  any, else the district's own HP (g).
--   districtOwner  the owner of a foreign defensible district, hostile or
--                  not.
--   kind, target   what the attacker engages:
--                    "district"     the district. It outranks the units on
--                                   its tile, which are not separately
--                                   targetable (civ is cleared: no capture
--                                   there either). target is nil.
--                    "military"     the military defender.
--                    "theological"  the religious unit (religious attacker).
--                    "support"      a support unit standing alone; an attack
--                                   on it kills it.
--                  kind is nil when there is nothing to fight. A civilian
--                  capture is left to the caller, since it depends on the
--                  attacker and the distance.
--
-- Hostile means: owned by a barbarian or free city (owner >= 62), or by a
-- player `me` is at war with, or a religious unit facing a religious
-- attacker (theological combat needs no war). A religious attacker engages
-- only a religious unit, never a district; military units cannot attack
-- religious units.
local function classifyAttackTile(me, tx, ty, aIsReligious)
    local t = { visible = false }
    local plot = Map.GetPlot(tx, ty)
    if plot == nil then return t end
    local vis = PlayersVisibility[me]
    if not vis:IsVisible(plot:GetIndex()) then return t end
    t.visible = true
    local diplo = Players[me]:GetDiplomacy()
    -- Every map layer: Map.GetUnitsAt only returns the default layer and so
    -- misses religious units and traders (live-verified T53). The list is
    -- empty for a tile with no units.
    local plotUnits = Units.GetUnitsInPlotLayerID(tx, ty, MapLayers.ANY)
    for _, other in ipairs(plotUnits or {}) do
        local otherOwner = other:GetOwner()
        if otherOwner ~= me and vis:IsUnitVisible(other) then
            local oInfo = GameInfo.Units[other:GetType()]
            local oClass = occupancyClass(oInfo)
            local rec = attackUnitRecord(other)
            t.sawForeign = t.sawForeign or rec
            if oClass == "RELIGIOUS" then t.sawRel = t.sawRel or rec end
            local isHostile = otherOwner >= 62
                or diplo:IsAtWarWith(otherOwner)
                or (aIsReligious and oClass == "RELIGIOUS")
            if isHostile then
                if oClass == "RELIGIOUS" then
                    t.rel = t.rel or rec
                elseif oInfo and oInfo.MakeTradeRoute then
                    -- A trader is not a capture target: its route is
                    -- plundered with UNITCOMMAND_PLUNDER_TRADE_ROUTE.
                    t.trader = t.trader or rec
                elseif oClass == "FORMATION_CLASS_CIVILIAN" then
                    t.civ = t.civ or rec
                elseif oClass == "FORMATION_CLASS_SUPPORT" then
                    -- Support units (siege tower, battering ram, ...) stack
                    -- with a military defender like civilians do; they are
                    -- never the defender while one is present.
                    t.sup = t.sup or rec
                else
                    t.def = t.def or rec
                end
            end
        end
    end
    if not aIsReligious then
        local okDist, errDist = pcall(function()
            local dIdx = plot:GetDistrictType()
            if dIdx == nil or dIdx < 0 then return end
            local dInfo = GameInfo.Districts[dIdx]
            if dInfo == nil or (dInfo.HitPoints or 0) <= 0 then return end
            local dOwner = plot:GetOwner()
            if dOwner == nil or dOwner < 0 or dOwner == me then return end
            t.districtOwner = dOwner
            if not (dOwner >= 62 or diplo:IsAtWarWith(dOwner)) then return end
            local dObj = CityManager.GetDistrictAt(tx, ty)
            if dObj == nil then
                attackRulesTrace("no district object at " .. tx .. "," .. ty .. " for " .. tostring(dInfo.DistrictType))
                return
            end
            local wMax = dObj:GetMaxDamage(DefenseTypes.DISTRICT_OUTER) or 0
            local wHP = wMax - (dObj:GetDamage(DefenseTypes.DISTRICT_OUTER) or 0)
            local gMax = dObj:GetMaxDamage(DefenseTypes.DISTRICT_GARRISON) or 0
            local gHP = gMax - (dObj:GetDamage(DefenseTypes.DISTRICT_GARRISON) or 0)
            local d = {
                type = dInfo.DistrictType, owner = dOwner, city = "",
                wHP = wHP, wMax = wMax, gHP = gHP, gMax = gMax,
                hp = gHP, max = gMax,
            }
            if wMax > 0 then d.hp, d.max = wHP, wMax end
            -- Owning city's name (nil-guarded: Locale.Lookup raises on nil),
            -- without the delimiters of the callers' reply formats.
            local okCity, errCity = pcall(function()
                local dCity = dObj:GetCity()
                local cName = dCity and dCity:GetName() or nil
                if cName ~= nil then
                    d.city = tostring(Locale.Lookup(cName)):gsub("[,;~|@:]", " ")
                end
            end)
            if not okCity then
                attackRulesTrace("city name lookup failed at " .. tx .. "," .. ty .. ": " .. tostring(errCity))
            end
            t.district = d
        end)
        if not okDist then
            attackRulesTrace("district lookup failed at " .. tx .. "," .. ty .. ": " .. tostring(errDist))
        end
    end
    if t.district ~= nil then
        t.kind = "district"
        t.civ = nil
    elseif t.def ~= nil and not aIsReligious then
        t.kind, t.target = "military", t.def
    elseif t.rel ~= nil and aIsReligious then
        t.kind, t.target = "theological", t.rel
    elseif t.sup ~= nil and not aIsReligious then
        t.kind, t.target = "support", t.sup
    end
    return t
end

-- The engine's combat estimate for `unit` attacking the tile:
-- CombatManager.SimulateAttackInto, the call behind the UI's combat preview
-- (authoritative for damage, modifiers and combat type). Returns nil when
-- the engine gives no result (busy or not a valid combat) or the call fails
-- (a trace line says why), else a table:
--   dd, da         estimated damage to the defender / to the attacker
--   combatType     the engine's CombatTypes value for the fight
--   isRanged       RANGED or BOMBARD: the attacker takes no damage back
--   isTheological  RELIGIOUS (theological combat)
--   attMods, defMods
--                  the preview's modifier texts for each side (terrain,
--                  flanking, promotions, defenses, ...), without markup tags
--                  and without the delimiters of the callers' reply formats
local ATTACK_PREVIEW_KEYS = {
    "PREVIEW_TEXT_TERRAIN", "PREVIEW_TEXT_ASSIST",
    "PREVIEW_TEXT_PROMOTION", "PREVIEW_TEXT_DEFENSES",
    "PREVIEW_TEXT_HEALTH", "PREVIEW_TEXT_OPPONENT",
    "PREVIEW_TEXT_MODIFIER", "PREVIEW_TEXT_RESOURCES",
    "PREVIEW_TEXT_INTERCEPTOR", "PREVIEW_TEXT_ANTI_AIR",
}
local function simulateAttack(unit, profile, tx, ty)
    local function modifierTexts(c)
        local out = {}
        if c == nil then return out end
        for _, pk in ipairs(ATTACK_PREVIEW_KEYS) do
            local arr = c[CombatResultParameters[pk]]
            if arr then
                for _, s in ipairs(arr) do
                    local txt = tostring(s)
                    -- An entry is finished text or a LOC key; when the
                    -- lookup fails the entry is kept as it is.
                    pcall(function() txt = tostring(Locale.Lookup(s)) end)
                    txt = txt:gsub("%b[]", "")
                             :gsub("[,;~|]", " ")
                             :gsub("%s+", " ")
                             :gsub("^%s", "")
                             :gsub("%s$", "")
                    if txt ~= "" then table.insert(out, txt) end
                end
            end
        end
        return out
    end
    local result = nil
    local ok, err = pcall(function()
        local sim = CombatManager.SimulateAttackInto(unit:GetComponentID(), profile.combatType, tx, ty)
        if sim == nil then return end
        local simAtt = sim[CombatResultParameters.ATTACKER]
        local simDef = sim[CombatResultParameters.DEFENDER]
        local ct = sim[CombatResultParameters.COMBAT_TYPE]
        result = {
            dd = simDef and simDef[CombatResultParameters.DAMAGE_TO] or 0,
            da = simAtt and simAtt[CombatResultParameters.DAMAGE_TO] or 0,
            combatType = ct,
            isRanged = (ct == CombatTypes.RANGED or ct == CombatTypes.BOMBARD),
            isTheological = (ct == CombatTypes.RELIGIOUS),
            attMods = modifierTexts(simAtt),
            defMods = modifierTexts(simDef),
        }
    end)
    if not ok then
        attackRulesTrace("SimulateAttackInto failed for unit " .. tostring(unit:GetID()) .. " at " .. tx .. "," .. ty .. ": " .. tostring(err))
    end
    return result
end
