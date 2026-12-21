-- Shared game text helpers, substituted for a template's LUA_GAME_TEXT
-- placeholder line (see _helpers.lua_game_text).
--
-- Game text is only made safe for the server's parsing here: a real line
-- break becomes a [NEWLINE] tag so the text stays on its output line, "|" is
-- replaced as it separates fields, and white space is collapsed. The markup
-- ([ICON_x], [COLOR_x], [NEWLINE]) is left in: the server turns it into
-- plain text in every tool result (civ_mcp/game_text.py), so the rules for
-- it live in one place.

-- Text made safe for one output line or "|" field; "" for nil.
local function mcpCleanText(s)
    if s == nil then return "" end
    s = tostring(s):gsub("\r?\n", "[NEWLINE]"):gsub("|", "/"):gsub("%s+", " "):gsub("^ ", ""):gsub(" $", "")
    return s
end

-- Localized text of a text key, cleaned as above; "" for a nil key
-- (Locale.Lookup(nil) raises).
local function mcpLocText(key)
    if key == nil then return "" end
    return mcpCleanText(Locale.Lookup(key))
end
