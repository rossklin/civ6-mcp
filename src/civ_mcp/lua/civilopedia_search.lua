-- Search the Civilopedia, or list its sections or the pages of one section.
--
-- This file is a TEMPLATE loaded by build_civilopedia_search() in
-- lua/civilopedia.py, which replaces the common-helpers token (with
-- civilopedia_common.lua), __MCP_QUERY__ and __MCP_SECTION__ (Lua string
-- literals, "" when not given), __MCP_MAX_RESULTS__ (a number) and the
-- sentinel token.
--
-- Runs in the CivilopediaScreen Lua state. It only reads the page index and
-- the game's search index; nothing on screen changes.
--
-- Output, one line each:
--   ERR:CODE|message            the request could not be answered
--   WARN:...                    something unexpected, logged by Python
--   anything else               text for the agent, still with game markup

__LUA_CIVILOPEDIA_COMMON__

local query = __MCP_QUERY__
local sectionArg = __MCP_SECTION__
local maxResults = __MCP_MAX_RESULTS__

local function listSections()
    print("Civilopedia sections (section id: name, number of pages):")
    for _, section in ipairs(_Sections) do
        local pages = _PagesBySection[section.SectionId] or {}
        print("  " .. section.SectionId .. ": " .. pediaText(section.TabName) .. " (" .. #pages .. ")")
    end
end

local function groupName(sectionId, groupId)
    for _, group in ipairs(_PageGroupsBySection[sectionId] or {}) do
        if group.PageGroupId == groupId then return pediaText(group.TabName) end
    end
    return tostring(groupId)
end

local function listPages(section)
    local pages = _PagesBySection[section.SectionId] or {}
    print(section.SectionId .. ": " .. pediaText(section.TabName) .. " (" .. #pages .. " pages, page id: title)")
    local currentGroup = nil
    for _, page in ipairs(pages) do
        if page.PageGroupId ~= currentGroup then
            currentGroup = page.PageGroupId
            if currentGroup ~= nil then
                print("[" .. groupName(section.SectionId, currentGroup) .. "]")
            end
        end
        print("  " .. page.PageId .. ": " .. pediaText(page.Title))
    end
end

local function search(section)
    local found = {}
    local seen = {}
    local function add(sectionId, pageId)
        local key = sectionId .. "|" .. pageId
        if seen[key] then return end
        if section ~= nil and section.SectionId ~= sectionId then return end
        local page = GetPage(sectionId, pageId)
        if page == nil then
            print("WARN:CIVILOPEDIA_SEARCH|search result without a page: " .. key)
            return
        end
        seen[key] = true
        found[#found + 1] = page
    end

    -- The game's own index: whole words in titles and curated search terms.
    local ok, results = pcall(Search.Search, "Civilopedia", query)
    if not ok then
        print("WARN:CIVILOPEDIA_SEARCH|Search.Search failed: " .. tostring(results))
    elseif results ~= nil then
        for _, result in ipairs(results) do
            local sectionId, pageId = string.match(result[1], "([^|]+)|([^|]+)")
            if sectionId ~= nil and pageId ~= nil then add(sectionId, pageId) end
        end
    end

    -- Then partial words: the query as a substring of a title or a page id.
    local needle = pediaLower(query)
    for _, s in ipairs(_Sections) do
        for _, page in ipairs(_PagesBySection[s.SectionId] or {}) do
            local title = pediaLower(pediaText(page.Title))
            local id = pediaLower(page.PageId)
            if string.find(title, needle, 1, true) or string.find(id, needle, 1, true) then
                add(s.SectionId, page.PageId)
            end
        end
    end

    if #found == 0 then
        local where = ""
        if section ~= nil then where = " in section " .. section.SectionId end
        print("No Civilopedia page matches \"" .. query .. "\"" .. where .. ". The search covers page titles, not the text of pages: try a single keyword, or list a section's pages by passing only the section.")
        return
    end

    print(#found .. " page(s) match \"" .. query .. "\" (section id / page id: title):")
    for i, page in ipairs(found) do
        if i > maxResults then
            print("... and " .. (#found - maxResults) .. " more. Narrow the query or pass a section.")
            break
        end
        print("  " .. page.SectionId .. " / " .. page.PageId .. ": " .. pediaText(page.Title))
    end
end

local function run()
    if not pediaReady() then
        print("ERR:NO_CIVILOPEDIA|The Civilopedia has no page index in this game.")
        return
    end
    local section = nil
    if sectionArg ~= "" then
        section = pediaSection(sectionArg)
        if section == nil then
            print("ERR:UNKNOWN_SECTION|There is no Civilopedia section \"" .. sectionArg .. "\". Sections: " .. pediaSectionList())
            return
        end
    end
    if query ~= "" then
        search(section)
    elseif section ~= nil then
        listPages(section)
    else
        listSections()
    end
end

local ok, err = pcall(run)
if not ok then print("ERR:CIVILOPEDIA_SEARCH_FAILED|" .. tostring(err)) end
print("__MCP_SENTINEL_TAG__")
