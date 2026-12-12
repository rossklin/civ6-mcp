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
--   attackTargetToken(unit, profile, tile, x, y)
--                                  the target with its estimate, as the
--                                  token units.py parses
--
-- combat_estimate.lua (the get_combat_estimate tool) uses them too, for a
-- tile of the caller's choice.
--
-- The ranged strikes of our city centers and encampments follow the same
-- pattern: district_strikes.lua (the listing) and city_attack.lua (the
-- command) share the definitions at the end of this file:
--
--   strikeProfile()                how a district attacks
--   strikeAttackers(me)            our districts that can have a strike
--   strikeCanFire(attacker)        the engine's "can strike now"
--   strikeTargetPlots(attacker)    the tiles the engine accepts as targets
--   classifyStrikeTile(me, x, y)   what a strike engages on a tile
--
-- simulateAttack and attackTargetToken take a district as the attacker too:
-- they only need its GetComponentID() and GetID().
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

-- One unit on a tile: {unit, owner, type, hp, max, class, retreats}. class
-- is the promotion class without its PROMOTION_CLASS_ prefix, "" when it has
-- none. retreats is the GameInfo.Units CanRetreatWhenCaptured column: such a
-- civilian (every great person, the Archaeologist, some DLC units) is not
-- captured by a unit that moves onto it - it is sent back to the nearest
-- city of its owner. The mover takes the tile; the unit is "displaced".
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
        retreats = info ~= nil and info.CanRetreatWhenCaptured == true,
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
--                  attacker and the distance. So is the displacement of a
--                  civilian that retreats instead (civ.retreats).
--
-- Hostile means: owned by a barbarian or free city (owner >= 62), or by a
-- player `me` is at war with, or a religious unit facing a religious
-- attacker (theological combat needs no war). A religious attacker engages
-- only a religious unit, never a district; military units cannot attack
-- religious units.
--
-- With includePeaceful (the combat estimate, which orders nothing) every
-- foreign unit and defensible district counts, whoever owns it, so an
-- attack that would first need a war can be evaluated. The table then also
-- has targetOwner and targetHostile (false when attacking the chosen target
-- needs a war that is not declared).
local function classifyAttackTile(me, tx, ty, aIsReligious, includePeaceful)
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
            rec.hostile = isHostile
            if isHostile or includePeaceful then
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
            local dHostile = dOwner >= 62 or diplo:IsAtWarWith(dOwner)
            if not (dHostile or includePeaceful) then return end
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
                type = dInfo.DistrictType, owner = dOwner, hostile = dHostile, city = "",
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
    local chosen = t.target or (t.kind == "district" and t.district) or nil
    if chosen ~= nil then
        t.targetOwner, t.targetHostile = chosen.owner, chosen.hostile
    end
    return t
end

-- The engine's combat estimate for `unit` attacking the tile:
-- CombatManager.SimulateAttackInto, the call behind the UI's combat preview
-- (authoritative for damage, modifiers and combat type). `unit` is a unit,
-- or the district object of a city center or encampment with strikeProfile()
-- (the UI's city and district strike previews make the same call with the
-- district's component id: UnitPanel.lua InspectPlot). Returns nil when
-- the engine gives no result (busy or not a valid combat) or the call fails
-- (a trace line says why), else a table:
--   dd, da         estimated damage to the defender / to the attacker
--   wallDmg        estimated damage to a district's walls (the preview's
--                  DEFENSE_DAMAGE_TO, which UnitPanel.lua shows as the
--                  potential wall damage next to dd)
--   attStrength, defStrength
--                  each side's strength in this fight as the preview shows
--                  it: base strength plus the sum of its modifiers. nil when
--                  the engine gives none.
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
    local function strength(c)
        local base = c and c[CombatResultParameters.COMBAT_STRENGTH] or nil
        if base == nil then return nil end
        return base + (c[CombatResultParameters.STRENGTH_MODIFIER] or 0)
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
            wallDmg = simDef and simDef[CombatResultParameters.DEFENSE_DAMAGE_TO] or 0,
            attStrength = strength(simAtt),
            defStrength = strength(simDef),
            combatType = ct,
            isRanged = (ct == CombatTypes.RANGED or ct == CombatTypes.BOMBARD),
            isTheological = (ct == CombatTypes.RELIGIOUS),
            attMods = modifierTexts(simAtt),
            defMods = modifierTexts(simDef),
        }
    end)
    if not ok then
        attackRulesTrace("SimulateAttackInto failed for attacker " .. tostring(unit:GetID()) .. " at " .. tx .. "," .. ty .. ": " .. tostring(err))
    end
    return result
