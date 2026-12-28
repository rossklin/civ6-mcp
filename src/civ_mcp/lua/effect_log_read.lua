-- Game feedback log: the reader (InGame context).
--
-- This file is a TEMPLATE loaded by build_effect_log_query() in effects.py.
--   __MCP_SENTINEL_TAG__   -> the response sentinel (see _helpers.SENTINEL)
--
-- Lists what effect_log.lua has logged since the calling seat's last read,
-- and moves the seat's place in the log (__MCP_fx.read) to its end. The place
-- is kept here, next to the log, so that a save load clears both and a server
-- restart neither. A seat's first read lists everything in the log.
--
-- Game.GetLocalPlayer() is bound to the seat that is asking
-- (connection.apply_perspective). Only what that seat may see is listed:
--   N  notifications addressed to the seat's player
--   S  popups raised while the seat was the local player. A popup is worded
--      for whoever is local ("Your Warrior attacked an enemy Warrior"), so
--      another player's popup would read backwards.
--   F  floating text on a tile the seat could see when it appeared
--   P  production completed in one of the seat's own cities
--
-- Emits  FX|seq|turn|kind|x|y|text|a|b[|blocking]
--           x,y are the tile of an F, or of an N that has a location, else -1
--           N: a = notification type name, b = summary text (which wonder was
--              completed and by whom). Only an N has the blocking field, the
--              notification's state at the time of the read:
--                CLOSED               resolved, dismissed or expired by now
--                NONE                 open, does not block the end of the turn
--                ENDTURN_BLOCKING_... open and blocks the end of the turn
--                UNKNOWN_<number>     the same, for a value with no name in
--                                     EndTurnBlockingTypes
--                ERR                  could not be read
--              The native UI splits on the same value: NotificationPanel.lua
--              only shows an icon in the list on the right when it is
--              NO_ENDTURN_BLOCKING, and ActionPanel.lua shows the others on
--              the main action button.
--           F: a = what the text belongs to:
--                unit damage or healing      "your Warrior"
--                district damage or healing  "Cree Tula City Center"
--                anything else: the units on the tile, and the city if it is
--                a city center  "your Warrior, your Ur City Center"
--           P: text = "Sippar completed production of DISTRICT_ENCAMPMENT"
--        FX_SEQ|<last sequence>   the script ran to its end
--        FX_MISSING               the listeners are not installed

local me = Game.GetLocalPlayer()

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

-- Whether a logged notification is still open, and what it blocks. Read now
-- and not when it was logged: one raised at the turn rollover can be resolved
-- before the seat gets to read the log.
local blockingNames = {}
for name, value in pairs(EndTurnBlockingTypes) do blockingNames[value] = name end

local function blockingState(notificationID)
    local state = "ERR"
    local ok, err = pcall(function()
        local entry = NotificationManager.Find(me, notificationID)
        if entry == nil or entry:IsDismissed() then
            state = "CLOSED"
            return
        end
        local blocking = entry:GetEndTurnBlocking()
        if blocking == nil or blocking == EndTurnBlockingTypes.NO_ENDTURN_BLOCKING then
            state = "NONE"
        else
            state = blockingNames[blocking] or ("UNKNOWN_" .. tostring(blocking))
        end
    end)
    if not ok then
        print("MCP_TRACE|effect_log|blocking type of notification "
            .. tostring(notificationID) .. " failed: " .. tostring(err))
    end
    return state
end

local fx = __MCP_fx
if fx == nil or fx.read == nil then
    print("FX_MISSING")
else
    local since = fx.read[me] or 0
    for _, e in ipairs(fx.log) do
        if e.seq > since then
            local keep, x, y, a, b = false, e.x or -1, e.y or -1, e.a or "", e.b or ""
            local blocking = ""
            if e.kind == "N" or e.kind == "S" or e.kind == "P" then
                keep = (e.player == me)
                if keep and e.kind == "N" then blocking = "|" .. blockingState(e.id) end
            elseif e.kind == "F" then
                keep = (e.vis[me] == true) and (e.target == -1 or e.target == me)
                local labels = {}
                for _, u in ipairs(e.units) do labels[#labels + 1] = unitLabel(u) end
                if e.district then
                    labels[#labels + 1] = ownedLabel(e.district.owner, e.district.name)
                end
                a = (table.concat(labels, ", "):gsub("|", "/"))
            end
            if keep then
                print("FX|" .. e.seq .. "|" .. e.turn .. "|" .. e.kind .. "|" .. x .. "|" .. y
                    .. "|" .. e.text .. "|" .. a .. "|" .. b .. blocking)
            end
        end
    end
    fx.read[me] = fx.seq
    print("FX_SEQ|" .. fx.seq)
end
print("__MCP_SENTINEL_TAG__")
