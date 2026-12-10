-- Ranged strikes of our city centers and encampments (InGame context).
--
-- This file is a TEMPLATE loaded by build_district_strikes_query() in
-- district_strikes.py. Tags substituted before the Lua is sent to the game:
--   __MCP_SENTINEL_TAG__    -> the response sentinel (see _helpers.SENTINEL)
--   LUA_ATTACK_RULES tag    -> the shared attack rules (attack_rules.lua with
--                           the occupancyClass helper, see
--                           _helpers.lua_attack_rules). Not spelled with its
--                           double underscores here: the multi-line snippet
--                           would be substituted into this comment and
--                           break the script.
--
-- Lists each of our districts that can strike right now, with its targets
-- and the engine's estimate for each. It is the counterpart of the attack
-- targets in units.lua, for attackers that are not units, and it uses the
-- shared rules that the city_attack command (city_attack.lua) uses, so what
-- is listed is what can be fired at:
--
--   * a district is listed when the engine lets it strike now
--     (strikeCanFire - the check behind the strike button on its banner);
--   * its targets are the tiles the engine marks as targets
--     (strikeTargetPlots - range, line of sight and "already fired" are the
--     engine's);
--   * on such a tile only a hostile military unit in view is a target
--     (classifyStrikeTile);
--   * the estimate is the UI's strike preview: the simulation with the
--     district as the attacker (attackTargetToken with strikeProfile).
--
-- Prints one line per district with at least one target:
--   STRIKE|<city id>|<city name>|<DISTRICT_ type>|<cc: 1 city center, 0 other>
--     |<x>,<y>|<ranged strength>|<target token>;<target token>...
-- The target tokens are the ones of the Units section (attackTargetToken).
-- A district that cannot strike, or has no target, prints nothing.

__LUA_ATTACK_RULES__

local me = Game.GetLocalPlayer()
local strikeProf = strikeProfile()
for _, a in ipairs(strikeAttackers(me)) do
    local ok, err = pcall(function()
        if not strikeCanFire(a) then return end
        local toks = {}
        for _, plotId in ipairs((strikeTargetPlots(a))) do
            local plot = Map.GetPlotByIndex(plotId)
            if plot ~= nil then
                local tx, ty = plot:GetX(), plot:GetY()
                local tile = classifyStrikeTile(me, tx, ty)
                if tile ~= nil then
                    local tok = attackTargetToken(a.district, strikeProf, tile, tx, ty)
                    if tok ~= nil then table.insert(toks, tok) end
                else
                    -- The engine marks the tile, but we see no hostile
                    -- military unit there. Not expected; worth knowing.
                    attackRulesTrace("strike target tile " .. tx .. "," .. ty .. " of " .. a.cityName .. " " .. a.type .. " has no hostile military unit in view")
                end
            end
        end
        if #toks == 0 then return end
        -- The strike strength the unit panel shows for the district
        -- (UnitPanel.lua ReadDistrictData).
        local strength = 0
        local okS, s = pcall(function() return a.district:GetAttackStrength() end)
        if okS and s ~= nil then
            strength = s
        else
            attackRulesTrace("GetAttackStrength failed for " .. a.cityName .. " " .. a.type .. ": " .. tostring(s))
        end
        print("STRIKE|" .. a.cityId .. "|" .. a.cityName .. "|" .. a.type
            .. "|" .. (a.isCityCenter and "1" or "0")
            .. "|" .. a.x .. "," .. a.y .. "|" .. strength
            .. "|" .. table.concat(toks, ";"))
    end)
    if not ok then
        attackRulesTrace("strike listing failed for " .. a.cityName .. " " .. a.type .. ": " .. tostring(err))
    end
end
print("__MCP_SENTINEL_TAG__")
