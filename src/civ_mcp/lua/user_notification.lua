-- Snippet: mcpSendUserNotification(pid, marker, summary), which sends the
-- human one clickable notification. Injected by
-- _helpers.lua_user_notification() into the deal, diplomacy and chat
-- notification senders, so that all three send the same way.
--
--   marker  -> the hidden message ("MCPDEAL:<id>", "MCPDIPLO:<id>" or
--              "MCPCHAT:<player id>") that the click handler routes by
--              (handoff.build_notification_handler_lua)
--   summary -> the text the human sees
--
-- Template tag:
--   __MCP_NOTIFICATION_KINDS__ -> _helpers.USER_NOTIFICATION_KINDS as a Lua
--                                 table: marker prefix -> {type, icon}
--
-- The marker's prefix picks the notification type, one user-defined type per
-- kind, so the panel stacks deals, diplomacy and chat apart and can give each
-- stack its own icon (notification_icon_hook.lua). An unknown prefix falls
-- back to NOTIFICATION_USER_DEFINED_1 with an MCP_TRACE line.
--
-- The notification is sent in the table form with AlwaysUnique set. The
-- engine treats a second notification of a type as redundant unless told
-- otherwise: of four sent in one turn the human saw one (2026-12-11). The
-- game's own BlackDeathScenario_Support.lua sets the flag for the same
-- reason. With several notifications of one type the panel shows one icon
-- with a count and paging arrows (NotificationPanel.lua,
-- RealizeStandardNotification).
--
-- Returns "unique" when sent that way. If ParameterTypes is not available in
-- this Lua state, or the table form raises, it falls back to the positional
-- form, prints an MCP_TRACE line and returns "positional": the notification
-- may then be dropped as a duplicate.

local MCP_NOTIFICATION_KINDS = __MCP_NOTIFICATION_KINDS__

local function mcpSendUserNotification(pid, marker, summary)
    local prefix = marker:match("^(MCP%a+):")
    local kind = prefix and MCP_NOTIFICATION_KINDS[prefix]
    local typeName = "NOTIFICATION_USER_DEFINED_1"
    if kind then
        typeName = kind.type
    else
        print("MCP_TRACE|user_notification|no notification kind for marker prefix "
            .. tostring(prefix) .. ", sent as " .. typeName)
    end
    local nType = DB.MakeHash(typeName)
    local ok, err = pcall(function()
        local data = {}
        data[ParameterTypes.MESSAGE] = marker
        data[ParameterTypes.SUMMARY] = summary
        data.AlwaysUnique = true
        NotificationManager.SendNotification(pid, nType, data)
    end)
    if ok then return "unique" end
    print("MCP_TRACE|user_notification|table form failed, sent without AlwaysUnique: "
        .. (tostring(err):gsub("|", "/")))
    NotificationManager.SendNotification(pid, nType, marker, summary, -1, -1)
    return "positional"
end
