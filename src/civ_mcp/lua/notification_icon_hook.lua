-- Notification icon hook: gives the server's notifications their icons.
-- Runs in the NotificationPanel UI state. Template loaded by
-- notification_icons.build_notification_icon_hook_lua(); tags:
--   __MCP_NOTIFICATION_KINDS__ -> _helpers.USER_NOTIFICATION_KINDS as a Lua
--                                 table: marker prefix -> {type, icon}
--   __MCP_SENTINEL_TAG__       -> the response sentinel
--
-- Why: the panel (OnDefaultAddNotification) takes the icon from
-- pNotification:GetIconName(), which SendNotification cannot set, and else
-- from "ICON_" .. type name. The base game defines no icon for the
-- user-defined types, and when no icon is found the panel calls no
-- SetTexture at all. Its item controls are pooled, so ours showed whatever
-- icon the reused control last had, often the previous native notification's.
--
-- How: the panel looks its handler table up on every add (GetHandler, a
-- global table g_notificationHandlers with one table per type), so this
-- replaces Add for each of our types with a wrapper. The wrapper calls the
-- original Add, then sets the icon on the entry's control
-- (GetNotificationEntry, also global). The icon part runs under pcall and
-- prints an MCP_TRACE line on error, so it can never break the panel.
--
-- Idempotent: a type whose Add is already our wrapper is left alone. A
-- rebuilt context (save load) loses the wrapper and gets a new one.
--
-- Emits NOTEICONS|installed, NOTEICONS|present or NOTEICONS|failed: <details>.
-- An icon missing from the atlas prints an MCP_TRACE line and counts as a
-- failure for that kind.

local kinds = __MCP_NOTIFICATION_KINDS__
if __MCP_icon_wrappers == nil then __MCP_icon_wrappers = {} end

local installed, present, failed = 0, 0, {}

for prefix, kind in pairs(kinds) do
    local ok, err = pcall(function()
        if IconManager:FindIconAtlas(kind.icon, 40) == nil then
            error("icon " .. kind.icon .. " not in any atlas")
        end
        local hash = DB.MakeHash(kind.type)
        local handlers = g_notificationHandlers[hash]
        if handlers == nil then
            error("no handlers for " .. kind.type)
        end
        if handlers.Add == __MCP_icon_wrappers[hash] then
            present = present + 1
            return
        end
        local originalAdd = handlers.Add
        local icon = kind.icon
        local wrapper = function(pNotification)
            originalAdd(pNotification)
            local okIcon, errIcon = pcall(function()
                local entry = GetNotificationEntry(
                    pNotification:GetPlayerID(), pNotification:GetID())
                if entry == nil or entry.m_Instance == nil then return end
                local x, y, sheet = IconManager:FindIconAtlas(icon, 40)
                if x == nil then
                    print("MCP_TRACE|notification_icons|icon " .. icon .. " not found")
                    return
                end
                entry.m_Instance.Icon:SetTexture(x, y, sheet)
            end)
            if not okIcon then
                print("MCP_TRACE|notification_icons|setting " .. icon .. " failed: "
                    .. (tostring(errIcon):gsub("|", "/")))
            end
        end
        handlers.Add = wrapper
        __MCP_icon_wrappers[hash] = wrapper
        installed = installed + 1
    end)
    if not ok then
        local msg = prefix .. ": " .. (tostring(err):gsub("|", "/"))
        print("MCP_TRACE|notification_icons|" .. msg)
        table.insert(failed, msg)
    end
end

if #failed > 0 then
    print("NOTEICONS|failed: " .. table.concat(failed, "; "))
elseif installed > 0 then
    print("NOTEICONS|installed")
else
    print("NOTEICONS|present")
end
print("__MCP_SENTINEL_TAG__")
