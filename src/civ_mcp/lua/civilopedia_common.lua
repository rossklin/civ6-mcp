-- Shared helpers for the Civilopedia templates. Not a script of its own: this
-- snippet is injected into civilopedia_search.lua and civilopedia_page.lua in
-- place of their common-helpers token (see lua/civilopedia.py). The token is
-- deliberately not spelled out here, since the replacement would hit it.
--
-- Runs in the CivilopediaScreen Lua state, where the game's own
-- CivilopediaSupport.lua keeps its page index in the globals _Sections and
-- _PagesBySection. See docs/engine-and-project-notes.md.

-- Localize a text key. Text that is already localized passes through
-- unchanged, like the game's LocalizeAndSetText. Locale.Lookup raises on nil
-- and on non-strings, so both are guarded.
local function pediaText(key)
    if key == nil then return "" end
    if type(key) ~= "string" then return tostring(key) end
    local ok, text = pcall(Locale.Lookup, key)
    if ok and text ~= nil then return text end
    print("WARN:CIVILOPEDIA_TEXT|could not localize " .. key)
    return key
end

local function pediaLower(text)
    local ok, lowered = pcall(Locale.ToLower, text)
    if ok and lowered ~= nil then return lowered end
    return string.lower(text)
end

-- Section with this id, compared without regard to case, or nil.
local function pediaSection(sectionId)
    local wanted = string.upper(sectionId)
    for _, section in ipairs(_Sections) do
        if string.upper(section.SectionId) == wanted then return section end
    end
    return nil
end

local function pediaSectionList()
    local ids = {}
    for _, section in ipairs(_Sections) do ids[#ids + 1] = section.SectionId end
    return table.concat(ids, ", ")
end

-- Whether the Civilopedia has built its page index.
local function pediaReady()
    return type(_Sections) == "table" and #_Sections > 0 and type(_PagesBySection) == "table"
end
