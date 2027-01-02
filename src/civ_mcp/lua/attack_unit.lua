-- attack_unit: attack the hostile unit or district on a tile (InGame context).
--
-- This file is a TEMPLATE loaded by build_attack_unit() in units.py. It is the
-- command part of command_start.lua, which explains start() and report().
-- Tags substituted before the Lua is sent to the game:
--   LUA_ATTACK_RULES tag    -> the shared attack rules (attack_rules.lua with
--                           the occupancyClass helper, see
--                           _helpers.lua_attack_rules). Not spelled with its
--                           double underscores here: the multi-line snippet
--                           would be substituted into this comment and
--                           break the script.
--   LUA_COMMAND_COMMON tag  -> the shared lookups (command_common.lua)
--   __UNIT_ID__             -> engine unit id (UnitManager.GetUnit key)
--   __TARGET_X__            -> target tile X
--   __TARGET_Y__            -> target tile Y
--
-- Attack validity follows the shared attack rules, the same ones units.lua
-- (the game-state attack listing, checked against the game's own UI source)
-- presents targets by: attackProfile says how the unit attacks and
-- classifyAttackTile what it engages on the tile.
--
--   * Visibility: only a tile in view, and on it only units the player can
--     see, can be targeted.
--   * Hostility: a foreign unit is hostile iff its owner is a barbarian or
--     free city (owner >= 62), OR the local player is at war with its
--     owner, OR this is a religious attacker and the target is a religious
--     unit. THEOLOGICAL COMBAT NEEDS NO WAR.
--   * Tile classification by effective occupancy class: a tile can hold one
--     military defender plus one civilian (and religious units); combat
--     always targets the military defender. A non-religious attacker
--     engages the defender, or captures an unescorted civilian adjacent to
--     it (a move onto the tile - no damage, requires Combat > 0). A
--     civilian that retreats when captured (GameInfo.Units
--     CanRetreatWhenCaptured: great people, the Archaeologist, ...) is not
--     captured by that move: it goes back to its owner's nearest city and
--     the attacker takes the tile (DISPLACE instead of CAPTURE). A
--     religious attacker engages ONLY the religious unit: military units
--     cannot attack religious units (that interaction is
--     UNITCOMMAND_CONDEMN_HERETIC or theological combat), and religious
--     units cannot attack military/civilian units. A SUPPORT unit
--     (FORMATION_CLASS_SUPPORT) stacks with the defender like a civilian
--     and is the target only when it stands alone - attacking a lone
--     support unit kills it. A hostile DEFENSIBLE DISTRICT (city center,
--     encampment, ... - GameInfo HitPoints > 0) outranks the units on its
--     tile: combat targets the district, its garrisoned units are not
--     separately targetable and take no damage while its defenses stand.
--   * Land and sea, for an attack that moves onto the tile (melee, capture,
--     theological): a naval unit attacks onto land only against a city
--     center; a land unit never attacks onto water, embarked units included
--     (WRONG_DOMAIN). A unit target must also pass the engine's
--     CanAttackTarget (NOT_ATTACKABLE). See moveAttackBlock.
--   * Operation routing mirrors the game UI (Civ6Common.RequestMoveOperation
--     and units.lua's listing gate): DOMAIN_AIR -> AIR_ATTACK; a unit that
--     fires (ranged or bombard strength, so siege units too) ->
--     RANGE_ATTACK at ANY distance in range - adjacent included (the UI's
--     move path tries RANGE_ATTACK first with no distance branch);
--     everything else (melee, civilian capture, and theological combat -
--     there is no dedicated theological operation, the engine resolves a
--     MOVE_TO attack-move between religious units as theological combat,
--     exactly like melee: the winner advances onto the tile) -> MOVE_TO
--     with ATTACK + MOVE_IGNORE_UNEXPLORED_DESTINATION. CanStartOperation
--     with the target params is the engine's authority in every branch
--     (ranged LOS included; GetOperationTargets returns empty for some
--     valid targets, e.g. naval, so it is not used).
--
-- A melee attack-move toward a DISTANT target ("charging") is a legal
-- engine order: the unit closes and strikes when adjacent. If it runs out of
-- movement first, the order stays queued, and the report says so.
--
-- An attack-move of a unit NEXT TO its target also stays queued when the unit
-- has too few movement points to enter the tile: CanStartOperation is true,
-- nothing happens, and the unit would attack on a later turn (live-verified
-- T126: a Legion with 1 move left next to a unit on a forest tile that costs
-- 2). The report then cancels the order and is called once more to confirm
-- that it is gone.
--
-- The text is the order, such as RANGE_ATTACK|target:... , MELEE_ATTACK|...,
-- THEOLOGICAL_ATTACK|..., AIR_ATTACK|..., CAPTURE|unit:... or
-- DISPLACE|unit:..., and a "Post-combat:" line with what it did.

__LUA_ATTACK_RULES__
__LUA_COMMAND_COMMON__

local me = Game.GetLocalPlayer()
local unitId = __UNIT_ID__
local tx, ty = __TARGET_X__, __TARGET_Y__
local where = "(" .. tx .. "," .. ty .. ")"

local function ownerDisplayName(pid)
    local name = "player " .. pid
    pcall(function()
        local cfg = PlayerConfigurations[pid]
        if cfg then name = Locale.Lookup(cfg:GetCivilizationDescription()) end
    end)
    return name
end

-- Why there is nothing for this attacker to engage on the tile. units.lua
-- would list no target for it either.
local function noTargetReason(tile, prof, dist)
    local districtOwner = tile.districtOwner or -1
    if prof.isReligious then
        return "WRONG_ATTACKER_TYPE|Religious units fight only other religious units (theological combat, which needs no war); there is none at " .. where .. "."
    elseif tile.sawForeign == nil and districtOwner < 0 then
        return "NO_ENEMY|No hostile unit at " .. where .. "."
    elseif tile.sawForeign == nil then
        -- A defensible district is there but its owner is not hostile
        -- (a hostile one would have been selected as the target).
        return "NOT_AT_WAR|Cannot attack the district at " .. where .. " - you are at peace with " .. ownerDisplayName(districtOwner) .. ". Declare war first or target a different tile."
    elseif tile.sawRel ~= nil and tile.def == nil and tile.civ == nil then
        return "RELIGIOUS_TARGET|" .. tile.sawRel.type .. " is a religious unit - military units cannot attack it. Use an apostle/inquisitor for theological combat, or unit_action UNITCOMMAND_CONDEMN_HERETIC."
    elseif tile.civ ~= nil then
        local civName = tile.civ.type
        -- What moving onto the unescorted civilian does.
        local verb, note = "capture", ""
        if tile.civ.retreats then
            verb = "displace"
            note = " It cannot be captured: a unit that moves onto it sends it back to its owner's nearest city."
        end
        if prof.cs <= 0 or prof.isAir then
            return "CAPTURE_NOT_POSSIBLE|" .. civName .. " at " .. where .. " is an unescorted civilian; to " .. verb .. " it a melee-capable unit (Combat > 0, not air) must move onto the tile." .. note
        end
        return "OUT_OF_RANGE|" .. civName .. " at " .. where .. " is an unescorted civilian - move adjacent (distance 1) to " .. verb .. " it; current distance " .. dist .. "." .. note
    elseif tile.trader ~= nil then
        return "TRADER_TARGET|" .. tile.trader.type .. " at " .. where .. " is a trader - it cannot be attacked or captured. Move a military unit onto its tile and use unit_action UNITCOMMAND_PLUNDER_TRADE_ROUTE."
    end
    return "NOT_AT_WAR|Cannot attack " .. tile.sawForeign.type .. " - you are at peace with " .. ownerDisplayName(tile.sawForeign.owner) .. ". Declare war first or target a different unit."
end

local function start()
    local unit, refusal = mcpOwnUnit(unitId)
    if unit == nil then return nil, refusal end
    local ux, uy = unit:GetX(), unit:GetY()
    local dist = Map.GetPlotDistance(ux, uy, tx, ty)
    if dist < 1 then
        return nil, "SELF_TARGET|Target tile is the attacking unit's own tile."
    end

    -- Attacker gates, same as the units.lua listing: military (combat, ranged
    -- or bombard strength) or religious, and operations only while movement
    -- remains (the UI's UnitPanel gates operations the same way).
    local prof = attackProfile(unit)
    if prof.cs <= 0 and not prof.firesRanged and not prof.isReligious then
        return nil, "NOT_COMBAT_UNIT|Unit cannot attack: no combat, ranged or bombard strength and not a religious unit."
    end
    if unit:GetMovesRemaining() <= 0 then
        return nil, "NO_MOVES|Unit has no movement points remaining. Attacks require movement (the game UI lists attack operations only while moves remain). Wait until next turn."
    end

    -- What stands on the tile and what this attacker engages there (shared
    -- rules: only what is in view; hostile units by occupancy class; a
    -- hostile defensible district outranks the units on its tile).
    local tile = classifyAttackTile(me, tx, ty, prof.isReligious)
    if not tile.visible then
        return nil, "NOT_VISIBLE|" .. where .. " is not in view (or not on the map), so nothing there can be targeted. Only units and districts you can currently see can be attacked."
    end

    -- kind is what the order is, as in the first word of the result text:
    -- an attack on the combat target, or, without one, the move onto an
    -- unescorted civilian next to a melee-capable attacker. CAPTURE and
    -- DISPLACE are the same engine order.
    local before = {
        x = ux, y = uy, moves = unit:GetMovesRemaining(),
        hp = unit:GetMaxDamage() - unit:GetDamage(),
        isReligious = prof.isReligious,
    }
    local simName
    if tile.kind == "district" then
        simName = tile.district.type
        before.district = { gHP = tile.district.gHP, gMax = tile.district.gMax, wHP = tile.district.wHP, wMax = tile.district.wMax }
    elseif tile.target ~= nil then
        simName = tile.target.type
        before.target = attackTargetBefore(tile.target)
    elseif tile.civ ~= nil and prof.cs > 0 and dist == 1 and not prof.isAir then
        simName = tile.civ.type
        before.kind = tile.civ.retreats and "DISPLACE" or "CAPTURE"
        before.civilian = tile.civ.type
    else
        return nil, noTargetReason(tile, prof, dist)
    end

    local params = {}
    params[UnitOperationTypes.PARAM_X] = tx
    params[UnitOperationTypes.PARAM_Y] = ty
    -- The unit's live range (the one the unit panel shows), like the listing.
    local rng = prof.range

    if prof.isAir then
        -- Air units attack through AIR_ATTACK exactly like the UI
        -- (Civ6Common.RequestMoveOperation); DEPLOY is its reposition-only
        -- fallback and is deliberately not issued here.
        if dist > rng then
            return nil, "OUT_OF_RANGE|Target at distance " .. dist .. " but air range is " .. rng .. ". Rebase closer first."
        end
        params[UnitOperationTypes.PARAM_MODIFIERS] = UnitOperationMoveModifiers.ATTACK
        if not UnitManager.CanStartOperation(unit, UnitOperationTypes.AIR_ATTACK, nil, params) then
            return nil, "ATTACK_BLOCKED|Cannot air-attack " .. simName .. " at " .. where .. " (dist " .. dist .. "). The unit may have already attacked this turn."
        end
        before.kind = "AIR_ATTACK"
        before.text = "AIR_ATTACK|target:" .. simName .. " at " .. where .. "|range:" .. rng .. " dist:" .. dist
        UnitManager.RequestOperation(unit, UnitOperationTypes.AIR_ATTACK, params)
        return before
    end

    local isTheological = tile.kind == "theological"
    if before.civilian == nil and not isTheological and prof.firesRanged then
        -- Ranged or bombard fire at ANY distance in range - adjacent included.
        -- The UI's move path (Civ6Common.RequestMoveOperation) tries
        -- RANGE_ATTACK first with no distance branch; units.lua gates the
        -- listing the same way.
        if dist > rng then
            return nil, "OUT_OF_RANGE|Target at distance " .. dist .. " but range is " .. rng .. ". Move closer first."
        end
        if not UnitManager.CanStartOperation(unit, UnitOperationTypes.RANGE_ATTACK, nil, params) then
            return nil, "NO_LOS|Cannot ranged-attack target at " .. where .. " from (" .. ux .. "," .. uy .. "). LOS blocked or unit already attacked this turn."
        end
        before.kind = "RANGE_ATTACK"
        before.text = "RANGE_ATTACK|target:" .. simName .. " at " .. where .. "|range:" .. rng .. " dist:" .. dist
        UnitManager.RequestOperation(unit, UnitOperationTypes.RANGE_ATTACK, params)
        return before
    end

    -- MOVE_TO attack-move: melee, civilian capture, theological combat (all
    -- identical engine orders - a theological charge closes and strikes on
    -- arrival like a melee charge, and the winner advances onto the tile).
    --
    -- CanStartOperation(MOVE_TO) below is true for attacks the engine then
    -- drops without a word (a melee ship against a unit on land), so the
    -- shared rules refuse those first, as the listing does: the land and sea
    -- rules, and for a unit target the engine's CanAttackTarget with the
    -- combat type of the simulation (moveAttackBlock). A capture has no
    -- combat to simulate.
    local sim = nil
    if before.civilian == nil then sim = simulateAttack(unit, prof, tx, ty) end
    local blockCode, blockMsg = moveAttackBlock(unit, prof, tile, tx, ty, sim)
    if blockCode ~= nil then return nil, blockCode .. "|" .. blockMsg end

    params[UnitOperationTypes.PARAM_MODIFIERS] = UnitOperationMoveModifiers.ATTACK
        + UnitOperationMoveModifiers.MOVE_IGNORE_UNEXPLORED_DESTINATION
    if not UnitManager.CanStartOperation(unit, UnitOperationTypes.MOVE_TO, nil, params) then
        if isTheological then
            -- Name the one theological blocker the generic message can't:
            -- units of the same religion never fight each other.
            local sameRel = false
            pcall(function()
                local myRel = unit:GetReligionType()
                sameRel = myRel ~= nil and myRel >= 0 and myRel == tile.target.unit:GetReligionType()
            end)
            if sameRel then
                return nil, "SAME_RELIGION|Cannot attack " .. simName .. " - it follows your own religion (theological combat only happens between different religions)."
            end
        end
        return nil, "ATTACK_BLOCKED|Cannot attack " .. simName .. " at " .. where .. " (map dist=" .. dist .. "). Unit not adjacent, cannot reach the tile, or blocked by popup/diplomacy."
    end

    before.movesOnto = true
    if before.civilian ~= nil then
        before.text = before.kind .. "|unit:" .. simName .. " at " .. where
    elseif isTheological then
        before.kind = "THEOLOGICAL_ATTACK"
        before.text = "THEOLOGICAL_ATTACK|target:" .. simName .. " at " .. where
    else
        before.kind = "MELEE_ATTACK"
        before.text = "MELEE_ATTACK|target:" .. simName .. " at " .. where .. "|CS:" .. prof.cs
        -- A civilian stacked with the defender is captured if the melee
        -- attack kills its escort (none on a district tile, where the rules
        -- clear the civilian). One that retreats is displaced instead.
        if tile.civ ~= nil then
            before.escorted = { type = tile.civ.type, retreats = tile.civ.retreats }
        end
    end
    UnitManager.RequestOperation(unit, UnitOperationTypes.MOVE_TO, params)
    return before
end

-- Whether we have a unit of this type on the target tile: a captured civilian
-- joins us there (its id may have changed with its owner).
local function oursOnTile(unitType)
    for _, u in Players[me]:GetUnits():Members() do
        if u:GetX() == tx and u:GetY() == ty then
            local info = GameInfo.Units[u:GetType()]
            if info ~= nil and info.UnitType == unitType then return true end
        end
    end
    return false
end

-- What the attack did: the text, or nil when nothing has changed. `unit` is
-- the attacker, nil when it died.
local function outcomeText(before, unit)
    if before.kind == "CAPTURE" then
        if oursOnTile(before.civilian) then return "captured — the unit is yours" end
        return nil
    elseif before.kind == "DISPLACE" then
        if unit ~= nil and unit:GetX() == tx and unit:GetY() == ty then
            return before.civilian .. " was not captured — it retreated to its owner's nearest city. Your unit now holds " .. where .. "."
        end
        return nil
    end

    local parts = {}
    local changed, gone = false, false
    if before.district ~= nil then
        local old = before.district
        local now = classifyAttackTile(me, tx, ty, before.isReligious).district
        if Map.GetPlot(tx, ty):GetOwner() == me then
            changed = true
            table.insert(parts, "city CAPTURED — it is yours")
        elseif now == nil then
            -- No longer a hostile district, and not ours either.
            changed = true
            table.insert(parts, "enemy HP: " .. old.gHP .. " -> GONE")
        else
            changed = now.gHP ~= old.gHP or now.wHP ~= old.wHP
            table.insert(parts, "enemy HP: " .. old.gHP .. " -> " .. now.gHP .. "/" .. now.gMax)
            if old.wMax > 0 then
                table.insert(parts, "enemy walls: " .. old.wHP .. " -> " .. now.wHP .. "/" .. now.wMax)
            end
        end
    else
        local text
        text, changed, gone = attackTargetOutcome(before.target)
        table.insert(parts, text)
    end

    local hp = unit ~= nil and (unit:GetMaxDamage() - unit:GetDamage()) or nil
    table.insert(parts, "your HP: " .. before.hp .. " -> " .. (hp or "KILLED"))
    changed = changed or hp ~= before.hp
    -- A shot that does no damage still uses up movement.
    if not changed and not before.movesOnto and unit:GetMovesRemaining() < before.moves then changed = true end
    if not changed then return nil end

    if gone and before.escorted ~= nil and unit ~= nil then
        local civ = before.escorted
        if oursOnTile(civ.type) then
            table.insert(parts, civ.type .. " captured — it is yours")
        elseif civ.retreats and unit:GetX() == tx and unit:GetY() == ty then
            table.insert(parts, civ.type .. " was not captured — it retreated to its owner's nearest city")
        end
    end
    return table.concat(parts, " | ")
end

-- Why an attack order from an adjacent tile was not carried out. The engine
-- has no call for what entering a tile costs a unit, so only the facts that
-- explain the failure are named, never a total: the terrain cost (the tile's
-- own, without the river, roads and the unit's abilities) when it alone is
-- more than the unit has left, and a river crossing.
local function queuedReason(unit, target)
    local x, y = unit:GetX(), unit:GetY()
    local moves, maxMoves = unit:GetMovesRemaining(), unit:GetMaxMoves()
    local at = string.format("Your unit is at (%d,%d) with %g of %g movement points left", x, y, moves, maxMoves)
    local cost = target:GetMovementCost()
    local river = Map.GetPlot(x, y):IsRiverCrossingToPlot(target)
    if moves >= maxMoves then
        -- A unit that has not moved can always enter an adjacent tile, so
        -- movement should not be the cause.
        attackRulesTrace("attack order of unit " .. unitId .. " to " .. where .. " still queued at full movement (terrain cost "
            .. tostring(cost) .. ", river " .. tostring(river) .. ")")
        return "the attack did NOT happen: the game kept the order waiting for an unknown reason. " .. at .. "."
    end
    local why = ""
    if river then
        why = " The tile's terrain costs " .. cost .. ", and crossing the river to it costs extra."
    elseif cost > moves then
        why = " The tile's terrain costs " .. cost .. "."
    end
    return "the attack did NOT happen: not enough movement. " .. at .. ", too few to enter " .. where .. " this turn." .. why
end

local function report(before)
    local unit = mcpOwnUnit(unitId)
    local head = before.text .. "\n  Post-combat: "
    local targetPlot = Map.GetPlot(tx, ty)
    local queued = unit ~= nil and UnitManager.GetQueuedDestination(unit) == targetPlot:GetIndex()

    if before.cancelledBecause ~= nil then
        -- The second call, after the queued order was cancelled.
        if not queued then
            return head .. before.cancelledBecause .. " The order was cancelled: attack again next turn, or choose another target."
        end
        attackRulesTrace("queued order of unit " .. unitId .. " to " .. where .. " could not be cancelled")
        return head .. before.cancelledBecause .. " The order could not be confirmed as cancelled, so the unit may still carry it out on a later turn; cancel it with UNITCOMMAND_CANCEL if you do not want that."
    end

    local outcome = outcomeText(before, unit)
    if outcome ~= nil then return head .. outcome end
    if unit == nil then
        -- The attacker of a capture or a displacement is gone.
        return head .. "your unit is no longer on the map, and " .. before.civilian .. " was not taken."
    end

    local x, y = unit:GetX(), unit:GetY()
    local dist = Map.GetPlotDistance(x, y, tx, ty)
    if before.movesOnto and queued and dist == 1 then
        before.cancelledBecause = queuedReason(unit, targetPlot)
        UnitManager.RequestCommand(unit, UnitCommandTypes.CANCEL, {{}})
        return before
    end
    if before.movesOnto and dist > 1 then
        local why = "out of movement"
        if unit:GetMovesRemaining() > 0 and unit:HasMovedIntoZOC() then
            why = "in an enemy's zone of control, which it cannot move further in this turn"
        end
        local text = "attack did NOT land — your unit stopped at (" .. x .. "," .. y .. "), " .. dist
            .. " tiles from the target at " .. where .. ", " .. why .. "."
        if queued then
            text = text .. " The attack-move order stays queued and the unit will continue toward the target next turn; cancel it with UNITCOMMAND_CANCEL if you do not want that."
        end
        return head .. text
    end

    -- The order was accepted, nothing changed and nothing is queued. The
    -- cause is not known here, so none is guessed.
    attackRulesTrace("attack order accepted but nothing changed, unit " .. unitId .. " -> " .. where .. ": " .. before.text)
    local at = " Your unit is at (" .. x .. "," .. y .. "), " .. dist .. " tile(s) from the target."
    if before.civilian ~= nil then
        return head .. "the move did NOT complete — " .. before.civilian .. " was not taken." .. at
            .. " The game may have dropped the order, or movement rules prevented entering the tile."
    end
    return head .. "Combat could not resolve: the game accepted the order but no damage landed on either side." .. at
        .. " The game may have dropped the order (an attack it does not allow). Check the unit and the target in the game state before attacking again."
end
