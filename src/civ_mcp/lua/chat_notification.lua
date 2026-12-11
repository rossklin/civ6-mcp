-- Chat notification: a clickable notification telling the human that a
-- managed civ has sent a message.  Runs in the InGame state, without the
-- seat perspective rewrite.
--
-- This file is a TEMPLATE loaded by build_send_chat_notification() in
-- leader_message.py.  Five tags are substituted before it is sent:
--   __MCP_HUMAN_ID__          -> player id of the human
--   __MCP_FROM_ID__           -> player id of the civ that sent the message
--   __MCP_SUMMARY__           -> the visible text as a quoted Lua string
--   __MCP_SENTINEL_TAG__      -> the response sentinel (see _helpers.SENTINEL)
--   LUA_USER_NOTIFICATION     -> the mcpSendUserNotification snippet
--                                (_helpers.lua_user_notification)
--
-- The notification's message is the hidden marker "MCPCHAT:<from id>".  The
-- click handler (handoff.build_notification_handler_lua) recognises it and
-- prints MCPCHAT_CLICK|<from id>|pid=<human id>.
--
-- Emits CHAT_NOTIFY_SENT|<from id>|<unique or positional>.

__LUA_USER_NOTIFICATION__

local how = mcpSendUserNotification(
    __MCP_HUMAN_ID__, "MCPCHAT:__MCP_FROM_ID__", __MCP_SUMMARY__)
print("CHAT_NOTIFY_SENT|__MCP_FROM_ID__|" .. how)
print("__MCP_SENTINEL_TAG__")
