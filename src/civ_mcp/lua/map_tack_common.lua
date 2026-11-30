-- Shared map tack helpers (InGame context). NOT a standalone query: this
-- snippet is injected into the map_tack*.lua templates in place of their
-- common-helpers token (see lua/map_tacks.py). The token is deliberately
-- not spelled out here: every occurrence of it gets replaced.
--
-- Map tacks are the game's map pins. The bonus and legality information
-- comes from the Detailed Map Tacks mod (workshop id 2428969051), which
-- stores one "subject" per tack in the owning player's configuration under
-- DMT_MapPinSubjects, as a Lua "return { ... }" string keyed "x_y". Each
-- subject has Key, Type, YieldString, YieldToolTip, CanPlace and
-- CanPlaceToolTip. See docs/engine-and-project-notes.md.
--
-- Everything here reads the local player's own configuration only, so a
-- seat never sees another player's tacks.
--
-- Defines, at the including chunk's top level:
--   me, tackCfg            the local player and their configuration
--   tackClean(s)           strip markup from the mod's text
--   tackSubjects()         -> table of subjects, or nil + error text
--   tackPins()             -> sorted list of {id, x, y, icon}
--   tackFind(x, y)         -> the pin entry at a tile, or nil
--   describeTack(p, subj)  -> one text line for a pin entry
local me = Game.GetLocalPlayer()
local tackCfg = PlayerConfigurations[me]
local TACK_SUBJECTS_KEY = "DMT_MapPinSubjects"

-- The mod's text carries [ICON_*], [COLOR:*], [ENDCOLOR] and [NEWLINE]
-- markup. Lines are joined with "; ".
local function tackClean(s)
    if s == nil then return "" end
    s = tostring(s)
    s = s:gsub("%[NEWLINE%]", "; ")
    s = s:gsub("%[ICON_[%w_]+%]%s*", "")
    s = s:gsub("%[COLOR[^%]]*%]", "")
    s = s:gsub("%[ENDCOLOR%]", "")
    s = s:gsub("|", "/")
    s = s:gsub("%s+", " ")
    s = s:gsub("^%s+", "")
    s = s:gsub("%s+$", "")
    -- Each line of the mod's text ends in a full stop; drop it so the joined
    -- text does not read ".; ".
    s = s:gsub("%.; ", "; ")
    s = s:gsub("%.$", "")
    return s
end

-- "[ICON_Science][COLOR:ResScienceLabelCS]+6[ENDCOLOR] " -> "+6 Science".
-- Falls back to the cleaned text when the format is not recognised.
local function tackYieldTotal(s)
    if s == nil or s == "" then return "" end
    local parts = {}
    for icon, amount in s:gmatch("%[ICON_(%a+)%]%[COLOR:[%w_]+%]([^%[]+)%[ENDCOLOR%]") do
        parts[#parts + 1] = amount .. " " .. icon
    end
    if #parts == 0 then return tackClean(s) end
    return table.concat(parts, ", ")
end

-- PlayerConfiguration:GetValue returns NO value (not nil) for an unset key,
-- so the call is wrapped in parentheses to get a nil.
local function tackSubjects()
    local raw = (tackCfg:GetValue(TACK_SUBJECTS_KEY))
    if raw == nil or raw == "" then return {} end
    local ok, t = pcall(function() return loadstring(raw)() end)
    if not ok or type(t) ~= "table" then return nil, tostring(t) end
    return t
end

local function tackPins()
    local list = {}
    local pins = tackCfg:GetMapPins()
    if pins then
        for _, p in pairs(pins) do
            list[#list + 1] = {
                id = p:GetID(),
                x = p:GetHexX(),
                y = p:GetHexY(),
                icon = tostring(p:GetIconName() or ""),
            }
        end
    end
    -- North to south, then west to east, like the map dump.
    table.sort(list, function(a, b)
        if a.y ~= b.y then return a.y > b.y end
        return a.x < b.x
    end)
    return list
end

-- Never use tackCfg:GetMapPin(x, y) to look a tack up: it CREATES a pin
-- when the tile has none.
local function tackFind(x, y)
    for _, p in ipairs(tackPins()) do
        if p.x == x and p.y == y then return p end
    end
    return nil
end

-- Who the tile belongs to. The mod does not check this, and only the city a
-- tile is allocated to can build a district there.
local function tackTileOwner(x, y)
    local plot = Map.GetPlot(x, y)
    if plot == nil then return "off the map" end
    local owner = plot:GetOwner()
    if owner < 0 then return "unowned tile" end
    local cityName = nil
    local okCity, cityOrErr = pcall(function() return Cities.GetPlotPurchaseCity(plot) end)
    if okCity and cityOrErr then
        cityName = Locale.Lookup(cityOrErr:GetName()):gsub("|", "/")
    end
    if owner == me then
        if cityName then return "tile of our city " .. cityName end
        return "our tile"
    end
    local cfg = PlayerConfigurations[owner]
    local civ = cfg and Locale.Lookup(cfg:GetCivilizationShortDescription()) or ("player " .. owner)
    if cityName then return "tile owned by " .. civ .. " (" .. cityName .. ")" end
    return "tile owned by " .. civ
end

local function describeTack(p, subjects)
    local label = (p.icon:gsub("^ICON_", ""))
    local head = "  (" .. p.x .. "," .. p.y .. ") " .. label .. " [" .. tackTileOwner(p.x, p.y) .. "]"
    local s = subjects and subjects[p.x .. "_" .. p.y]
    if s == nil then
        return head .. " — plain marker, no bonus calculation"
    end
    local total = tackYieldTotal(s.YieldString)
    local detail = tackClean(s.YieldToolTip)
    local bonus = "no adjacency bonus"
    if total ~= "" and detail ~= "" then
        bonus = "bonus " .. total .. " (" .. detail .. ")"
    elseif total ~= "" then
        bonus = "bonus " .. total
    elseif detail ~= "" then
        bonus = "bonus: " .. detail
    end
    local legal = "placement OK"
    if s.CanPlace == false then
        local why = tackClean(s.CanPlaceToolTip)
        if why == "" then why = "no reason given" end
        legal = "CANNOT PLACE: " .. why
    end
    return head .. " — " .. bonus .. " — " .. legal
end
