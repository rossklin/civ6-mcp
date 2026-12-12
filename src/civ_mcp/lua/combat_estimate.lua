-- Combat estimate for one of our units against any tile in view (InGame
-- context).
--
-- This file is a TEMPLATE loaded by build_combat_estimate_query() in
-- units.py. Tags substituted before the Lua is sent to the game:
--   __MCP_SENTINEL_TAG__    -> the response sentinel (see _helpers.SENTINEL)
--   LUA_ATTACK_RULES tag    -> the shared attack rules (attack_rules.lua with
--                           the occupancyClass helper, see
--                           _helpers.lua_attack_rules). Not spelled with its
--                           double underscores here: the multi-line snippet
--                           would be substituted into this comment and
--                           break the script.
--   __UNIT_ID__             -> engine unit id (UnitManager.GetUnit key)
--   __TARGET_X__            -> target tile X
--   __TARGET_Y__            -> target tile Y
--
-- The Units section (units.lua) lists a target with the engine's estimate
-- only when the unit can attack it right now. This script gives the same
-- token for a tile of the caller's choice, through the same shared rules
-- (attackProfile, classifyAttackTile, attackTargetToken), so the two cannot
-- disagree about what the unit engages on a tile or how the fight is
-- simulated. Nothing is ordered. What differs from the listing:
--
--   * no movement, range, line-of-sight or CanStartOperation gate: whether
--     and when the attack can be made is left to the agent, since it cannot
--     be told reliably for a target that is still some moves away.
--   * no war gate (classifyAttackTile with includePeaceful): a unit or
--     district of a player we are at peace with can be evaluated before a
--     war is declared. The reply then says so (at_peace:<owner>).
--   * no capture targets: an unescorted civilian is not fought, so there is
--     nothing to estimate.
--
-- The tile must be in view and a unit on it must be one we can see; that is
-- part of the shared rules.
--
-- Prints one line
--   EST|<unit type>|<x>,<y>|<hp>/<max>|<distance>|<owner name>|<relation>|<token>
-- with relation one of war | at_peace | theological (which needs no war),
-- or one ERR: line. The body runs in a function so every early exit still
-- reaches the sentinel print.

__LUA_ATTACK_RULES__

local function ownerName(pid)
    if pid == 63 then return "Barbarians" end
    local name = "player " .. pid
    local ok, err = pcall(function()
        local cfg = PlayerConfigurations[pid]
        -- Locale.Lookup raises on nil
        local key = cfg and cfg:GetCivilizationShortDescription() or nil
        if key ~= nil then name = tostring(Locale.Lookup(key)):gsub("[|~;,]", " ") end
    end)
    if not ok then attackRulesTrace("owner name lookup failed for player " .. pid .. ": " .. tostring(err)) end
    return name
end

local function estimate()
    local me = Game.GetLocalPlayer()
    local unit = UnitManager.GetUnit(me, __UNIT_ID__)
    -- The engine resolves an id by its low bits only (GetUnit(me, 0) returns
    -- the unit whose real id is 589824), so the result's id must be checked.
    if unit == nil or unit:GetID() ~= __UNIT_ID__ then
        print("ERR:UNIT_NOT_FOUND|You have no unit with id __UNIT_ID__. Use the [id:N] value shown for the unit in the Units section of get_full_game_state.")
        return
    end
    local tx, ty = __TARGET_X__, __TARGET_Y__
    local where = "(" .. tx .. "," .. ty .. ")"
    local ux, uy = unit:GetX(), unit:GetY()
    local dist = Map.GetPlotDistance(ux, uy, tx, ty)
    if dist < 1 then
        print("ERR:SELF_TARGET|Target tile is the unit's own tile.")
        return
    end

    local prof = attackProfile(unit)
    local aName = prof.entry and prof.entry.UnitType or "UNKNOWN"
    if prof.cs <= 0 and not prof.firesRanged and not prof.isReligious then
        print("ERR:NOT_COMBAT_UNIT|" .. aName .. " cannot attack: it has no combat, ranged or bombard strength and is not a religious unit.")
        return
    end

    local tile = classifyAttackTile(me, tx, ty, prof.isReligious, true)
    if not tile.visible then
        print("ERR:NOT_VISIBLE|" .. where .. " is not in view (or not on the map), so what stands there is unknown. Only tiles you can currently see can be evaluated.")
        return
    end
    if tile.kind == nil then
        -- Nothing this unit would fight there; say what is.
        if prof.isReligious then
            print("ERR:NO_TARGET|Religious units fight only other religious units (theological combat). There is none in view at " .. where .. ".")
        elseif tile.sawRel ~= nil and tile.civ == nil then
            print("ERR:RELIGIOUS_TARGET|" .. tile.sawRel.type .. " at " .. where .. " is a religious unit. Military units cannot attack it: use an apostle or inquisitor for theological combat, or unit_action UNITCOMMAND_CONDEMN_HERETIC.")
        elseif tile.civ ~= nil and tile.civ.retreats then
            print("ERR:CIVILIAN_TARGET|" .. tile.civ.type .. " at " .. where .. " is an unescorted civilian, so there is no combat to estimate. It cannot be captured: at war, a unit with melee strength that moves onto the tile sends it back to its owner's nearest city.")
        elseif tile.civ ~= nil then
            print("ERR:CIVILIAN_TARGET|" .. tile.civ.type .. " at " .. where .. " is an unescorted civilian, so there is no combat to estimate. At war, a unit with melee strength captures it by moving onto the tile.")
        elseif tile.trader ~= nil then
            print("ERR:TRADER_TARGET|" .. tile.trader.type .. " at " .. where .. " is a trader. It cannot be attacked: at war, its route is plundered with unit_action UNITCOMMAND_PLUNDER_TRADE_ROUTE.")
        else
            print("ERR:NO_TARGET|No foreign military unit or defensible district is in view at " .. where .. ".")
        end
        return
    end

    local tok, blockCode, blockMsg = attackTargetToken(unit, prof, tile, tx, ty)
    if tok == nil and blockCode ~= nil then
        -- An attack this unit can never make (land and sea rules, or the
        -- engine's CanAttackTarget): no estimate, the reason instead.
        print("ERR:" .. blockCode .. "|" .. blockMsg)
        return
    end
    if tok == nil then
        -- Only a religious attacker gets no token (see attackTargetToken).
        print("ERR:NOT_THEOLOGICAL|The game does not resolve " .. aName .. " against " .. tile.target.type .. " at " .. where .. " as theological combat, so there is no estimate. Only religious units that can start theological combat (such as apostles) get one; the game may also have been busy.")
        return
    end

    local relation = "war"
    if tile.kind == "theological" then
        relation = "theological"
    elseif not tile.targetHostile then
        relation = "at_peace"
    end
    local aMax = unit:GetMaxDamage()
    print("EST|" .. aName .. "|" .. ux .. "," .. uy .. "|" .. (aMax - unit:GetDamage()) .. "/" .. aMax
        .. "|" .. dist .. "|" .. ownerName(tile.targetOwner) .. "|" .. relation .. "|" .. tok)
end

local ok, err = pcall(estimate)
if not ok then print("ERR:ESTIMATE_FAILED|" .. (tostring(err):gsub("|", "/"))) end
print("__MCP_SENTINEL_TAG__")
