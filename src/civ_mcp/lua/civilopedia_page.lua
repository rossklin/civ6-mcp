-- Render one Civilopedia page as text.
--
-- This file is a TEMPLATE loaded by build_civilopedia_page() in
-- lua/civilopedia.py, which replaces the common-helpers token (with
-- civilopedia_common.lua), __MCP_PAGE_ID__ and __MCP_SECTION__ (Lua string
-- literals; the section is "" when not given) and the sentinel token.
--
-- Runs in the CivilopediaScreen Lua state. The game draws a page by calling
-- its layout function (PageLayouts[...] in the CivilopediaPage_*.lua files),
-- which in turn calls a fixed set of global functions such as AddChapter and
-- AddRightColumnStatBox to create the controls. This script replaces those
-- globals with functions that collect the text, calls the game's layout
-- function and puts the originals back, all inside this one script, so the
-- screen itself is never touched and pages from DLC and mods work too.
--
-- Output, one line each:
--   ERR:CODE|message            the request could not be answered
--   WARN:...                    something unexpected, logged by Python
--   anything else               the page, still with game markup. Lines keep
--                               their leading spaces.

__LUA_CIVILOPEDIA_COMMON__

local pageArg = __MCP_PAGE_ID__
local sectionArg = __MCP_SECTION__

