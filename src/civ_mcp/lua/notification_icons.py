"""Lua builder for the hook that gives the server's notifications their icons."""

from civ_mcp.lua._helpers import SENTINEL, load_lua_template, lua_notification_kinds

#: The UI state the notification panel runs in.
NOTIFICATION_PANEL_STATE = "NotificationPanel"


def build_notification_icon_hook_lua() -> str:
    """Lua (NotificationPanel) that sets the icon of each kind of
    notification the server sends. See ``notification_icon_hook.lua``.

    Prints ``NOTEICONS|installed``, ``NOTEICONS|present`` or
    ``NOTEICONS|failed: <details>``.
    """
    return (
        load_lua_template("notification_icon_hook.lua")
        .replace("__MCP_NOTIFICATION_KINDS__", lua_notification_kinds())
        .replace("__MCP_SENTINEL_TAG__", SENTINEL)
    )
