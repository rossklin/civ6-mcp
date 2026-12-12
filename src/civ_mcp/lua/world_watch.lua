---@diagnostic disable: lowercase-global
-- World watch: what changed since the last time this ran (GameCore context).
--
-- This file is a TEMPLATE loaded by build_world_watch_query() in units.py.
--   __MCP_SENTINEL_TAG__  the response sentinel (see _helpers.SENTINEL)
--
-- Compares the local player's visibility and units against the baseline kept
-- in the persistent global __civmcp_watch, then makes the current state the
-- new baseline. Run before and after a command batch, it reports what the
-- batch changed, whichever command caused it; what lands late is reported by
-- the next run. Diffing inside the game means no sight range has to be
-- assumed.
--
-- Emits:
--   WATCH_NONE              no usable baseline (first run of this turn for
--                           this player, or the Lua state was recycled);
--                           nothing else is emitted
--   VIS_NEW|x,y;x,y;...     plots revealed for the first time
--   VIS_UNITS|x,y;...       plots that were already explored but only now
--                           came into view AND hold a foreign unit
--   UNIT_NEW|id|TYPE|x|y    one line per unit of ours that is new
--   UNIT_LOST|id|TYPE|x|y   one line per unit of ours that is gone, with the
--                           position the baseline had for it
--   MET_NEW|pid|MAJOR       one line per player met since the baseline; MINOR
--                           for a city-state
-- Either VIS list may be empty ("VIS_NEW|"). Keying on the plot's visibility
-- CHANGE means a foreign unit is reported once, when its plot comes into
-- view, and not again while it stays in view.
local me = Game.GetLocalPlayer()
if me == nil or me < 0 or not Players[me] or not PlayersVisibility[me] then
    print("WATCH_NONE")
    print("__MCP_SENTINEL_TAG__")
    return
end
local turn = Game.GetCurrentGameTurn()
local vis = PlayersVisibility[me]
local snap = __civmcp_watch
local valid = snap ~= nil and snap.player == me and snap.turn == turn

-- Plots holding a foreign unit, by plot index (only needed for a diff).
local foreign = {}
if valid then
    for pid = 0, 63 do
        if pid ~= me and Players[pid] and Players[pid]:IsAlive() then
            local units = Players[pid]:GetUnits()
            if units then
                for _, u in units:Members() do
                    local p = Map.GetPlot(u:GetX(), u:GetY())
                    if p then foreign[p:GetIndex()] = true end
                end
            end
        end
    end
end

local rev, seen = {}, {}
local newTiles, unitTiles = {}, {}
for idx = 0, Map.GetPlotCount() - 1 do
    local p = Map.GetPlotByIndex(idx)
    local x, y = p:GetX(), p:GetY()
    if vis:IsRevealed(x, y) then
        rev[idx] = true
        local visible = vis:IsVisible(x, y)
        if visible then seen[idx] = true end
        if valid then
            if not snap.rev[idx] then
                newTiles[#newTiles + 1] = x .. "," .. y
            elseif visible and foreign[idx] and not snap.seen[idx] then
                unitTiles[#unitTiles + 1] = x .. "," .. y
            end
        end
    end
end

-- Our units that are on the map, by id.
local units = {}
for _, u in Players[me]:GetUnits():Members() do
    local x, y = u:GetX(), u:GetY()
    if x ~= -9999 then
        local info = GameInfo.Units[u:GetType()]
        units[u:GetID()] = { type = info and info.UnitType or "UNKNOWN", x = x, y = y }
    end
end

-- The players we have met, by id: "MAJOR" for a civilization, "MINOR" for a
-- city-state. Barbarians and the Free Cities player (62) are left out. nil
-- when the scan failed, so that a failure is never read as "met nobody".
local met = {}
local okMet, errMet = pcall(function()
    local diplo = Players[me]:GetDiplomacy()
    for pid = 0, 61 do
        local p = Players[pid]
        if pid ~= me and p and p:IsAlive() and not p:IsBarbarian() and diplo:HasMet(pid) then
            met[pid] = p:IsMajor() and "MAJOR" or "MINOR"
        end
    end
end)
if not okMet then
    met = nil
    print("MCP_TRACE|world_watch|met scan failed: " .. tostring(errMet))
end

__civmcp_watch = { player = me, turn = turn, rev = rev, seen = seen, units = units, met = met }

if not valid then
    print("WATCH_NONE")
    print("__MCP_SENTINEL_TAG__")
    return
end
print("VIS_NEW|" .. table.concat(newTiles, ";"))
print("VIS_UNITS|" .. table.concat(unitTiles, ";"))
-- A baseline written before this scan existed has no met table.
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
for id, u in pairs(snap.units) do
    if not units[id] then
        print("UNIT_LOST|" .. id .. "|" .. u.type .. "|" .. u.x .. "|" .. u.y)
    end
end
print("__MCP_SENTINEL_TAG__")
