-- Units snapshot (InGame context).
--
-- Lists every local-player unit with upgrade, builder-improvement, formation,
-- attack-target, and available-action info. Output is pipe-delimited for
-- parse_units_response (NOT narrated prose) because the structured UnitInfo
-- is consumed by the turn-snapshot functions in game_state.py. Per-unit
-- fields go on the UNITS| line; multi-value relations (FORMATION|, UACTION|)
-- are separate lines parsed in later passes.
--
-- Attack targets are classified by effective occupancy class (the shared
-- occupancyClass helper, injected from _helpers.py's _LUA_OCCUPANCY_CLASS
-- snippet) and gated by the engine's own CanStartOperation with the same
-- operation the UI's move chain would use (RANGE_ATTACK for ranged fire at
-- ANY distance in range, adjacent included - the UI's move path tries
-- RANGE_ATTACK first with no distance branch; the MOVE_TO attack-move
-- otherwise - there is no dedicated
-- theological operation, the engine resolves religious-vs-religious as
-- theological combat, needs no war, and only apostles/inquisitors may
-- initiate it). A hostile defensible district (city center, encampment -
-- GameInfo HitPoints > 0) within the same scan range is a target too, and
-- outranks the units on its tile: combat hits the district, its garrison is
-- not separately targetable (kind:district, with the defense layer's HP/max
-- and the owning city's name). A support unit is a target only when no
-- military defender shares its tile. Classification: military
-- targets carry an engine damage estimate (CombatManager.SimulateAttackInto -
-- the same call the UI combat preview uses, authoritative for damage,
-- modifiers, and combat type); an unescorted civilian adjacent to a
-- melee-capable attacker is a CAPTURE target (move onto the tile - civilians
-- are never valid ranged targets); religious targets appear only for
-- religious attackers (theological combat - the simulator reports
-- CombatTypes.RELIGIOUS; military units cannot attack religious units).

__LUA_OCCUPANCY_CLASS__
local id = Game.GetLocalPlayer()
-- Optional unit filter, set by build_units_query(only_unit_ids=...): nil for
-- every unit, else a set {[unitId] = true} and only those units are reported
-- (used to describe a unit an action just created). Formation lines only
-- pair units that pass the filter.
local ONLY_IDS = __ONLY_UNIT_IDS__
local tileUnits = {}
-- Localized game text made safe for the pipe-delimited reply: markup tags
-- ([ICON_..], [NEWLINE], ...) and the token delimiters are removed.
-- Locale.Lookup raises on nil, and a promotion row can lack a Description.
local function promoText(rawKey)
    if rawKey == nil then return "" end
    local t = tostring(Locale.Lookup(rawKey))
    t = t:gsub("%b[]", " "):gsub("[|;~]", " "):gsub("%s+", " "):gsub("^%s+", ""):gsub("%s+$", "")
    return t
end
-- "TYPE~Name~Description" for a GameInfo.UnitPromotions index, used for both
-- the promotions a unit has and the ones it can take. nil (with a trace
-- line) when the index has no row.
local function promoToken(pidx)
    local pinfo = GameInfo.UnitPromotions[pidx]
    if pinfo == nil then
        print("MCP_TRACE|units|no UnitPromotions row for " .. tostring(pidx))
        return nil
    end
    return pinfo.UnitPromotionType .. "~" .. promoText(pinfo.Name) .. "~" .. promoText(pinfo.Description)
end
-- Promotion class of a GameInfo.Units row without its PROMOTION_CLASS_
-- prefix ("MELEE", "ANTI_CAVALRY"), "" when the unit has none.
local function promoClass(info)
    local pc = info and info.PromotionClass or nil
    if pc == nil then return "" end
    return (tostring(pc):gsub("^PROMOTION_CLASS_", ""))
end
-- Name of a unit's activity ("SLEEP", "SENTRY", "HEAL", ...) from
-- UnitManager.GetActivityType, the call the unit list uses for its status
-- icons (UnitPanel.lua). "" for a value that matches no known constant.
local ACTIVITY_NAMES = {"AWAKE", "HOLD", "SLEEP", "HEAL", "SENTRY", "INTERCEPT", "OPERATION"}
local function activityName(u)
    local a = UnitManager.GetActivityType(u)
    for _, n in ipairs(ACTIVITY_NAMES) do
        if a == ActivityTypes["ACTIVITY_" .. n] then return n end
    end
    return ""
end
-- The operation a unit is carrying out (UNITOPERATION_HEAL,
-- UNITOPERATION_AUTOMATE_EXPLORE, UNITOPERATION_ALERT, ...), read in
-- GameCore through the bridge that unit_operation_bridge.lua installs in
-- ExposedMembers: only the GameCore unit object has GetOperationType.
-- Returns the OperationType, "NONE" for a unit without an operation, and
-- "?" when it could not be read (a trace line says why; a missing bridge
-- is reported once).
local opBridge = ExposedMembers and ExposedMembers.MCP_UnitOperation or nil
if opBridge == nil then
    print("MCP_TRACE|units|unit operation bridge is not installed; standing orders are not reported")
end
local function unitOperation(unitId)
    if opBridge == nil then return "?" end
    local ok, op, why = pcall(opBridge, id, unitId)
    if not ok or op == nil then
        print("MCP_TRACE|units|operation lookup failed for unit " .. unitId .. ": " .. tostring(ok and why or op):gsub("|", "/"))
        return "?"
    end
    if op == "" then return "NONE" end
    return op
end
for i, u in Players[id]:GetUnits():Members() do
    local x, y = u:GetX(), u:GetY()
    if x ~= -9999 and (ONLY_IDS == nil or ONLY_IDS[u:GetID()]) then
        local uid = u:GetID()
        local entry = GameInfo.Units[u:GetType()]
        local ut = entry and entry.UnitType or "UNKNOWN"
        local nm = Locale.Lookup(u:GetName())
        local cs = entry and entry.Combat or 0
        local rs = entry and entry.RangedCombat or 0
        -- Attack range as the unit panel shows it (UnitPanel.lua
        -- ReadUnitData: unit:GetRange()), so range bonuses count; the
        -- GameInfo base value when the call fails.
        local unitRange = entry and entry.Range or 0
        local okRng, liveRng = pcall(function() return u:GetRange() end)
        if okRng and liveRng ~= nil then
            unitRange = liveRng
        elseif not okRng then
            print("MCP_TRACE|units|GetRange failed for unit " .. uid .. ": " .. tostring(liveRng):gsub("|", "/"))
        end
        local charges = u:GetBuildCharges() or 0
        local gp = u:GetGreatPerson()
        if gp then
            local ok_gp, gp_charges = pcall(function() return gp:GetActionCharges() end)
            if ok_gp and gp_charges and gp_charges > 0 then charges = gp_charges end
            if charges == 0 then
                -- Cultural GPs (Writers/Artists/Musicians) return 0 from
                -- GetActionCharges(). Fall back to the individual definition.
                pcall(function()
                    local ind = GameInfo.GreatPersonIndividuals[gp:GetIndividual()]
                    if ind then charges = ind.ActionCharges or 0 end
                end)
            end
        end
        if charges == 0 then
            local ok_sp, sp = pcall(function() return u:GetSpreadCharges() end)
            if ok_sp and sp and sp > 0 then charges = sp end
        end
        local relName = ""
        local ok_r, rIdx = pcall(function() return u:GetReligionType() end)
        if ok_r and rIdx and rIdx >= 0 then
            local relRow = GameInfo.Religions[rIdx]
            if relRow then relName = relRow.ReligionType end
        end
        -- Attack-target scan (classified by occupancy class, see header).
        local targets = ""
        local aIsReligious = occupancyClass(entry) == "RELIGIOUS"
        if u:GetMovesRemaining() > 0 and (cs > 0 or rs > 0 or aIsReligious) then
            local rng = (rs > 0 and unitRange > 0) and unitRange or 1
            local tgtList = {}
            for dy = -rng, rng do
                for dx = -rng, rng do
                    local tx, ty = x + dx, y + dy
                    local d = Map.GetPlotDistance(x, y, tx, ty)
                    if d >= 1 and d <= rng then
                        -- Every map layer: Map.GetUnitsAt only returns the
                        -- default layer and so misses religious units and
                        -- traders (live-verified T53 - a foreign Apostle
                        -- next to ours was never listed as a target).
                        local plotUnits = Units.GetUnitsInPlotLayerID(tx, ty, MapLayers.ANY)
                        do
                            -- Classify the tile's hostile units. Occupancy
                            -- rules allow one military defender plus one
                            -- civilian, one support unit (and religious
                            -- units) per tile; combat always targets the
                            -- military defender. A support unit is a target
                            -- only when it stands alone (attacking it kills
                            -- it) - same rules as attack_unit.lua.
                            local def, defHP, defPC = nil, 0, ""
                            local civ, civHP = nil, 0
                            local sup, supHP, supPC = nil, 0, ""
                            local rel, relHP, relPC = nil, 0, ""
                            -- The list is empty for a tile with no units; a
                            -- district can still be there (below).
                            if plotUnits then
                                for _, other in ipairs(plotUnits) do
                                    local otherOwner = other:GetOwner()
                                    if otherOwner ~= id then
                                        local oInfo = GameInfo.Units[other:GetType()]
                                        local oClass = occupancyClass(oInfo)
                                        -- Theological combat needs no war (and
                                        -- no barbarian); military interactions
                                        -- keep the war/barbarian gate.
                                        local isHostile = otherOwner >= 62
                                            or Players[id]:GetDiplomacy():IsAtWarWith(otherOwner)
                                            or (aIsReligious and oClass == "RELIGIOUS")
                                        if isHostile then
                                            local oName = oInfo and oInfo.UnitType or "UNKNOWN"
                                            local oHP = other:GetMaxDamage() - other:GetDamage()
                                            local oPC = promoClass(oInfo)
                                            if oClass == "RELIGIOUS" then
                                                if rel == nil then rel, relHP, relPC = oName, oHP, oPC end
                                            elseif oInfo and oInfo.MakeTradeRoute then
                                                -- A trader is not a capture
                                                -- target (its route is
                                                -- plundered with
                                                -- UNITCOMMAND_PLUNDER_TRADE_ROUTE).
                                            elseif oClass == "FORMATION_CLASS_CIVILIAN" then
                                                if civ == nil then civ, civHP = oName, oHP end
                                            elseif oClass == "FORMATION_CLASS_SUPPORT" then
                                                if sup == nil then sup, supHP, supPC = oName, oHP, oPC end
                                            elseif def == nil then
                                                def, defHP, defPC = oName, oHP, oPC
                                            end
                                        end
                                    end
                                end
                            end
                            -- Hostile defensible district on the tile (city
                            -- center, encampment, ... - GameInfo HitPoints > 0)?
                            -- Combat targets the DISTRICT, not the units
                            -- garrisoned in it, so it is listed as the target
                            -- whether or not anything stands on the tile. HP is
                            -- the defense layer that takes damage (walls first,
                            -- else district HP) - the same layer attack_unit.lua
                            -- reports as pre_hp. Only revealed tiles: a city in
                            -- unexplored fog is not a known target. Religious
                            -- attackers never engage a district.
                            local dist, distHP, distMax, distCity = nil, 0, 0, ""
                            if not aIsReligious then
                                pcall(function()
                                    local dPlot = Map.GetPlot(tx, ty)
                                    if dPlot == nil then return end
                                    local dIdx = dPlot:GetDistrictType()
                                    if dIdx == nil or dIdx < 0 then return end
                                    local dInfo = GameInfo.Districts[dIdx]
                                    if dInfo == nil or (dInfo.HitPoints or 0) <= 0 then return end
                                    local dOwner = dPlot:GetOwner()
                                    if dOwner == nil or dOwner < 0 or dOwner == id then return end
                                    if not (dOwner >= 62 or Players[id]:GetDiplomacy():IsAtWarWith(dOwner)) then return end
                                    if not PlayersVisibility[id]:IsRevealed(tx, ty) then return end
                                    local dObj = CityManager.GetDistrictAt(tx, ty)
                                    if dObj == nil then return end
                                    local wMax = dObj:GetMaxDamage(DefenseTypes.DISTRICT_OUTER) or 0
                                    local wHP = wMax - (dObj:GetDamage(DefenseTypes.DISTRICT_OUTER) or 0)
                                    local gMax = dObj:GetMaxDamage(DefenseTypes.DISTRICT_GARRISON) or 0
                                    local gHP = gMax - (dObj:GetDamage(DefenseTypes.DISTRICT_GARRISON) or 0)
                                    if wMax > 0 then
                                        distHP, distMax = wHP, wMax
                                    else
                                        distHP, distMax = gHP, gMax
                                    end
                                    dist = dInfo.DistrictType
                                    -- Owning city's name, for the listing
                                    -- (nil-guarded: Locale.Lookup raises on nil).
                                    pcall(function()
                                        local dCity = dObj:GetCity()
                                        local cName = dCity and dCity:GetName() or nil
                                        if cName ~= nil then
                                            distCity = tostring(Locale.Lookup(cName)):gsub("[,;~|@:]", " ")
                                        end
                                    end)
                                end)
                            end
                            -- What does THIS attacker interact with on the tile?
                            -- A hostile district outranks every unit on its
                            -- tile (they are not separately targetable, so no
                            -- civilian capture there either).
                            local simName, simHP, simPC = nil, 0, ""
                            local isDistrict = false
                            if dist ~= nil then
                                simName, simHP = dist, distHP
                                isDistrict = true
                                civ = nil
                            elseif def ~= nil and not aIsReligious then
                                simName, simHP, simPC = def, defHP, defPC
                            elseif rel ~= nil and aIsReligious then
                                simName, simHP, simPC = rel, relHP, relPC
                            elseif sup ~= nil and not aIsReligious then
                                simName, simHP, simPC = sup, supHP, supPC
                            end
                            -- Engine validity gate - the same operation the
                            -- UI's own move chain (Civ6Common.RequestMoveOperation)
                            -- would use: RANGE_ATTACK for ranged fire at ANY
                            -- distance in range (adjacent included - the UI
                            -- tries RANGE_ATTACK first with no distance
                            -- branch), otherwise the MOVE_TO attack-move
                            -- (there is no dedicated theological operation -
                            -- the engine resolves religious-vs-religious as
                            -- theological combat). CanStartOperation is the
                            -- engine's authority on attacker capability (only
                            -- apostles and inquisitors may initiate
                            -- theological combat) and on ranged LOS.
                            local engOK = true
                            if rs > 0 and simName ~= nil then
                                local lp = {}
                                lp[UnitOperationTypes.PARAM_X] = tx
                                lp[UnitOperationTypes.PARAM_Y] = ty
                                engOK = UnitManager.CanStartOperation(u, UnitOperationTypes.RANGE_ATTACK, nil, lp)
                            elseif simName ~= nil or civ ~= nil then
                                local ap = {}
                                ap[UnitOperationTypes.PARAM_X] = tx
                                ap[UnitOperationTypes.PARAM_Y] = ty
                                ap[UnitOperationTypes.PARAM_MODIFIERS] = UnitOperationMoveModifiers.ATTACK
                                    + UnitOperationMoveModifiers.MOVE_IGNORE_UNEXPLORED_DESTINATION
                                engOK = UnitManager.CanStartOperation(u, UnitOperationTypes.MOVE_TO, nil, ap)
                            end
                            if engOK then
                                if simName ~= nil then
                                    -- Engine combat estimate: same call the UI
                                    -- combat preview uses. eCombatType nil lets
                                    -- the engine pick the combat type - melee
                                    -- and theological sims come back with their
                                    -- COMBAT_TYPE filled in (CombatTypes.MELEE
                                    -- / RELIGIOUS / ...). Returns nil if the
                                    -- engine can't evaluate (busy/invalid); we
                                    -- then emit a target with zeroed estimate.
                                    local eCombatType = nil
                                    if rs > 0 then eCombatType = CombatTypes.RANGED end
                                    local eDD, eDA, eR, eTheo, eMods = 0, 0, false, false, nil
                                    pcall(function()
                                        local sim = CombatManager.SimulateAttackInto(u:GetComponentID(), eCombatType, tx, ty)
                                        if sim then
                                            local simAtt = sim[CombatResultParameters.ATTACKER]
                                            local simDef = sim[CombatResultParameters.DEFENDER]
                                            if simDef then eDD = simDef[CombatResultParameters.DAMAGE_TO] or 0 end
                                            if simAtt then eDA = simAtt[CombatResultParameters.DAMAGE_TO] or 0 end
                                            local ct = sim[CombatResultParameters.COMBAT_TYPE]
                                            eR = (ct == CombatTypes.RANGED or ct == CombatTypes.BOMBARD)
                                            eTheo = (ct == CombatTypes.RELIGIOUS)
                                            -- Collect the human-readable modifier
                                            -- descriptions the engine produces for
                                            -- each combatant (terrain, flanking,
                                            -- promotion, defenses, ...).
                                            local ptKeys = {
                                                "PREVIEW_TEXT_TERRAIN", "PREVIEW_TEXT_ASSIST",
                                                "PREVIEW_TEXT_PROMOTION", "PREVIEW_TEXT_DEFENSES",
                                                "PREVIEW_TEXT_HEALTH", "PREVIEW_TEXT_OPPONENT",
                                                "PREVIEW_TEXT_MODIFIER", "PREVIEW_TEXT_RESOURCES",
                                                "PREVIEW_TEXT_INTERCEPTOR", "PREVIEW_TEXT_ANTI_AIR",
                                            }
                                            local mods = {}
                                            for _, c in ipairs({simAtt, simDef}) do
                                                if c then
                                                    for _, pk in ipairs(ptKeys) do
                                                        local arr = c[CombatResultParameters[pk]]
                                                        if arr then
                                                            for _, s in ipairs(arr) do
                                                                local txt = tostring(s)
                                                                pcall(function() txt = tostring(Locale.Lookup(s)) end)
                                                                -- strip control tags ([COLOR_..]/[ENDCOLOR]/
                                                                -- [ICON_..]/[NEWLINE]) and the delimiters
                                                                -- used by the token format
                                                                txt = txt:gsub("%b[]", "")
                                                                          :gsub("[,;~|]", " ")
                                                                          :gsub("%s+", " ")
                                                                          :gsub("^%s", "")
                                                                          :gsub("%s$", "")
                                                                if txt ~= "" then table.insert(mods, txt) end
                                                            end
                                                        end
                                                    end
                                                end
                                            end
                                            if #mods > 0 then eMods = mods end
                                        end
                                    end)
                                    -- A religious attacker's target must resolve
                                    -- as THEOLOGICAL combat in the engine's own
                                    -- simulation; anything else (e.g. a
                                    -- non-combat religious unit that slipped the
                                    -- capability check above, or a busy engine)
                                    -- is not emitted.
                                    if not aIsReligious or eTheo then
                                        local kindStr = eTheo and "~kind:theological" or ""
                                        -- A civilian stacked with the defender is
                                        -- captured when a MELEE attack kills the
                                        -- escort (ranged kills do not capture).
                                        local capStr = ""
                                        -- Only MELEE kills capture the escort
                                        -- (a ranged attacker's interaction is
                                        -- always RANGED, which never captures).
                                        if civ ~= nil and cs > 0 and rs == 0 and d == 1 then
                                            capStr = "~captures:" .. civ
                                        end
                                        local modStr = ""
                                        if eMods and #eMods > 0 then modStr = "~m:" .. table.concat(eMods, ",") end
                                        -- District targets carry the defense
                                        -- layer's max HP and the city's name.
                                        local distStr = ""
                                        if isDistrict then
                                            distStr = "~kind:district~max:" .. distMax
                                            if distCity ~= "" then distStr = distStr .. "~city:" .. distCity end
                                        end
                                        -- The target's promotion class, which
                                        -- decides whether a "vs melee units"
                                        -- style bonus applies to it.
                                        local pcStr = ""
                                        if simPC ~= "" then pcStr = "~class:" .. simPC end
                                        table.insert(tgtList, simName .. "@" .. tx .. "," .. ty .. "~hp:" .. simHP .. "~dd:" .. eDD .. "~da:" .. eDA .. "~r:" .. (eR and "1" or "0") .. kindStr .. distStr .. capStr .. pcStr .. modStr)
                                    end
                                elseif civ ~= nil and cs > 0 and d == 1 then
                                    -- Unescorted civilian adjacent to a melee-capable
                                    -- attacker: move onto the tile to capture it.
                                    -- No damage simulation - civilians aren't damage
                                    -- targets, and ranged units cannot target them.
                                    table.insert(tgtList, civ .. "@" .. tx .. "," .. ty .. "~hp:" .. civHP .. "~kind:capture")
                                end
                            end
                        end
                    end
                end
            end
            if #tgtList > 0 then targets = table.concat(tgtList, ";") end
        end
        -- Available promotions (InGame). Cheap gate first (xp >= next-level
        -- threshold), then ask the engine for the authoritative list via the
        -- same CanStartCommand(PROMOTE) call the UI uses. Returns promotion
        -- indices; we map to "TYPE~Name~Description" joined by ";".
        local promo = ""
        do
            local ok_exp, exp = pcall(function() return u:GetExperience() end)
            if ok_exp and exp then
                local ok_pc, pc = pcall(function() return entry and entry.PromotionClass or "" end)
                if ok_pc and pc and pc ~= "" then
                    local ok_xp, xp = pcall(function() return exp:GetExperiencePoints() end)
                    local ok_ne, need = pcall(function() return exp:GetExperienceForNextLevel() end)
                    if ok_xp and ok_ne and xp >= need then
                        pcall(function()
                            local bCan, tRes = UnitManager.CanStartCommand(u, UnitCommandTypes.PROMOTE, true, true)
                            if bCan and tRes then
                                local idxs = tRes[UnitCommandResults.PROMOTIONS]
                                if idxs then
                                    local parts = {}
                                    for _, pidx in pairs(idxs) do
                                        local tok = promoToken(pidx)
                                        if tok then table.insert(parts, tok) end
                                    end
                                    if #parts > 0 then promo = table.concat(parts, ";") end
                                end
                            end
                        end)
                    end
                end
            end
        end
        -- Level, experience and the promotions the unit already has - the
        -- same calls the unit panel uses (UnitPanel.lua ReadUnitData).
        -- xpInfo is "level~xp~xpForNextLevel"; owned uses the format of the
        -- available promotions above.
        local xpInfo, owned = "", ""
        local okOwn, errOwn = pcall(function()
            local exp = u:GetExperience()
            if exp == nil then return end
            xpInfo = exp:GetLevel() .. "~" .. exp:GetExperiencePoints() .. "~" .. exp:GetExperienceForNextLevel()
            local parts = {}
            for _, pidx in ipairs(exp:GetPromotions()) do
                local tok = promoToken(pidx)
                if tok then table.insert(parts, tok) end
            end
            owned = table.concat(parts, ";")
        end)
        if not okOwn then
            print("MCP_TRACE|units|experience lookup failed for unit " .. uid .. ": " .. tostring(errOwn):gsub("|", "/"))
        end
        -- Upgrade info (InGame only: CanStartCommand)
        local canUp, upName, upCost = "0", "", "0"
        local ok1, _ = pcall(function()
            if UnitManager.CanStartCommand(u, UnitCommandTypes.UPGRADE, nil, true) then
                canUp = "1"
                local c2 = u:GetUpgradeCost()
                if c2 then upCost = tostring(c2) end
                if entry and entry.UpgradeUnitCollection then
                    for _, row in ipairs(entry.UpgradeUnitCollection) do
                        if row.UpgradeUnit then upName = row.UpgradeUnit end
                        break
                    end
                end
            end
        end)
        -- Builder improvement advisor (InGame only: CanStartOperation)
        local validImps = ""
        if ut == "UNIT_BUILDER" and u:GetMovesRemaining() > 0 then
            local plot = Map.GetPlot(x, y)
            if plot and plot:GetOwner() == id then
                local impList = {}
                for imp in GameInfo.Improvements() do
                    if imp.Buildable and not imp.TraitType then
                        local bParams = {}
                        bParams[UnitOperationTypes.PARAM_X] = x
                        bParams[UnitOperationTypes.PARAM_Y] = y
                        bParams[UnitOperationTypes.PARAM_IMPROVEMENT_TYPE] = imp.Hash
                        local ok2, _ = pcall(function()
                            if UnitManager.CanStartOperation(u, UnitOperationTypes.BUILD_IMPROVEMENT, nil, bParams) then
                                table.insert(impList, imp.ImprovementType)
                            end
                        end)
                    end
                end
                if #impList > 0 then validImps = table.concat(impList, ";") end
            end
        end
        -- Military Engineer advisor (BUILD_ROUTE + fort/airstrip)
        if ut == "UNIT_MILITARY_ENGINEER" and u:GetMovesRemaining() > 0 then
            local meList = {}
            pcall(function()
                local opRow = GameInfo.UnitOperations["UNITOPERATION_BUILD_ROUTE"]
                if opRow then
                    local rp = {}
                    rp[UnitOperationTypes.PARAM_X] = x
                    rp[UnitOperationTypes.PARAM_Y] = y
                    if UnitManager.CanStartOperation(u, opRow.Hash, nil, rp) then
                        table.insert(meList, "BUILD_ROUTE")
                    end
                end
            end)
            local plot = Map.GetPlot(x, y)
            if plot and plot:GetOwner() == id then
                for imp in GameInfo.Improvements() do
                    if imp.Buildable and not imp.TraitType then
                        pcall(function()
                            local bp = {}
                            bp[UnitOperationTypes.PARAM_X] = x
                            bp[UnitOperationTypes.PARAM_Y] = y
                            bp[UnitOperationTypes.PARAM_IMPROVEMENT_TYPE] = imp.Hash
                            if UnitManager.CanStartOperation(u, UnitOperationTypes.BUILD_IMPROVEMENT, nil, bp) then
                                table.insert(meList, imp.ImprovementType)
                            end
                        end)
                    end
                end
            end
            if #meList > 0 then validImps = table.concat(meList, ";") end
        end
        -- Queued multi-turn move: the tile the unit will keep walking to at
        -- end of turn (live-verified T85: UnitManager.GetQueuedDestination
        -- returns a plot index, nil when nothing is queued - the same call
        -- WorldInput.lua uses to draw the queued path).
        local queued = ""
        pcall(function()
            local destIdx = UnitManager.GetQueuedDestination(u)
            if destIdx then
                local dp = Map.GetPlotByIndex(destIdx)
                if dp and not (dp:GetX() == x and dp:GetY() == y) then
                    queued = dp:GetX() .. "," .. dp:GetY()
                end
            end
        end)
        -- Levied from a city-state: the unit's original owner is a
        -- city-state whose levy is running (live-verified T42: a levied
        -- unit keeps GetOriginalOwner() = the city-state, and the
        -- city-state's GetLevyTurnCounter() is >= 0 while the levy lasts).
        -- Emitted as "<city-state name>~<turns left>", empty otherwise.
        local levied = ""
        local okLevy, errLevy = pcall(function()
            local orig = u:GetOriginalOwner()
            if orig == nil or orig == id or orig < 0 or orig >= 62 then return end
            local op = Players[orig]
            if op == nil or op:IsMajor() then return end
            local oi = op:GetInfluence()
            local counter = oi:GetLevyTurnCounter()
            if counter == nil or counter < 0 then return end
            local csName = Locale.Lookup(PlayerConfigurations[orig]:GetCivilizationShortDescription()):gsub("[|~]", "/")
            levied = csName .. "~" .. (oi:GetLevyTurnLimit() - counter)
        end)
        if not okLevy then levied = "?~" .. tostring(errLevy):gsub("[|~]", "/") end
        -- Religious (theological combat) strength: the unit's own value as
        -- the unit panel shows it (live-verified T53: 110 for an Apostle, 0
        -- for a Warrior), else the GameInfo base value.
        local relStr = entry and entry.ReligiousStrength or 0
        local okRS, liveRS = pcall(function() return u:GetReligiousStrength() end)
        if okRS and liveRS ~= nil then
            relStr = liveRS
        elseif not okRS then
            print("MCP_TRACE|units|GetReligiousStrength failed: " .. tostring(liveRS))
        end
        -- Standing state: "<activity>~<fortify turns>". Live-verified T32:
        -- fortify and alert both give SENTRY, heal and auto-explore both
        -- give OPERATION, and the fortify turns stay > 0 on a unit that was
        -- woken. UNITCOMMAND_STOP_AUTOMATION is not startable on an
        -- auto-exploring unit and unit:IsAutomated() is false for it, so
        -- InGame has no automation signal: the operation is read below.
        local activity = ""
        local okAct, errAct = pcall(function()
            activity = activityName(u) .. "~" .. (u:GetFortifyTurns() or 0)
        end)
        if not okAct then
            print("MCP_TRACE|units|activity lookup failed for unit " .. uid .. ": " .. tostring(errAct):gsub("|", "/"))
        end
        print(uid .. "|" .. nm .. "|" .. ut .. "|" .. x .. "," .. y .. "|" .. u:GetMovesRemaining() .. "/" .. u:GetMaxMoves() .. "|" .. (u:GetMaxDamage() - u:GetDamage()) .. "/" .. u:GetMaxDamage() .. "|" .. cs .. "|" .. rs .. "|" .. charges .. "|" .. targets .. "|" .. promo .. "|" .. canUp .. "|" .. upName .. "|" .. upCost .. "|" .. validImps .. "|" .. relName .. "|" .. queued .. "|" .. levied .. "|" .. relStr .. "|" .. xpInfo .. "|" .. owned .. "|" .. activity .. "|" .. unitRange .. "|" .. promoClass(entry) .. "|" .. unitOperation(uid))
        -- Track tile occupancy + formation state (checked via game API, not heuristic)
        local key = x .. "," .. y
        if not tileUnits[key] then tileUnits[key] = {} end
        local inFormation = false
        pcall(function()
            inFormation = UnitManager.CanStartCommand(u, UnitCommandTypes.EXIT_FORMATION, id, true)
        end)
        table.insert(tileUnits[key], {id = uid, utype = ut, in_fm = inFormation})
    end
end
-- Detect formations: pair units on same tile where at least one is linked
for key, group in pairs(tileUnits) do
    if #group >= 2 then
        -- Pair each formation unit with every other formation unit on the same tile
        -- (when linked, both units return CanStartCommand(EXIT_FORMATION)=true)
        for _, a in ipairs(group) do
            if a.in_fm then
                for _, b in ipairs(group) do
                    if a.id ~= b.id and b.in_fm then
                        print("FORMATION|" .. a.id .. "|" .. b.id .. "|" .. b.utype:gsub("UNIT_", ""))
                    end
                end
            end
        end
    end
end
-- Available unit actions (second pass, separate UACTION| lines parsed by
-- parse_units_response). Mirrors UnitPanel.GetUnitActionsTable exactly:
-- the loose check ("could the unit ever do this") decides whether the
-- action is LISTED at all, the strict check decides enabled vs disabled,
-- and the strict check's failure reasons — the same strings the UI shows
-- on a greyed-out button's tooltip — are carried alongside. A disabled
-- entry tells the agent the action exists and what prerequisite is
-- missing (e.g. FORM_CORPS "requires Nationalism", ACTIVATE_GREAT_PERSON
-- "must be on a completed Industrial Zone"), matching what a human reads
-- off the greyed buttons.
--
-- Actions owned by dedicated commands are excluded:
--   MOVE_TO / RANGE_ATTACK / AIR_ATTACK  (move_unit / attack_unit; the
--     targets column above already carries combat predictions)
--   FOUND_CITY (found_city — verification + advisor fallback)
--   FOUND_RELIGION / EVANGELIZE_BELIEF (religion-chooser flows; prophets
--     found via the found_religion command)
--   MAKE_TRADE_ROUTE (make_trade_route)
--   SKIP_TURN (skip_unit uses GameCore FinishMoves)
--   NAME_UNIT (text input, not exposed)
-- ACTIVATE_GREAT_PERSON is additionally skipped for Great Prophets —
-- their founding path is the found_religion command, and the generic
-- activation would only produce a confusing engine error.
--
-- Exceptions to the disabled model (listed only when actually startable,
-- to avoid noise): PROMOTE (the available_promotions column carries both
-- the choices and the gating), OFFENSIVESPY missions (a spy away from a
-- valid city would otherwise list all eight missions), and WMD_STRIKE
-- (the per-type fan-out is the availability signal).
--
-- Line format: UACTION|unit_id|action_id|category|needs|disabled|detail|reasons
--   needs: none | plot | unit | improvement | promotion | wmd — derived
--     the way the UI dispatches (DB InterfaceMode column + the
--     special-cased fans below); plot => x,y params, unit =>
--     target_unit_id, improvement => improvement, promotion =>
--     promotion_type, wmd => wmd_type + x,y
--   disabled: 0 = startable now, 1 = listed but not startable (reasons
--     hold the engine's failure strings, semicolon-joined)
--   detail: partner unit ids (ENTER_FORMATION, FORM_CORPS/FORM_ARMY),
--     WMD types (WMD_STRIKE)
--
-- Commands are listed regardless of movement; operations only when moves
-- remain (UnitPanel gates operations the same way).
local DENY_ACTIONS = {
    UNITOPERATION_MOVE_TO = true,
    UNITOPERATION_RANGE_ATTACK = true,
    UNITOPERATION_AIR_ATTACK = true,
    UNITOPERATION_FOUND_CITY = true,
    UNITOPERATION_FOUND_RELIGION = true,
    UNITOPERATION_EVANGELIZE_BELIEF = true,
    UNITOPERATION_MAKE_TRADE_ROUTE = true,
    UNITOPERATION_SKIP_TURN = true,
    UNITCOMMAND_NAME_UNIT = true,
}
-- Operations whose target is implicitly the unit's own tile. The engine's
-- paramless checks are weak for these (live-verified T85: a builder on a
-- featureless city center passed the strict REMOVE_FEATURE check), so the
-- strict check carries the unit's plot — the same param shape the legacy
-- builders used and unit_action.lua sends at execution time.
local OWN_TILE_OPS = {
    UNITOPERATION_REMOVE_FEATURE = true,
    UNITOPERATION_REMOVE_IMPROVEMENT = true,
    UNITOPERATION_REPAIR = true,
    UNITOPERATION_REPAIR_ROUTE = true,
    UNITOPERATION_BUILD_ROUTE = true,
    UNITOPERATION_SPREAD_RELIGION = true,
}
local function emitUAction(uid, row, actionId, needs, detail, disabled, reasons)
    local line = "UACTION|" .. uid .. "|" .. actionId
        .. "|" .. (row.CategoryInUI or "SPECIFIC") .. "|" .. needs
        .. "|" .. (disabled and "1" or "0")
        .. "|" .. (detail or "")
    if reasons and reasons ~= "" then line = line .. "|" .. reasons end
    print(line)
end
-- Localize and scrub an engine failure string for the pipe-delimited
-- reply (Locale.Lookup is nil-guarded — it raises on nil, and LOC keys
-- may be absent for mod-added rows).
local function cleanReason(s)
    if s == nil then return "" end
    local t = tostring(s)
    pcall(function() t = tostring(Locale.Lookup(s)) end)
    t = t:gsub("%b[]", "")
         :gsub("[,;|~]", " ")
         :gsub("%s+", " ")
         :gsub("^%s+", "")
         :gsub("%s+$", "")
    if #t > 80 then t = t:sub(1, 80) .. "..." end
    return t
end
-- Extract up to two cleaned failure reasons from a strict-check results
-- table. The FAILURE_REASONS array is the authoritative source for both
-- kinds; only COMMANDS additionally nest reason strings in sub-tables.
-- Operation results nest effect DESCRIPTIONS in their sub-tables instead
-- (live-verified T85: a disabled BUILD_IMPROVEMENT surfaced "Provides 0.5
-- Housing" — the improvement's effect text, not the blocker), so the
-- nested scan is commands-only.
local function strictReasons(tRes, isCommand)
    if tRes == nil then return "" end
    local out = {}
    local arr = tRes[UnitOperationResults.FAILURE_REASONS]
    if type(arr) == "table" then
        for _, r in ipairs(arr) do
            local c = cleanReason(r)
            if c ~= "" then table.insert(out, c) end
        end
    end
    if isCommand then
        for _, v in pairs(tRes) do
            if type(v) == "table" and v ~= arr then
                for _, s in pairs(v) do
                    if type(s) == "string" and s ~= "" then
                        local c = cleanReason(s)
                        if c ~= "" then table.insert(out, c) end
                    end
                end
            end
        end
    end
    while #out > 2 do table.remove(out) end
    if #out == 0 then return "" end
    return table.concat(out, "; ")
end
local function uactionNeeds(row, h, isCommand)
    if h == UnitOperationTypes.BUILD_IMPROVEMENT then return "improvement"
    elseif isCommand and h == UnitCommandTypes.PROMOTE then return "promotion"
    elseif isCommand and (h == UnitCommandTypes.ENTER_FORMATION
        or h == UnitCommandTypes.FORM_CORPS
        or h == UnitCommandTypes.FORM_ARMY) then return "unit"
    elseif h == UnitOperationTypes.WMD_STRIKE then return "wmd"
    elseif row.InterfaceMode ~= nil and row.InterfaceMode ~= "" then return "plot"
    else return "none" end
end
for _, u2 in Players[id]:GetUnits():Members() do
    local x2 = u2:GetX()
    if x2 ~= -9999 and (ONLY_IDS == nil or ONLY_IDS[u2:GetID()]) then
        local uid2 = u2:GetID()
        local uEntry = GameInfo.Units[u2:GetType()]
        local isProphet = uEntry ~= nil and uEntry.UnitType == "UNIT_GREAT_PROPHET"
        -- Commands (listed regardless of movement)
        for row in GameInfo.UnitCommands() do
            if row.VisibleInUI and not DENY_ACTIONS[row.CommandType]
                and not (isProphet and row.Hash == UnitCommandTypes.ACTIVATE_GREAT_PERSON) then
                local h = row.Hash
                if h == UnitCommandTypes.ENTER_FORMATION then
                    -- One action with the valid partner ids in detail (the
                    -- UI shows one button per partner from the same results)
                    pcall(function()
                        local bCan, tRes = UnitManager.CanStartCommand(u2, h, nil, true)
                        local partners = (bCan and tRes)
                            and tRes[UnitCommandResults.UNITS] or nil
                        if bCan and partners ~= nil and #partners > 0 then
                            local ids = {}
                            for _, p in ipairs(partners) do
                                table.insert(ids, tostring(p.id))
                            end
                            emitUAction(uid2, row, row.CommandType, "unit",
                                "partners:" .. table.concat(ids, ","), false, nil)
                        elseif UnitManager.CanStartCommand(u2, h, true) then
                            local _, tRes2 = UnitManager.CanStartCommand(u2, h, false, true)
                            emitUAction(uid2, row, row.CommandType, "unit",
                                nil, true, strictReasons(tRes2, true))
                        end
                    end)
                elseif h == UnitCommandTypes.FORM_CORPS
                    or h == UnitCommandTypes.FORM_ARMY then
                    -- Corps/army (and fleet/armada — the same two commands
                    -- on naval units; the UI only swaps the tooltip text by
                    -- domain). Partner enumeration goes through
                    -- GetCommandTargets, the same call the UI's form-corps
                    -- targeting overlay uses (WorldInput.lua); the
                    -- CanStartCommand-results UNITS list is only filled for
                    -- ENTER_FORMATION.
                    pcall(function()
                        local bNow, tRes = UnitManager.CanStartCommand(u2, h, false, true)
                        if bNow then
                            local ids = {}
                            local t = UnitManager.GetCommandTargets(u2, h)
                            if t ~= nil and t[UnitCommandResults.UNITS] ~= nil then
                                for _, cid in ipairs(t[UnitCommandResults.UNITS]) do
                                    table.insert(ids, tostring(cid.id))
                                end
                            end
                            local detail = nil
                            if #ids > 0 then
                                detail = "partners:" .. table.concat(ids, ",")
                            end
                            emitUAction(uid2, row, row.CommandType, "unit",
                                detail, false, nil)
                        elseif UnitManager.CanStartCommand(u2, h, true) then
                            emitUAction(uid2, row, row.CommandType, "unit",
                                nil, true, strictReasons(tRes, true))
                        end
                    end)
                elseif h == UnitCommandTypes.PROMOTE then
                    -- Listed only when a promotion is actually takeable; the
                    -- available_promotions column carries the choices
                    pcall(function()
                        local bCan, tRes = UnitManager.CanStartCommand(u2, h, true, true)
                        if bCan and tRes then
                            local promos = tRes[UnitCommandResults.PROMOTIONS]
                            if promos ~= nil and #promos > 0 then
                                emitUAction(uid2, row, row.CommandType,
                                    "promotion", nil, false, nil)
                            end
                        end
                    end)
                else
                    -- Generic two-phase check, exactly like the UI: loose
                    -- ("could the unit ever") decides listing, strict
                    -- ("right now") decides enabled vs disabled+reasons
                    pcall(function()
                        if UnitManager.CanStartCommand(u2, h, true) then
                            local bNow, tRes = UnitManager.CanStartCommand(u2, h, false, true)
                            if bNow then
                                emitUAction(uid2, row, row.CommandType,
                                    uactionNeeds(row, h, true), nil, false, nil)
                            else
                                emitUAction(uid2, row, row.CommandType,
                                    uactionNeeds(row, h, true), nil, true,
                                    strictReasons(tRes, true))
                            end
                        end
                    end)
                end
            end
        end
        -- Operations (only while movement remains, mirroring UnitPanel)
        if u2:GetMovesRemaining() > 0 then
            for row in GameInfo.UnitOperations() do
                if row.VisibleInUI and not DENY_ACTIONS[row.OperationType] then
                    local h = row.Hash
                    if h == UnitOperationTypes.BUILD_IMPROVEMENT then
                        -- Loose check with the unit's own plot, like the UI;
                        -- the IMPROVEMENTS result list says the unit could
                        -- build here at all (the valid_improvements column
                        -- lists them by name), then a strict check with the
                        -- engine's own best pick gates it (e.g. no moves
                        -- left) and supplies failure reasons.
                        pcall(function()
                            local bp = {}
                            bp[UnitOperationTypes.PARAM_X] = x2
                            bp[UnitOperationTypes.PARAM_Y] = u2:GetY()
                            local bCan, tRes = UnitManager.CanStartOperation(u2, h, nil, bp, true)
                            local imps = (bCan and tRes ~= nil)
                                and tRes[UnitOperationResults.IMPROVEMENTS] or nil
                            if bCan and imps ~= nil and #imps > 0 then
                                local best = tRes[UnitOperationResults.BEST_IMPROVEMENT]
                                if best == nil or best == -1 then best = imps[1] end
                                local sp = {}
                                sp[UnitOperationTypes.PARAM_X] = x2
                                sp[UnitOperationTypes.PARAM_Y] = u2:GetY()
                                sp[UnitOperationTypes.PARAM_IMPROVEMENT_TYPE] = best
                                local bNow, tRes2 = UnitManager.CanStartOperation(u2, h, nil, sp, true)
                                local why = strictReasons(tRes2, false)
                                if not bNow and why == "" then
                                    -- The engine gives no failure reason for
                                    -- the common cases (live-verified T85: a
                                    -- builder on unowned land and one on a
                                    -- city center both came back blank), so
                                    -- name the cause from the tile itself.
                                    local bPlot = Map.GetPlot(x2, u2:GetY())
                                    if bPlot == nil or bPlot:GetOwner() ~= id then
                                        why = "this tile is outside your territory"
                                    elseif bPlot:GetDistrictType() >= 0 then
                                        why = "this tile holds a district or city center"
                                    else
                                        why = "nothing can be built on this tile right now"
                                    end
                                end
                                emitUAction(uid2, row, row.OperationType,
                                    "improvement", nil, not bNow, why)
                            end
                        end)
                    elseif row.CategoryInUI == "OFFENSIVESPY" then
                        -- Spy missions: strict-only gate (the UI's espionage
                        -- branch) so a spy away from a valid city doesn't
                        -- list every mission
                        pcall(function()
                            if UnitManager.CanStartOperation(u2, h, nil, false, false) then
                                emitUAction(uid2, row, row.OperationType,
                                    "plot", nil, false, nil)
                            end
                        end)
                    elseif h == UnitOperationTypes.WMD_STRIKE then
                        -- One action; detail lists the startable WMD types
                        -- (the UI fans out one button per type)
                        pcall(function()
                            if UnitManager.CanStartOperation(u2, h, nil, true) then
                                local okTypes = {}
                                for entry in GameInfo.WMDs() do
                                    local wp = {}
                                    wp[UnitOperationTypes.PARAM_WMD_TYPE] = entry.Index
                                    -- Same call shape as UnitPanel's WMD fan-out
                                    if UnitManager.CanStartOperation(u2, h, nil, wp, true) then
                                        table.insert(okTypes, entry.WMDType or entry.Type or "?")
                                    end
                                end
                                if #okTypes > 0 then
                                    emitUAction(uid2, row, row.OperationType, "wmd",
                                        "types:" .. table.concat(okTypes, ","), false, nil)
                                end
                            end
                        end)
                    else
                        -- Generic two-phase check like the UI. The strict
                        -- pass hints NO_TARGETS (we don't consume target
                        -- lists here) — unless the op implicitly targets
                        -- the unit's own tile, where the paramless check is
                        -- weak and the unit's plot must be in the params.
                        pcall(function()
                            if UnitManager.CanStartOperation(u2, h, nil, true) then
                                local opParams = nil
                                if OWN_TILE_OPS[row.OperationType] then
                                    opParams = {}
                                    opParams[UnitOperationTypes.PARAM_X] = x2
                                    opParams[UnitOperationTypes.PARAM_Y] = u2:GetY()
                                end
                                local bNow, tRes
                                if opParams ~= nil then
                                    bNow, tRes = UnitManager.CanStartOperation(u2, h, nil, opParams, true)
                                else
                                    bNow, tRes = UnitManager.CanStartOperation(u2, h, nil, false,
                                        OperationResultsTypes.NO_TARGETS)
                                end
                                if bNow then
                                    emitUAction(uid2, row, row.OperationType,
                                        uactionNeeds(row, h, false), nil, false, nil)
                                else
                                    local why = strictReasons(tRes, false)
                                    if why == "" and row.OperationType == "UNITOPERATION_REMOVE_FEATURE" then
                                        -- Blank from the engine (live-verified
                                        -- T85); the usual cause is simply that
                                        -- the tile has no feature.
                                        local fPlot = Map.GetPlot(x2, u2:GetY())
                                        if fPlot ~= nil and fPlot:GetFeatureType() < 0 then
                                            why = "this tile has no feature to remove"
                                        end
                                    end
                                    emitUAction(uid2, row, row.OperationType,
                                        uactionNeeds(row, h, false), nil, true, why)
                                end
                            end
                        end)
                    end
                end
            end
        end
    end
end
print("__MCP_SENTINEL_TAG__")