end

-- The combat target on a classified tile (classifyAttackTile) with the
-- engine's estimate for `unit`, as one token for units.py
-- (_parse_attack_target):
--
--   NAME@x,y~hp:N~dd:N~da:N~r:0|1[~kind:K][~max:N][~city:NAME][~wd:N]
--     [~captures:NAME|~displaces:NAME][~class:C][~as:N][~ds:N][~ma:a,b][~md:c,d]
--
--   NAME      the unit type, or the DISTRICT_ type of a district target
--   hp        the target's HP; for a district the defense layer that takes
--             the damage, with max its maximum and city the owning city
--   dd, da    estimated damage to the target / to the attacker
--   r         1 for ranged or bombard combat (no damage back)
--   kind      theological | district (a plain attack has none)
--   wd        estimated damage to a district's walls, when it has walls
--   captures  a civilian on the tile that a melee kill of its escort captures
--   displaces a civilian on the tile that retreats to its owner's nearest
--             city, instead of being captured, when a melee kill of its
--             escort takes the tile
--   class     the target's promotion class
--   as, ds    attacker's / defender's strength in this fight
--   ma, md    the modifier texts of the attacker / the defender
--
-- nil when there is nothing to fight on the tile, and for a religious
-- attacker whose fight the engine does not resolve as theological combat
-- (a religious unit that cannot start it, or no estimate). For any other
-- attacker a missing estimate gives a token with zeroed numbers.
local function attackTargetToken(unit, profile, tile, tx, ty)
    if tile.kind == nil then return nil end
    local isDistrict = tile.kind == "district"
    local name, hp, class
    if isDistrict then
        name, hp, class = tile.district.type, tile.district.hp, ""
    else
        name, hp, class = tile.target.type, tile.target.hp, tile.target.class
    end
    local sim = simulateAttack(unit, profile, tx, ty)
    if profile.isReligious and not (sim ~= nil and sim.isTheological) then return nil end
    local tok = name .. "@" .. tx .. "," .. ty .. "~hp:" .. hp
        .. "~dd:" .. (sim and sim.dd or 0)
        .. "~da:" .. (sim and sim.da or 0)
        .. "~r:" .. ((sim and sim.isRanged) and "1" or "0")
    if sim ~= nil and sim.isTheological then tok = tok .. "~kind:theological" end
    if isDistrict then
        tok = tok .. "~kind:district~max:" .. tile.district.max
        if tile.district.city ~= "" then tok = tok .. "~city:" .. tile.district.city end
        if sim ~= nil and tile.district.wMax > 0 then tok = tok .. "~wd:" .. sim.wallDmg end
    end
    -- Only a MELEE kill captures the civilian the defender escorts: a unit
    -- that fires never does. A civilian that retreats is displaced instead.
    if tile.civ ~= nil and profile.cs > 0 and not profile.firesRanged then
        tok = tok .. (tile.civ.retreats and "~displaces:" or "~captures:") .. tile.civ.type
    end
    if class ~= "" then tok = tok .. "~class:" .. class end
    if sim ~= nil then
        if sim.attStrength ~= nil then tok = tok .. "~as:" .. sim.attStrength end
        if sim.defStrength ~= nil then tok = tok .. "~ds:" .. sim.defStrength end
        if #sim.attMods > 0 then tok = tok .. "~ma:" .. table.concat(sim.attMods, ",") end
        if #sim.defMods > 0 then tok = tok .. "~md:" .. table.concat(sim.defMods, ",") end
    end
    return tok
end

-- ---------------------------------------------------------------------------
-- Ranged strikes of our own city centers and encampments
-- ---------------------------------------------------------------------------
-- Read from the game's files (WorldInput.lua CityRangeAttack and
-- DistrictRangeAttack, UnitPanel.lua InspectPlot, CityBannerManager.lua
-- CanRangeAttack):
--   * the command is CityCommandTypes.RANGE_ATTACK, given to the CITY for a
--     city center and to the DISTRICT for any other district;
--   * CityManager.CanStartCommand without a target says whether the strike
--     button is shown;
--   * CityManager.GetCommandTargets gives the tiles in reach (PLOTS) and
--     marks the ones that hold a target (MODIFIERS);
--   * the preview simulates with the district object as the attacker (the
--     city center district for a city) and no combat type.

-- The attack profile (see attackProfile) of a district that fires: no melee
-- strength, so no capture, and no combat type, as in the UI's city and
-- district strike previews.
local function strikeProfile()
    return {
        entry = nil, cs = 0, rs = 0, bs = 0, range = 0,
        isReligious = false, isAir = false, firesRanged = true,
        combatType = nil,
    }
