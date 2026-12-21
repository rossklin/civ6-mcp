"""Tests for the notification icon hook and the notification kinds."""

import asyncio

from civ_mcp import handoff
from civ_mcp.lua._helpers import USER_NOTIFICATION_KINDS, lua_notification_kinds
from civ_mcp.lua.notification_icons import (
    NOTIFICATION_PANEL_STATE,
    build_notification_icon_hook_lua,
)


class TestNotificationKinds:
    def test_one_type_per_kind(self):
        types = [t for t, _ in USER_NOTIFICATION_KINDS.values()]
        assert len(set(types)) == len(types)

    def test_covers_every_click_handler_marker(self):
        handler = handoff.build_notification_handler_lua()
        for prefix in USER_NOTIFICATION_KINDS:
            assert f'msg:find("{prefix}:")' in handler

    def test_lua_table(self):
        lua = lua_notification_kinds()
        assert lua.startswith("{") and lua.endswith("}")
        for prefix, (ntype, icon) in USER_NOTIFICATION_KINDS.items():
            assert f'{prefix} = {{type = "{ntype}", icon = "{icon}"}}' in lua


class TestIconHookLua:
    def test_tags_substituted(self):
        lua = build_notification_icon_hook_lua()
        assert "__MCP_" not in lua.replace("__MCP_icon_wrappers", "")
        assert lua_notification_kinds() in lua
        assert "---END---" in lua

    def test_wraps_the_panel_add_handler(self):
        lua = build_notification_icon_hook_lua()
        assert "g_notificationHandlers[hash]" in lua
        assert "originalAdd(pNotification)" in lua
        assert "handlers.Add = wrapper" in lua
        assert "GetNotificationEntry(" in lua
        assert "entry.m_Instance.Icon:SetTexture(x, y, sheet)" in lua

    def test_idempotent(self):
        lua = build_notification_icon_hook_lua()
        assert "if handlers.Add == __MCP_icon_wrappers[hash] then" in lua

    def test_reports_status(self):
        lua = build_notification_icon_hook_lua()
        for status in ("installed", "present", "failed: "):
            assert f'"NOTEICONS|{status}' in lua


class TestInstallNotificationIcons:
    def _run(self, reply):
        sent = []

        class Conn:
            async def execute_in_named_state(self, name, lua):
                sent.append(name)
                return reply

        status = asyncio.run(handoff.install_notification_icons(Conn()))
        assert sent == [NOTIFICATION_PANEL_STATE]
        return status

    def test_installed(self):
        assert self._run(["NOTEICONS|installed", "---END---"]) == "installed"

    def test_absent_context(self):
        assert self._run([]) == "absent"

    def test_failure_is_passed_on(self):
        status = self._run(["NOTEICONS|failed: MCPCHAT: no handlers", "---END---"])
        assert status == "failed: MCPCHAT: no handlers"

    def test_unexpected_reply(self):
        assert self._run(["something"]) == "unknown"
