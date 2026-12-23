---@diagnostic disable: lowercase-global
-- Game feedback log: installer + reader (InGame context).
--
-- This file is a TEMPLATE loaded by build_effect_log_query() in effects.py.
-- Tags substituted before the Lua is sent to the game:
--   __SINCE_SEQ__          -> list entries with a higher sequence number;
--                             -1 lists nothing (only reports the sequence)
--   __MCP_SENTINEL_TAG__   -> the response sentinel (see _helpers.SENTINEL)
--
-- The game tells a human what an action did in three ways, and each is an
-- engine event we can listen to (live-verified, see
-- docs/engine-and-project-notes.md):
--   N  Events.NotificationAdded  - the icons on the right of the screen
--   S  Events.StatusMessage      - the auto-closing popups ("You received 58
--                                  Faith in plunder from your pillaging.")
--   F  Events.WorldTextMessage   - the text floating over a tile ("+40 Gold",
--                                  "-36", "+1 New Population")
-- A fourth listener records something the game shows a human only through
-- the city banner and the "Choose Production" notification:
--   P  Events.CityProductionCompleted - a city finished a unit, building,
--                                       district or project
-- The listeners append to the persistent global __MCP_fx with a monotonic
-- sequence number. Callers remember the last sequence they saw and ask for
-- what is newer. A save load recycles the Lua state, so every call installs
-- the listeners again when the global is gone.
--
-- Two different players matter here and must not be confused:
--   * The listeners run for every player's turn. They record the REAL local
--     player with Game["GetLocalPlayer"](), a spelling the seat perspective
--     rewrite (connection.apply_perspective) does not touch.
--   * The reader below uses the plain call, which the rewrite binds to the
--     seat that is asking. It lists only what that seat may see:
--       N  notifications addressed to the seat's player
--       S  popups raised while the seat was the local player. A popup is
--          worded for whoever is local ("Your Warrior attacked an enemy
--          Warrior"), so another player's popup would read backwards.
--       F  floating text on a tile the seat could see when it appeared
--       P  production completed in one of the seat's own cities
--
-- Emits  FX_SEQ|<last sequence>
--        FX|seq|turn|kind|x|y|text|a|b      (x,y are -1 unless kind is F)
--           N: a = notification type name, b = summary text
--           F: a = what the text belongs to:
--                unit damage or healing      "your Warrior"
--                district damage or healing  "Cree Tula City Center"
--                anything else: the units on the tile, and the city if it is
--                a city center  "your Warrior, your Ur City Center"
--           P: text = "Sippar completed production of DISTRICT_ENCAMPMENT"

-- Raise this when the listeners change: a game that still has the old ones
-- installed then replaces them on the next call.
local FX_VERSION = 5
local FX_CAP = 300

if __MCP_fx == nil or __MCP_fx.version ~= FX_VERSION then
    local oldSeq = 0
    if __MCP_fx then
        oldSeq = __MCP_fx.seq or 0
        for name, fn in pairs(__MCP_fx.handlers or {}) do
            pcall(function() Events[name].Remove(fn) end)
        end
    end
    __MCP_fx = {
        version = FX_VERSION, seq = oldSeq, log = {}, seenNotes = {}, handlers = {},
        pendingDamage = {},
    }

    local realLocalPlayer = Game["GetLocalPlayer"]

    local function clean(s)
        if s == nil then return "" end
        return (tostring(s):gsub("|", "/"):gsub("[\r\n]+", " "))
    end

    local function push(entry)
        local fx = __MCP_fx
        fx.seq = fx.seq + 1
        entry.seq = fx.seq
        entry.turn = Game.GetCurrentGameTurn()
        fx.log[#fx.log + 1] = entry
        while #fx.log > FX_CAP do table.remove(fx.log, 1) end
    end

    -- A handler that raises would be reported by the engine on every event,
    -- so each body runs in pcall and logs its own failure once per kind.
    local function guarded(kind, body)
        return function(...)
            local ok, err = pcall(body, ...)
            if not ok and not __MCP_fx["warned" .. kind] then
                __MCP_fx["warned" .. kind] = true
                print("MCP_TRACE|effect_log|" .. kind .. " handler failed: " .. tostring(err))
            end
        end
    end

    local handlers = {}

    -- The engine re-adds every open notification at the start of a turn, so
    -- each (player, id) pair is logged once.
    handlers.NotificationAdded = guarded("N", function(playerID, notificationID)
        local key = tostring(playerID) .. ":" .. tostring(notificationID)
        if __MCP_fx.seenNotes[key] then return end
        local entry = NotificationManager.Find(playerID, notificationID)
        if entry == nil then return end
        __MCP_fx.seenNotes[key] = true
        push({
            kind = "N",
            player = playerID,
            text = clean(entry:GetMessage()),
            a = clean(entry:GetTypeName()),
            b = clean(entry:GetSummary()),
        })
    end)

    -- Gossip uses the same event with another type and is left out.
    handlers.StatusMessage = guarded("S", function(message, displayTime, statusType)
        if statusType ~= ReportingStatusTypes.DEFAULT then return end
        push({ kind = "S", player = realLocalPlayer(), text = clean(message) })
    end)

    -- Which unit a damage or heal number belongs to. The number floats up a
    -- moment after the HP change, and by then the tile may hold someone
    -- else: a unit killed in melee is gone and its killer stands there
    -- (seen live: "-36" on our dead warrior's tile was labelled with the
    -- Cree warrior that had moved in). This event fires first, while the
    -- unit is still on its tile, so it is remembered here per tile and
    -- picked up by the floating text that shows the same number.
    handlers.UnitDamageChanged = guarded("D", function(playerID, unitID, newDamage, oldDamage)
        local player = Players[playerID]
        local unit = player and player:GetUnits():FindID(unitID)
        if unit == nil then return end
        local key = unit:GetX() .. "," .. unit:GetY()
        local pending = __MCP_fx.pendingDamage
        pending[key] = pending[key] or {}
        local list = pending[key]
        list[#list + 1] = {
            amount = math.abs(newDamage - oldDamage),
            turn = Game.GetCurrentGameTurn(),
            owner = unit:GetOwner(),
            type = unit:GetType(),
        }
        while #list > 8 do table.remove(list, 1) end
    end)

    -- The number in a floating text, without its sign and color markup.
    local function floaterAmount(text)
        local digits = tostring(text):gsub("%b[]", ""):match("%d+")
        return digits and tonumber(digits)
    end

    -- True for the damage or healing of a district. The game words it
    -- differently from a unit's: "-36 Health" (garrison) and "-79 Defenses"
    -- (walls) against a bare "-36". CityBannerManager.lua builds it from
    -- these texts, so comparing with them works in every game language.
    local DISTRICT_FLOATERS = {
        "LOC_WORLD_DISTRICT_GARRISON_DAMAGE_DECREASE_FLOATER",
        "LOC_WORLD_DISTRICT_GARRISON_DAMAGE_INCREASE_FLOATER",
        "LOC_WORLD_DISTRICT_DEFENSE_DAMAGE_DECREASE_FLOATER",
        "LOC_WORLD_DISTRICT_DEFENSE_DAMAGE_INCREASE_FLOATER",
    }
    local function isDistrictFloater(text)
        local amount = floaterAmount(text)
        if amount == nil then return false end
        for _, key in ipairs(DISTRICT_FLOATERS) do
            if text == Locale.Lookup(key, amount) or text == Locale.Lookup(key, -amount) then
                return true
            end
        end
        return false
    end

    -- The district on a tile as { owner, name, cityCenter }, or nil when there
    -- is none. A failed lookup only costs the label, not the entry.
    local function districtAt(x, y)
        local found = nil
        local ok, err = pcall(function()
            local district = CityManager.GetDistrictAt(x, y)
            if district == nil then return end
            local info = GameInfo.Districts[district:GetType()]
            local city = district:GetCity()
            found = {
                owner = city:GetOwner(),
                name = Locale.Lookup(city:GetName()) .. " " .. Locale.Lookup(info.Name),
                cityCenter = info.CityCenter == true,
            }
        end)
        if not ok then
            print("MCP_TRACE|effect_log|district lookup failed at " .. x .. "," .. y .. ": " .. tostring(err))
        end
        return found
    end

    -- The remembered unit for a damage number on this tile, if there is one
    -- from this turn. No floating text is raised for a unit the local player
    -- cannot see, so records can be left over; older turns' are dropped.
    local function takeDamagedUnit(x, y, text)
        local list = __MCP_fx.pendingDamage[x .. "," .. y]
        if list == nil then return nil end
        local amount = floaterAmount(text)
        local turn = Game.GetCurrentGameTurn()
        for i = #list, 1, -1 do
            if list[i].turn ~= turn then table.remove(list, i) end
        end
        for i, rec in ipairs(list) do
            if rec.amount == amount then
                table.remove(list, i)
                return rec
            end
        end
        return nil
    end

    -- Who can see the tile, and what the text belongs to, are recorded now:
    -- by the time the log is read the unit may have moved or died.
    --
    -- Damage and healing are labelled with the one thing they belong to. For
    -- any other text the event does not say whether it is about a unit or the
    -- city (religious pressure is the city's, XP the unit's), so on a city
    -- center both are listed.
    handlers.WorldTextMessage = guarded("F", function(messageType, delay, x, y, text, visibility, targetID)
        local vis = {}
        for _, pid in ipairs(PlayerManager.GetAliveMajorIDs()) do
            local pv = PlayersVisibility[pid]
            if pv and pv:IsVisible(x, y) then vis[pid] = true end
        end
        local units = {}
        local district = nil
        local damaged = nil
        local isDamage = messageType == EventSubTypes.DAMAGE
        local ofDistrict = isDamage and isDistrictFloater(text)
        if ofDistrict then
            district = districtAt(x, y)
            if district == nil then
                print("MCP_TRACE|effect_log|no district at " .. x .. "," .. y .. " for: " .. clean(text))
            end
        elseif isDamage then
            damaged = takeDamagedUnit(x, y, text)
        else
            district = districtAt(x, y)
            if district and not district.cityCenter then district = nil end
        end
        if damaged then
            units[1] = { owner = damaged.owner, type = damaged.type }
        elseif not ofDistrict then
            -- Every map layer: Units.GetUnitsInPlot only returns the default
            -- layer and misses religious units and traders (live-verified
            -- T53), which is where theological combat floaters appear.
            for _, u in ipairs(Units.GetUnitsInPlotLayerID(x, y, MapLayers.ANY) or {}) do
                units[#units + 1] = { owner = u:GetOwner(), type = u:GetType() }
            end
        end
        push({
            kind = "F", x = x, y = y, text = clean(text), target = targetID,
            vis = vis, units = units, district = district,
        })
    end)

    -- A city finished what it was producing. This is the only reliable
    -- sign of it: a queue that changed proves nothing, because the engine
    -- also empties the queue without finishing the item (live-verified T55:
    -- an enemy unit stepped on a district under construction; the queue was
    -- emptied and this event did not fire, nor any other production event).
    -- The event fires for every player's cities; the reader filters.
    -- All four orderType values were seen live. `canceled` was
    -- false in every event seen.
    local ORDER_ITEMS = {
        [0] = { "Units", "UnitType" },
        [1] = { "Buildings", "BuildingType" },
        [2] = { "Districts", "DistrictType" },
        [3] = { "Projects", "ProjectType" },
    }
    handlers.CityProductionCompleted = guarded("P", function(playerID, cityID, orderType, itemIndex, canceled)
        -- The engine raises it twice for a district (seen live). A unit can
        -- really be finished twice in a turn (two chops), so those all count.
        if orderType ~= 0 then
            local key = table.concat({
                tostring(playerID), tostring(cityID), tostring(orderType),
                tostring(itemIndex), tostring(Game.GetCurrentGameTurn()),
            }, ":")
            if __MCP_fx.lastProduction == key then return end
            __MCP_fx.lastProduction = key
        end
        local item = "item " .. tostring(itemIndex) .. " (order type " .. tostring(orderType) .. ")"
        local spec = ORDER_ITEMS[orderType]
        local row = spec and GameInfo[spec[1]][itemIndex]
        if row then item = row[spec[2]] end
        local cityName = "city " .. tostring(cityID)
        local player = Players[playerID]
        local city = player and player:GetCities():FindID(cityID)
        if city then cityName = Locale.Lookup(city:GetName()) end
        local text = cityName .. " completed production of " .. item
        if canceled then text = cityName .. ": production of " .. item .. " was canceled" end
        push({ kind = "P", player = playerID, text = clean(text) })
    end)

    for name, fn in pairs(handlers) do
        Events[name].Add(fn)
    end
    __MCP_fx.handlers = handlers
    print("MCP_TRACE|effect_log|installed|version=" .. FX_VERSION)
end

local fx = __MCP_fx
local me = Game.GetLocalPlayer()
local since = __SINCE_SEQ__
local listing = since >= 0
-- A caller whose sequence is ahead of ours last read a Lua state that has
-- since been recycled (save load). Everything in the new log is new to it.
if since > fx.seq then since = 0 end

-- "your <name>" or "Cree <name>"
local function ownedLabel(ownerID, name)
    if ownerID == me then return "your " .. name end
    local owner = "P" .. tostring(ownerID)
    pcall(function()
        local cfg = PlayerConfigurations[ownerID]
        local desc = cfg and cfg:GetCivilizationShortDescription()
        if desc then owner = Locale.Lookup(desc) end
    end)
    return owner .. " " .. name
end

local function unitLabel(u)
    local name = "unit"
    pcall(function()
        local info = GameInfo.Units[u.type]
        if info and info.Name then name = Locale.Lookup(info.Name) end
    end)
    return ownedLabel(u.owner, name)
end

if listing then
    for _, e in ipairs(fx.log) do
        if e.seq > since then
            local keep, x, y, a, b = false, -1, -1, e.a or "", e.b or ""
            if e.kind == "N" or e.kind == "S" or e.kind == "P" then
                keep = (e.player == me)
            elseif e.kind == "F" then
                keep = (e.vis[me] == true) and (e.target == -1 or e.target == me)
                x, y = e.x, e.y
                local labels = {}
                for _, u in ipairs(e.units) do labels[#labels + 1] = unitLabel(u) end
                if e.district then
                    labels[#labels + 1] = ownedLabel(e.district.owner, e.district.name)
                end
                a = (table.concat(labels, ", "):gsub("|", "/"))
            end
            if keep then
                print("FX|" .. e.seq .. "|" .. e.turn .. "|" .. e.kind .. "|" .. x .. "|" .. y
                    .. "|" .. e.text .. "|" .. a .. "|" .. b)
            end
        end
    end
end
print("FX_SEQ|" .. fx.seq)
print("__MCP_SENTINEL_TAG__")
