---@diagnostic disable: lowercase-global
-- World watch: what changed since the last time this ran (GameCore context).
--
-- This file is a TEMPLATE loaded by build_world_watch_query() in units.py.
--   __MCP_SENTINEL_TAG__  the response sentinel (see _helpers.SENTINEL)
--   __MCP_BASELINE_ONLY__ true to record a baseline if the player has none and
--                         do nothing otherwise (handoff.install_world_baseline
--                         runs this with the server's other installs, so that
--                         a player's first read has something to compare with)
--
-- Compares the local player's view of the world against the baseline kept
-- for that player in the persistent global __civmcp_changes, then makes the
-- current state the new baseline. The baseline lasts across turns, so the
-- first run of a turn reports what happened since the player's last run on
-- its previous turn (the other players' turns, the turn rollover). Run before
-- and after a command batch, it reports what the batch changed, whichever
-- command caused it. Diffing inside the game means no sight range has to be
-- assumed. Read by change_tracker.py.
--
-- Emits:
--   WATCH_NONE|recorded     no baseline for this player yet (first run, or
--                           the Lua state was recycled by a save load), so
--                           one was recorded; nothing else is emitted
--   WATCH_NONE|kept         baseline only: there is one already
--   WATCH_NONE|no player    there is no such player; nothing was recorded
--   VIS_NEW|x,y;x,y;...     plots revealed for the first time
--   VIS_UNITS|x,y;...       plots holding a hostile unit (at war with us, a
--                           barbarian or a free city's) that was not in view at
--                           the last run; plots already in VIS_NEW are left out
--   VIS_NEUTRAL|x,y;...     the same for every other foreign unit, without the
--                           plots in the two lists above. Always empty when the
--                           baseline is from an earlier turn: the neutral units
--                           that moved during the other players' turns are too
--                           many to be news
--   UNIT_NEW|id|TYPE|x|y    one line per unit of ours that is new
--   MET_NEW|pid|MAJOR       one line per player met since the baseline; MINOR
--                           for a city-state
--   TXT|text                a finished report line: units lost, hostile units
--                           gone from view, HP changes of our units, cities
--                           founded, lost, grown or shrunk, techs and civics
--                           completed
--   MCP_TRACE|world_watch|  a scan that failed; its part is left out
-- Any VIS list may be empty ("VIS_NEW|").
local me = Game.GetLocalPlayer()
if me == nil or me < 0 or not Players[me] or not PlayersVisibility[me] then
    print("WATCH_NONE|no player")
    print("__MCP_SENTINEL_TAG__")
    return
end
local player = Players[me]
local vis = PlayersVisibility[me]
if __civmcp_changes == nil then __civmcp_changes = {} end
local snap = __civmcp_changes[me]
local baselineOnly = __MCP_BASELINE_ONLY__
if baselineOnly and snap then
    print("WATCH_NONE|kept")
    print("__MCP_SENTINEL_TAG__")
    return
end
local turn = Game.GetCurrentGameTurn()

local function loc(key)
    if key == nil then return "" end
    return Locale.Lookup(key)
end

local function sortedKeys(t)
    local keys = {}
    for k in pairs(t) do keys[#keys + 1] = k end
    table.sort(keys)
    return keys
end

local function trace(what, err)
    print("MCP_TRACE|world_watch|" .. what .. " failed: " .. tostring(err))
end

-- Revealed plots, by plot index.
local rev = {}
local newTiles, newSet = {}, {}
for idx = 0, Map.GetPlotCount() - 1 do
    local p = Map.GetPlotByIndex(idx)
    local x, y = p:GetX(), p:GetY()
    if vis:IsRevealed(x, y) then
        rev[idx] = true
        if snap and not snap.rev[idx] then
            local key = x .. "," .. y
            newTiles[#newTiles + 1] = key
            newSet[key] = true
        end
    end
end

-- Foreign units in view, by "owner:id": every unit of another player that
-- stands on a visible plot. Hostile are those of barbarians, free cities
-- (player 62) and players we are at war with; neutral are all others, allies
-- and city-states included. GameCore has no IsUnitVisible, so a stealth unit
-- counts as in view here; change_tracker.py drops a tile the InGame describer
-- shows no foreign unit on. Both are nil when the scan failed, so that a
-- failure is never read as "nothing in view".
local hostile, neutral = {}, {}
local okF, errF = pcall(function()
    local diplo = player:GetDiplomacy()
    for pid = 0, 63 do
        local p = Players[pid]
        local pUnits = pid ~= me and p and p:IsAlive() and p:GetUnits()
        if pUnits then
            local isHostile = pid >= 62 or p:IsBarbarian() or diplo:IsAtWarWith(pid)
            local inView = isHostile and hostile or neutral
            local owner = "Barbarian"
            if not p:IsBarbarian() then
                local cfg = PlayerConfigurations[pid]
                owner = cfg and loc(cfg:GetCivilizationShortDescription()) or ("player " .. pid)
            end
            for _, u in pUnits:Members() do
                local x, y = u:GetX(), u:GetY()
                if x ~= -9999 and vis:IsVisible(x, y) then
                    local info = GameInfo.Units[u:GetType()]
                    inView[pid .. ":" .. u:GetID()] = {
                        pid = pid, id = u:GetID(), owner = owner,
                        type = info and info.UnitType or "UNKNOWN", x = x, y = y,
                    }
                end
            end
        end
    end
end)
if not okF then
    hostile, neutral = nil, nil
    trace("foreign unit scan", errF)
end

-- Our units that are on the map, by id.
local units = {}
for _, u in player:GetUnits():Members() do
    local x, y = u:GetX(), u:GetY()
    if x ~= -9999 then
        local info = GameInfo.Units[u:GetType()]
        units[u:GetID()] = {
            type = info and info.UnitType or "UNKNOWN", x = x, y = y,
            hp = u:GetMaxDamage() - u:GetDamage(), maxHp = u:GetMaxDamage(),
        }
    end
end

-- Our cities, by id.
local cities = {}
local okC, errC = pcall(function()
    for _, c in player:GetCities():Members() do
        cities[c:GetID()] = { name = loc(c:GetName()), pop = c:GetPopulation(), x = c:GetX(), y = c:GetY() }
    end
end)
if not okC then
    cities = nil
    trace("city scan", errC)
end

-- Techs and civics we have, by "T"/"C" .. index, with their names.
local done = {}
local okD, errD = pcall(function()
    local techs, culture = player:GetTechs(), player:GetCulture()
    for row in GameInfo.Technologies() do
        if techs:HasTech(row.Index) then done["T" .. row.Index] = loc(row.Name) end
    end
    for row in GameInfo.Civics() do
        if culture:HasCivic(row.Index) then done["C" .. row.Index] = loc(row.Name) end
    end
end)
if not okD then
    done = nil
    trace("tech and civic scan", errD)
end

-- The players we have met, by id: "MAJOR" for a civilization, "MINOR" for a
-- city-state. Barbarians and the Free Cities player (62) are left out.
local met = {}
local okMet, errMet = pcall(function()
    local diplo = player:GetDiplomacy()
    for pid = 0, 61 do
        local p = Players[pid]
        if pid ~= me and p and p:IsAlive() and not p:IsBarbarian() and diplo:HasMet(pid) then
            met[pid] = p:IsMajor() and "MAJOR" or "MINOR"
        end
    end
end)
if not okMet then
    met = nil
    trace("met scan", errMet)
end

-- A baseline recorded at install is usually from another player's turn, within
-- the same game turn. Without its turn, the neutral units that move before
-- this player's own turn are not reported, as after any other read.
__civmcp_changes[me] = {
    turn = not baselineOnly and turn or nil, rev = rev, hostile = hostile, neutral = neutral, units = units,
    cities = cities, done = done, met = met,
}

if not snap then
    print("WATCH_NONE|recorded")
    print("__MCP_SENTINEL_TAG__")
    return
end

-- Foreign units that came into view, by plot. A plot is listed once: as newly
-- revealed, else as holding a hostile unit, else as holding a neutral one.
local listed = {}
for xy in pairs(newSet) do listed[xy] = true end
local function plotsOfNew(inView, wasInView)
    local plots = {}
    for _, key in ipairs(sortedKeys(inView)) do
        local xy = inView[key].x .. "," .. inView[key].y
        if not wasInView(key) and not listed[xy] then
            plots[#plots + 1] = xy
            listed[xy] = true
        end
    end
    return plots
end

-- A unit that was in view as neutral is listed when its owner is now at war
-- with us; one that was in view as hostile is not listed when peace was made.
local hostileTiles, neutralTiles = {}, {}
if hostile and snap.hostile then
    hostileTiles = plotsOfNew(hostile, function(key) return snap.hostile[key] end)
    if snap.neutral and snap.turn == turn then
        neutralTiles = plotsOfNew(neutral, function(key)
            return snap.neutral[key] or snap.hostile[key]
        end)
    end
end
print("VIS_NEW|" .. table.concat(newTiles, ";"))
print("VIS_UNITS|" .. table.concat(hostileTiles, ";"))
print("VIS_NEUTRAL|" .. table.concat(neutralTiles, ";"))

if met and snap.met then
    for pid, kind in pairs(met) do
        if not snap.met[pid] then
            print("MET_NEW|" .. pid .. "|" .. kind)
        end
    end
end
for id, u in pairs(units) do
    if not snap.units[id] then
        print("UNIT_NEW|" .. id .. "|" .. u.type .. "|" .. u.x .. "|" .. u.y)
    end
end

-- Units of ours that left the map: killed, captured, disbanded or used up.
local lost = {}
for _, id in ipairs(sortedKeys(snap.units)) do
    if not units[id] then
        local u = snap.units[id]
        lost[#lost + 1] = "  " .. u.type .. " [id:" .. id .. "] (last recorded at (" .. u.x .. "," .. u.y .. "))"
    end
end
if #lost > 0 then
    print("TXT|Units no longer on the map:")
    for _, line in ipairs(lost) do print("TXT|" .. line) end
end

-- Hostile units that were in view and are not any more. A unit that is
-- still in view but no longer hostile (peace was made) is left out.
if hostile and snap.hostile then
    local gone = {}
    for _, key in ipairs(sortedKeys(snap.hostile)) do
        local h = snap.hostile[key]
        if not hostile[key] then
            local stillSeen = false
            local p = Players[h.pid]
            if p and p:IsAlive() then
                local u = p:GetUnits():FindID(h.id)
                if u and u:GetID() == h.id and u:GetX() ~= -9999 and vis:IsVisible(u:GetX(), u:GetY()) then
                    stillSeen = true
                end
            end
            if not stillSeen then
                gone[#gone + 1] = "  " .. h.owner .. " " .. h.type .. " [id:" .. h.id .. "] last seen at (" .. h.x .. "," .. h.y .. ")"
            end
        end
    end
    if #gone > 0 then
        print("TXT|Hostile units no longer in view (moved into fog, or destroyed):")
        for _, line in ipairs(gone) do print("TXT|" .. line) end
    end
end

-- HP changes of our units.
local hpLines = {}
for _, id in ipairs(sortedKeys(units)) do
    local u, b = units[id], snap.units[id]
    if b and b.hp ~= nil and b.hp ~= u.hp then
        hpLines[#hpLines + 1] = "  " .. u.type .. " [id:" .. id .. "] at (" .. u.x .. "," .. u.y .. "): HP " .. b.hp .. " -> " .. u.hp .. "/" .. u.maxHp
    end
end
if #hpLines > 0 then
    print("TXT|Unit HP changes:")
    for _, line in ipairs(hpLines) do print("TXT|" .. line) end
end

-- Our cities.
if cities and snap.cities then
    for _, id in ipairs(sortedKeys(cities)) do
        local c, b = cities[id], snap.cities[id]
        if not b then
            print("TXT|City founded or gained: " .. c.name .. " (id:" .. id .. ") at (" .. c.x .. "," .. c.y .. "), population " .. c.pop)
        elseif c.pop > b.pop then
            print("TXT|" .. c.name .. " grew to population " .. c.pop)
        elseif c.pop < b.pop then
            print("TXT|" .. c.name .. " shrank to population " .. c.pop)
        end
    end
    for _, id in ipairs(sortedKeys(snap.cities)) do
        if not cities[id] then
            local b = snap.cities[id]
            print("TXT|City lost: " .. b.name .. " (id:" .. id .. ") at (" .. b.x .. "," .. b.y .. ")")
        end
    end
end

-- Techs and civics completed.
if done and snap.done then
    for _, key in ipairs(sortedKeys(done)) do
        if not snap.done[key] then
            local kind = key:sub(1, 1) == "T" and "Research complete: " or "Civic complete: "
            print("TXT|" .. kind .. done[key])
        end
    end
end
print("__MCP_SENTINEL_TAG__")