local out = {}
local function emit(line) out[#out + 1] = line end

-- The id of the page an icon links to in the native screen, as " {ID}".
local function linkOf(icon)
    if type(icon) == "table" and icon[3] ~= nil then
        return " {" .. tostring(icon[3]) .. "}"
    end
    return ""
end

local function addParagraphs(paragraphs)
    if type(paragraphs) == "table" then
        for _, paragraph in ipairs(paragraphs) do emit(pediaText(paragraph)) end
    elseif type(paragraphs) == "string" then
        emit(pediaText(paragraphs))
    end
end

-- "Historical Context" chapters are flavour text with no rules content.
local function isHistory(header)
    return type(header) == "string" and string.find(header, "_CHAPTER_HISTORY_", 1, true) ~= nil
end

local function addChapter(header, paragraphs)
    if header == nil or paragraphs == nil or isHistory(header) then return end
    emit("## " .. pediaText(header))
    addParagraphs(paragraphs)
end

local function addHeader(caption)
    emit("## " .. pediaText(caption))
end

local function addParagraph(paragraph)
    emit(pediaText(paragraph))
end

local function addHeaderBody(header, body)
    if header ~= nil then emit("### " .. pediaText(header)) end
    if body ~= nil then emit(pediaText(body)) end
end

local function addIconHeaderBody(icon, header, body)
    if header ~= nil then emit("### " .. pediaText(header) .. linkOf(icon)) end
    if body ~= nil then emit(pediaText(body)) end
end

-- A box of the right-hand column ("Traits", "Requirements", ...). A header
-- applies to the labels after it up to the next separator.
local function addStatBox(title, populate)
    local lines = {}
    local underHeader = false
    local function label(text)
        lines[#lines + 1] = (underHeader and "    " or "  ") .. text
    end
    local box = {}
    function box:AddSeparator() underHeader = false end
    function box:AddHeader(caption)
        -- Some captions already end in a colon ("Titles:").
        local text = string.gsub(pediaText(caption), ":%s*$", "")
        lines[#lines + 1] = "  " .. text .. ":"
        underHeader = true
    end
    function box:AddLabel(caption) label(pediaText(caption)) end
    function box:AddSmallLabel(caption) label(pediaText(caption)) end
    function box:AddIconLabel(icon, caption) label(pediaText(caption) .. linkOf(icon)) end
    function box:AddIconNumberLabel(icon, value, caption)
        label(tostring(value) .. " " .. pediaText(caption) .. linkOf(icon))
    end
    function box:AddIconList(...)
        local names = {}
        for _, icon in ipairs({...}) do
            if type(icon) == "table" then
                names[#names + 1] = pediaText(icon[2]) .. linkOf(icon)
            end
        end
        if #names > 0 then label(table.concat(names, ", ")) end
    end
    if populate ~= nil then populate(box) end
    if #lines > 0 then
        emit("[" .. pediaText(title) .. "]")
        for _, line in ipairs(lines) do emit(line) end
    end
end

local function nothing() end

-- Every global the page layouts call to put content on the screen, with its
-- text-collecting stand-in. Images, portraits and quotes are dropped.
local collectors = {
    SetPageHeader = nothing, -- the title is printed from the page record
    SetPageSubHeader = function(caption)
        if caption ~= nil then emit("(" .. pediaText(caption) .. ")") end
    end,
    ShowFrontPageHeader = nothing,
    AddChapter = addChapter,
    AddFullWidthChapter = addChapter,
    AddLeftColumnChapter = addChapter,
    AddHeader = addHeader,
    AddFullWidthHeader = addHeader,
    AddLeftColumnHeader = addHeader,
    AddParagraph = addParagraph,
    AddFullWidthParagraph = addParagraph,
    AddLeftColumnParagraph = addParagraph,
    AddParagraphs = addParagraphs,
    AddFullWidthParagraphs = addParagraphs,
    AddLeftColumnParagraphs = addParagraphs,
    AddHeaderBody = addHeaderBody,
    AddFullWidthHeaderBody = addHeaderBody,
    AddLeftColumnHeaderBody = addHeaderBody,
    AddIconHeaderBody = addIconHeaderBody,
    AddFullWidthIconHeaderBody = addIconHeaderBody,
    AddLeftColumnIconHeaderBody = addIconHeaderBody,
    AddImage = nothing,
    AddPortrait = nothing,
    AddTallImage = nothing,
    AddTallImageNoScale = nothing,
    AddTallPortrait = nothing,
    AddQuote = nothing,
    AddRightColumnStatBox = addStatBox,
}

-- This Lua state has no _G and no getfenv, so a global is read and assigned
-- by name through a compiled one-line chunk. The names are the fixed keys of
-- the table above, never anything from the request.
local function getGlobal(name)
    return loadstring("return " .. name)()
end
local function setGlobal(name, value)
    loadstring(name .. " = ...")(value)
end

local function render(page)
    local template = _PageLayoutScriptTemplates[page.PageLayoutId]
    local layout = template and PageLayouts[template]
    if layout == nil then
        print("ERR:NO_LAYOUT|The Civilopedia has no layout for page " .. page.PageId .. " (layout " .. tostring(page.PageLayoutId) .. ").")
        return false
    end
    -- Read every original before replacing any, and restore by the keys of
    -- collectors: an original that is nil must be put back as nil too.
    local originals = {}
    for name in pairs(collectors) do originals[name] = getGlobal(name) end
    for name, collector in pairs(collectors) do setGlobal(name, collector) end
    local ok, err = pcall(layout, page)
    for name in pairs(collectors) do setGlobal(name, originals[name]) end
    if not ok then
        print("ERR:PAGE_FAILED|The game's page code failed for " .. page.PageId .. ": " .. tostring(err))
        return false
    end
    return true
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

    -- Page ids are compared without regard to case. The same id can exist in
    -- several sections (every section has an INTRO page).
    local wanted = string.upper(pageArg)
    local matches = {}
    for _, s in ipairs(_Sections) do
        if section == nil or s.SectionId == section.SectionId then
            for _, page in ipairs(_PagesBySection[s.SectionId] or {}) do
                if string.upper(page.PageId) == wanted then matches[#matches + 1] = page end
            end
        end
    end
    if #matches == 0 then
        local where = ""
        if section ~= nil then where = " in section " .. section.SectionId end
        print("ERR:PAGE_NOT_FOUND|There is no Civilopedia page with id \"" .. pageArg .. "\"" .. where .. ". Find the id with civilopedia_search.")
        return
    end

    local page = matches[1]
    if not render(page) then return end
    print("# " .. pediaText(page.Title) .. " (" .. page.SectionId .. " / " .. page.PageId .. ")")
    for _, line in ipairs(out) do print(line) end
    if #out == 0 then print("(This page has no text.)") end
    if #matches > 1 then
        local others = {}
        for i = 2, #matches do others[#others + 1] = matches[i].SectionId end
        print("NOTE: a page with this id also exists in section(s) " .. table.concat(others, ", ") .. ". Pass section to read it.")
    end
end

local ok, err = pcall(run)
if not ok then print("ERR:CIVILOPEDIA_PAGE_FAILED|" .. tostring(err)) end
print("__MCP_SENTINEL_TAG__")
