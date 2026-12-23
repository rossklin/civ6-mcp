-- Era age and active dedications, emitted as natural text (InGame context).
--
-- The agent cannot choose a dedication: the built-in AI does it for the civ
-- when its first turn of the era is activated, before the agent can act (see
-- "Dedications" in docs/engine-and-project-notes.md).
--
-- This file is a TEMPLATE loaded by build_dedications_query() in
-- governance.py. __MCP_SENTINEL_TAG__ is replaced with the response sentinel
-- (see _helpers.SENTINEL). The game text placeholder brings mcpLocText (see
-- _helpers.lua_game_text).
--
-- Names and bonus texts are the ones the game's DedicationPopup.lua and
-- EraProgressPanel.lua show: CategoryDescription is the dedication's name,
-- and the bonus text depends on the age the player is in.
__LUA_GAME_TEXT__
local me = Game.GetLocalPlayer()
local pEras = Game.GetEras()

-- HasGoldenAge is also true in a Heroic Age.
local isGolden = pEras:HasGoldenAge(me)
local isDark = pEras:HasDarkAge(me)
local age = "Normal"
if pEras:HasHeroicGoldenAge(me) then age = "Heroic"
elseif isGolden then age = "Golden"
elseif isDark then age = "Dark" end

-- A bonus text without its header line, which repeats the dedication's name
-- ("Free Inquiry Golden Age:[NEWLINE]...").
local function bonusText(key, name)
    local text = mcpLocText(key)
    if name ~= "" and text:sub(1, #name) == name then
        text = text:gsub("^.-%[NEWLINE%]%s*", "")
    end
    return text
end

local function describe(index)
    local row = GameInfo.CommemorationTypes[index]
    if row == nil then return "unknown dedication (index " .. tostring(index) .. ")" end
    local name = mcpLocText(row.CategoryDescription)
    local bonus
    if isGolden then
        bonus = bonusText(row.GoldenAgeBonusDescription, name)
        -- Some civs also earn the Normal Age era score in a Golden Age.
        if pEras:IsPlayerAlwaysAllowedCommemorationQuest(me) then
            bonus = bonus .. " Also: " .. bonusText(row.NormalAgeBonusDescription, name)
        end
    elseif isDark then
        bonus = bonusText(row.DarkAgeBonusDescription, name)
    else
        bonus = bonusText(row.NormalAgeBonusDescription, name)
    end
    return name .. " (" .. row.CommemorationType .. "): " .. bonus
end

local eraIndex = pEras:GetCurrentEra()
local eraEntry = GameInfo.Eras[eraIndex]
local eraName = eraEntry and mcpLocText(eraEntry.Name) or ("Era " .. tostring(eraIndex))
print(age .. " Age - " .. eraName)
print("Era Score: " .. pEras:GetPlayerCurrentScore(me)
    .. " (Dark Age: below " .. pEras:GetPlayerDarkAgeThreshold(me)
    .. ", Golden Age: " .. pEras:GetPlayerGoldenAgeThreshold(me) .. " or more)")

local active = pEras:GetPlayerActiveCommemorations(me) or {}
if #active > 0 then
    print("Active dedications:")
    for _, index in ipairs(active) do print("  " .. describe(index)) end
end

-- Open choices are seen when this is read between the start of an era and the
-- civ's first turn in it.
local allowed = pEras:GetPlayerNumAllowedCommemorations(me)
if allowed > 0 then
    print(allowed .. " dedication(s) not chosen yet: the game's built-in AI"
        .. " chooses for your civ when your turn starts.")
elseif #active == 0 then
    print("No active dedications.")
end
print("__MCP_SENTINEL_TAG__")