end

-- Our districts that can have a ranged strike: the defensible ones (city
-- center, encampment and its replacements - GameInfo HitPoints > 0), built
-- or not. Whether one can fire now is strikeCanFire. Each entry:
--   district      the district object (the attacker of the simulation)
--   cmd           the object the command goes to: the city for a city
--                 center, else the district
--   city, cityId, cityName
--                 the owning city; the name without the delimiters of the
--                 callers' reply formats
--   type          the DISTRICT_ type
--   isCityCenter
--   x, y          the district's tile
local function strikeAttackers(me)
    local out = {}
    local pDistricts = Players[me]:GetDistricts()
    for _, city in Players[me]:GetCities():Members() do
        local cityName = "?"
        local nameKey = city:GetName()
        -- Locale.Lookup raises on nil
        if nameKey ~= nil then
            cityName = tostring(Locale.Lookup(nameKey)):gsub("[,;~|@:]", " ")
        end
        local ok, err = pcall(function()
            for _, d in city:GetDistricts():Members() do
                local dInfo = GameInfo.Districts[d:GetType()]
                if dInfo ~= nil and (dInfo.HitPoints or 0) > 0 then
                    -- The player's own district list is where the UI takes
                    -- the attacking district from (GetDistrictFromCity).
                    local obj = pDistricts:FindID(d:GetID()) or d
                    local isCC = dInfo.CityCenter == true
                    table.insert(out, {
                        district = obj,
                        cmd = isCC and city or obj,
                        city = city, cityId = city:GetID(), cityName = cityName,
                        type = dInfo.DistrictType, isCityCenter = isCC,
                        x = obj:GetX(), y = obj:GetY(),
                    })
                end
            end
        end)
        if not ok then
            attackRulesTrace("district list failed for city " .. cityName .. ": " .. tostring(err))
        end
    end
    return out
end

-- Whether the engine lets the attacker (a strikeAttackers entry) strike now:
-- the check behind the strike button on the city banner. False for a
-- district without a strike, one that has fired this turn and one with no
-- target in reach.
local function strikeCanFire(a)
    local can = false
    local ok, err = pcall(function()
        can = CityManager.CanStartCommand(a.cmd, CityCommandTypes.RANGE_ATTACK) == true
    end)
    if not ok then
        attackRulesTrace("strike CanStartCommand failed for " .. a.cityName .. " " .. a.type .. ": " .. tostring(err))
    end
    return can
end

-- The tiles the engine accepts as strike targets for the attacker, as a
-- list of plot indices and a set {[plotIndex] = true}. Range, line of sight
-- and "already fired" are the engine's: a tile it does not mark is no
-- target.
local function strikeTargetPlots(a)
    local list, set = {}, {}
    local ok, err = pcall(function()
        local res = CityManager.GetCommandTargets(a.cmd, CityCommandTypes.RANGE_ATTACK, {})
        if res == nil then return end
        local plots = res[CityCommandResults.PLOTS]
        if plots == nil then return end
        local mods = res[CityCommandResults.MODIFIERS]
        if mods == nil then
            -- Not expected (the UI reads it unguarded). Every tile in reach
            -- is then a candidate; classifyStrikeTile still filters them.
            attackRulesTrace("strike targets of " .. a.cityName .. " " .. a.type .. " came without MODIFIERS")
        end
        for i, plotId in ipairs(plots) do
            if (mods == nil or mods[i] == CityCommandResults.MODIFIER_IS_TARGET) and not set[plotId] then
                set[plotId] = true
                table.insert(list, plotId)
            end
        end
    end)
    if not ok then
        attackRulesTrace("strike GetCommandTargets failed for " .. a.cityName .. " " .. a.type .. ": " .. tostring(err))
    end
    return list, set
end

-- What a district strike engages on a tile: only a hostile military unit in
-- view (classifyAttackTile's `def`). Never a district, so neither a unit
-- standing in one; never a civilian, support unit, religious unit or
-- trader. Returns two values:
--   the tile as attackTargetToken takes it (kind "military"), or nil when
--     there is nothing a strike can hit;
--   the full classification (classifyAttackTile), for explaining a refusal.
local function classifyStrikeTile(me, tx, ty)
    local tile = classifyAttackTile(me, tx, ty, false)
    if not tile.visible or tile.district ~= nil or tile.def == nil then
        return nil, tile
    end
    return { visible = true, kind = "military", target = tile.def }, tile
end
