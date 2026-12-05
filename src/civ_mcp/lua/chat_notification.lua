-- Chat notification: a clickable notification telling the human that a
-- managed civ has sent a message.  Runs in the InGame state, without the
-- seat perspective rewrite.
--
-- This file is a TEMPLATE loaded by build_send_chat_notification() in
-- leader_message.py.  Four tags are substituted before it is sent:
--   __MCP_HUMAN_ID__      -> player id of the human
--   __MCP_FROM_ID__       -> player id of the civ that sent the message
--   __MCP_SUMMARY__       -> the visible text as a quoted Lua string
--   __MCP_SENTINEL_TAG__  -> the response sentinel (see _helpers.SENTINEL)
--
-- The notification's message is the hidden marker "MCPCHAT:<from id>".  The
-- click handler (handoff.build_notification_handler_lua) recognises it and
-- prints MCPCHAT_CLICK|<from id>|pid=<human id>.

local nType = DB.MakeHash("NOTIFICATION_USER_DEFINED_1")
NotificationManager.SendNotification(
    __MCP_HUMAN_ID__, nType, "MCPCHAT:__MCP_FROM_ID__", __MCP_SUMMARY__, -1, -1)
print("CHAT_NOTIFY_SENT|__MCP_FROM_ID__")
print("__MCP_SENTINEL_TAG__")
