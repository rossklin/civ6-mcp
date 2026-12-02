-- Shared belief helpers (InGame context). NOT a standalone query: this
-- snippet is injected into the religion queries built in religion.py in
-- place of their belief-helpers token, so every query describes a belief
-- the same way. (The token is not spelled out here: every occurrence of it
-- gets replaced.)
--
-- Defines, at the including chunk's top level:
--   mcpBeliefText(key)     localized text of a GameInfo text key with the
--                          pipe, newline and [ICON_*] markup removed; ""
--                          for a nil key (Locale.Lookup(nil) raises)
--   mcpBeliefLines(rel)    for one Game.GetReligion():GetReligions() entry,
--                          a list of "class|BELIEF_TYPE|name|description"
--                          strings, one per belief it holds
--   mcpTakenBeliefs()      set (GameInfo.Beliefs index -> true) of every
--                          belief some player already holds
--
-- GetReligions() is what the game's ReligionScreen.lua reads: each entry
-- carries Religion (GameInfo.Religions index), Founder (player id) and
-- Beliefs (a list of GameInfo.Beliefs indices). Pantheons are entries too,
-- with GameInfo.Religions[entry.Religion].Pantheon == true.

local function mcpBeliefText(key)
    if key == nil then return "" end
    local s = Locale.Lookup(key)
    s = s:gsub("%[NEWLINE%]", " "):gsub("%[[Ii][Cc][Oo][Nn]_[%w_]+%]%s*", ""):gsub("\n", " "):gsub("|", "/")
    return s
end

local function mcpBeliefLines(rel)
    local out = {}
    for _, bIdx in ipairs(rel.Beliefs or {}) do
        local b = GameInfo.Beliefs[bIdx]
        if b then
            out[#out + 1] = b.BeliefClassType .. "|" .. b.BeliefType .. "|" .. mcpBeliefText(b.Name) .. "|" .. mcpBeliefText(b.Description)
        end
    end
    return out
end

local function mcpTakenBeliefs()
    local taken = {}
    -- Beliefs of every pantheon and founded religion.
    for _, rel in ipairs(Game.GetReligion():GetReligions()) do
        for _, bIdx in ipairs(rel.Beliefs or {}) do taken[bIdx] = true end
    end
    -- Pantheons read per player as well, in case a pantheon is not (yet)
    -- listed by GetReligions().
    for i = 0, 62 do
        local p = Players[i]
        if p and p:IsAlive() then
            local okPan, pan = pcall(function() return p:GetReligion():GetPantheon() end)
            if okPan and pan and pan >= 0 then taken[pan] = true end
        end
    end
    return taken
end
