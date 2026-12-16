"""Tests for showing an agent's chat message on the leader screen.

Covers the mailbox tracking (which messages still need a notification or
the leader screen), the Lua builders, the click-line parser and the two
server handlers. The Lua itself was verified live; see "Showing free text on
the leader screen without a session" in docs/engine-and-project-notes.md.
"""

import asyncio

import pytest

from civ_mcp import handoff, server
from civ_mcp.connection import _parse_mcpdeal_line
from civ_mcp.handoff import HandoffConfig
from civ_mcp.lua import leader_message as leader_lua
from civ_mcp.lua._helpers import FreeText
from civ_mcp.message_mailbox import Message, MessageMailbox


def _to_human(mb, text, from_player=1, human=0):
    """Post a message the way _send_message does for a human target."""
    mb.post(Message(
        from_player=from_player, to_player=human, text=text,
        direction="out", notified=False, presented=False,
    ))


def _cfg(human_id=0, agent_ids=(1, 2)):
    return HandoffConfig(enabled=True, human_id=human_id, agent_ids=agent_ids)


class _Conn:
    """Records calls; answers with the scripted lines."""

    def __init__(self, write_lines=None, named_lines=None, named_error=None):
        self.writes: list[str] = []
        self.named: list[tuple[str, str]] = []
        self._write_lines = write_lines if write_lines is not None else []
        self._named_lines = named_lines if named_lines is not None else []
        self._named_error = named_error

    async def execute_write(self, lua, perspective=True):
        self.writes.append(lua)
        return self._write_lines

    async def execute_read(self, lua, perspective=True):
        return ["85"]

    async def execute_in_named_state(self, state, lua):
        self.named.append((state, lua))
        if self._named_error is not None:
            raise self._named_error
        return self._named_lines


@pytest.fixture
def roster(monkeypatch):
    async def _get_roster(conn, player_ids):
        names = {1: ("Maya", "Lady Six Sky", True), 2: ("Rome", "Trajan", True)}
        return {p: names[p] for p in player_ids if p in names}

    monkeypatch.setattr(handoff, "get_roster", _get_roster)


# ---------------------------------------------------------------------------
# Mailbox tracking
# ---------------------------------------------------------------------------


class TestMailboxPresentation:
    def test_ordinary_message_needs_nothing(self):
        mb = MessageMailbox()
        mb.post(Message(from_player=1, to_player=2, text="hi", direction="out"))
        assert mb.unnotified_senders(2) == []
        assert mb.unpresented_from(2, 1) == []

    def test_unnotified_senders_unique_and_ordered(self):
        mb = MessageMailbox()
        _to_human(mb, "a", from_player=2)
        _to_human(mb, "b", from_player=1)
        _to_human(mb, "c", from_player=2)
        assert mb.unnotified_senders(0) == [2, 1]

    def test_mark_notified_only_that_sender(self):
        mb = MessageMailbox()
        _to_human(mb, "a", from_player=1)
        _to_human(mb, "b", from_player=2)
        mb.mark_notified(0, 1)
        assert mb.unnotified_senders(0) == [2]
        # Notified, but still waiting for the leader screen.
        assert [m.text for m in mb.unpresented_from(0, 1)] == ["a"]

    def test_later_message_is_announced_again(self):
        mb = MessageMailbox()
        _to_human(mb, "a")
        mb.mark_notified(0, 1)
        _to_human(mb, "b")
        assert mb.unnotified_senders(0) == [1]
        assert [m.text for m in mb.unpresented_from(0, 1)] == ["a", "b"]

    def test_mark_presented(self):
        mb = MessageMailbox()
        _to_human(mb, "a")
        mb.mark_presented(mb.unpresented_from(0, 1))
        assert mb.unpresented_from(0, 1) == []
        assert mb.unnotified_senders(0) == []

    def test_reset_notified(self):
        mb = MessageMailbox()
        _to_human(mb, "a")
        mb.mark_notified(0, 1)
        mb.reset_notified(mb.unpresented_from(0, 1))
        assert mb.unnotified_senders(0) == [1]


# ---------------------------------------------------------------------------
# Builders
# ---------------------------------------------------------------------------


class TestFormatLeaderText:
    def test_joins_with_blank_line(self):
        text = leader_lua.format_leader_text(["one", "two"])
        assert text.raw() == "one[NEWLINE][NEWLINE]two"

    def test_line_breaks_become_tags(self):
        assert leader_lua.format_leader_text(["a\r\nb"]).raw() == "a[NEWLINE]b"

    def test_long_text_is_cut(self):
        text = leader_lua.format_leader_text(["x" * 2000]).raw()
        assert text.startswith("x" * leader_lua.LEADER_TEXT_LIMIT)
        assert text.endswith("(continued in chat)")
        assert len(text) < leader_lua.LEADER_TEXT_LIMIT + 40

    def test_empty_messages_are_skipped(self):
        assert leader_lua.format_leader_text(["", " ", "a"]).raw() == "a"


class TestBuildShowLeaderMessage:
    def test_substitutes_all_tags(self):
        lua = leader_lua.build_show_leader_message(3, FreeText("hello"))
        assert "local agent = 3" in lua
        assert 'local text = "hello"' in lua
        assert "__MCP_" not in lua
        assert lua.rstrip().endswith('print("---END---")')

    def test_text_is_quoted(self):
        lua = leader_lua.build_show_leader_message(
            1, FreeText('a" os.exit() --\nb')
        )
        assert 'local text = "a\\" os.exit() --\\nb"' in lua

    def test_tag_inside_the_text_is_left_alone(self):
        lua = leader_lua.build_show_leader_message(
            1, FreeText("__MCP_SENTINEL_TAG__ __MCP_AGENT_ID__")
        )
        assert 'local text = "__MCP_SENTINEL_TAG__ __MCP_AGENT_ID__"' in lua

    def test_plain_str_is_refused(self):
        with pytest.raises(TypeError):
            leader_lua.build_show_leader_message(1, "hello")

    def test_closes_only_through_close(self):
        lua = leader_lua.build_show_leader_message(1, FreeText("x"))
        assert "pcall(Close)" in lua
        assert "SetHide(true)" not in lua
        assert "HideLeaderScreen" not in lua

    def test_opens_no_session(self):
        lua = leader_lua.build_show_leader_message(1, FreeText("x"))
        assert "RequestSession" not in lua

    def test_no_animation_keeps_the_mood_default(self):
        lua = leader_lua.build_show_leader_message(1, FreeText("x"))
        assert 'local chosenAnim = ""' in lua

    def test_animation_is_passed(self):
        lua = leader_lua.build_show_leader_message(
            1, FreeText("x"), "UNHAPPY_NEGATIVE"
        )
        assert 'local chosenAnim = "UNHAPPY_NEGATIVE"' in lua

    def test_unknown_animation_is_refused(self):
        # Voiced sequences switch the view to its cinema layout.
        for name in ("KUDOS", "ENRAGED", 'X" os.exit() --'):
            with pytest.raises(ValueError):
                leader_lua.build_show_leader_message(1, FreeText("x"), name)

    def test_the_nine_animations(self):
        assert len(leader_lua.LEADER_ANIMATIONS) == 9
        assert "HAPPY_POSITIVE" in leader_lua.LEADER_ANIMATIONS
        assert "NEUTRAL_IDLE" in leader_lua.LEADER_ANIMATIONS

    def test_respond_fires_the_chat_event(self):
        lua = leader_lua.build_show_leader_message(1, FreeText("x"))
        assert "LuaEvents.MCP_ChatRespond(agent)" in lua


class TestBuildSendChatNotification:
    def test_marker_and_summary(self):
        lua = leader_lua.build_send_chat_notification(0, 2, 'He said "hi"')
        assert '"MCPCHAT:2"' in lua
        assert '"He said \\"hi\\""' in lua
        assert 'print("CHAT_NOTIFY_SENT|2|" .. how)' in lua
        assert "__LUA_" not in lua and "__MCP_" not in lua
        assert "mcpSendUserNotification(\n    0, " in lua
        assert "data.AlwaysUnique = true" in lua


class TestChatShimRespondListener:
    def test_listener_is_replaced_not_stacked(self):
        lua = handoff.build_chat_shim_install_lua()
        assert "LuaEvents.MCP_ChatRespond.Remove(__MCP_chat_respond_listener)" in lua
        assert "LuaEvents.MCP_ChatRespond.Add(__MCP_chat_respond_listener)" in lua

    def test_prefills_and_focuses(self):
        lua = handoff.build_chat_shim_install_lua()
        assert 'Controls.ChatEntry:SetText(name .. ": ")' in lua
        assert "Controls.ChatEntry:TakeFocus()" in lua


class TestChatMessageLineBreaks:
    def test_line_break_becomes_tag(self):
        lua = handoff.build_send_chat_message_lua(1, 0, FreeText("a\r\nb"))
        assert 'local text = "a[NEWLINE]b"' in lua


class TestNotificationHandlerChatMarker:
    def test_matches_chat_marker(self):
        lua = handoff.build_notification_handler_lua((1,))
        assert 'msg:find("MCPCHAT:")' in lua
        assert '"MCPCHAT_CLICK"' in lua


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------


def _p(text: str) -> str:
    return f"O\x00InGame: {text}"


class TestParseChatClick:
    def test_click(self):
        result = _parse_mcpdeal_line(_p("MCPCHAT_CLICK|2|pid=0"))
        assert result == {"type": "chat_click", "from": 2, "pid": 0}

    def test_click_without_sender_is_dropped(self):
        assert _parse_mcpdeal_line(_p("MCPCHAT_CLICK|nil|pid=0")) is None

    def test_send_line_still_parses(self):
        result = _parse_mcpdeal_line(_p("MCPCHAT|SEND|from=0|hex=6869"))
        assert result["type"] == "chat_send"
        assert result["text"] == "hi"


# ---------------------------------------------------------------------------
# Server: send_message
# ---------------------------------------------------------------------------


class TestSendMessageToHuman:
    def _send(self, mb, params, conn=None):
        from types import SimpleNamespace

        app = SimpleNamespace(
            message_mailbox=mb,
            handoff_config=_cfg(),
            game=SimpleNamespace(conn=conn or _Conn()),
        )
        seat = SimpleNamespace(player_id=1)
        return asyncio.run(server._send_message(app, seat, params))

    def test_message_to_human_waits_for_the_leader_screen(self):
        mb = MessageMailbox()
        result = self._send(mb, {"other_player_id": 0, "text": FreeText("hi")})
        assert result.startswith("Message sent to human P0")
        assert mb.unnotified_senders(0) == [1]
        assert [m.text for m in mb.unpresented_from(0, 1)] == ["hi"]

    def test_message_is_stored_under_the_game_turn(self, tmp_path):
        from civ_mcp.game_store import load_store

        path = tmp_path / "game_abc.json"
        mb = MessageMailbox()
        mb.bind(path)
        self._send(mb, {"other_player_id": 2, "text": FreeText("hi")})
        stored = load_store(path).turns[85]["messages"]  # _Conn's turn
        assert [m["text"] for m in stored] == ["hi"]

    def test_unreadable_turn_files_nothing(self):
        class _NoTurnConn(_Conn):
            async def execute_read(self, lua, perspective=True):
                return ["---END---"]

        mb = MessageMailbox()
        result = self._send(
            mb, {"other_player_id": 0, "text": FreeText("hi")}, _NoTurnConn()
        )
        assert result.startswith("Error: could not read the game")
        assert mb.message_count == 0

    def test_message_to_agent_does_not(self):
        mb = MessageMailbox()
        self._send(mb, {"other_player_id": 2, "text": FreeText("hi")})
        assert mb.unnotified_senders(2) == []

    def test_animation_is_stored(self):
        mb = MessageMailbox()
        self._send(mb, {
            "other_player_id": 0, "text": FreeText("hi"),
            "animation": "HAPPY_POSITIVE",
        })
        assert mb.all_messages()[0].animation == "HAPPY_POSITIVE"

    def test_unknown_animation_is_refused_and_nothing_is_sent(self):
        mb = MessageMailbox()
        conn = _Conn()
        result = self._send(
            mb,
            {"other_player_id": 0, "text": FreeText("hi"), "animation": "KUDOS"},
            conn,
        )
        assert result.startswith("Error: animation must be one of")
        assert "UNHAPPY_NEGATIVE" in result
        assert mb.message_count == 0
        assert conn.named == []


# ---------------------------------------------------------------------------
# Server: notifications
# ---------------------------------------------------------------------------


class TestSendChatNotifications:
    def test_one_notification_per_sender(self, roster):
        mb = MessageMailbox()
        _to_human(mb, "a", from_player=1)
        _to_human(mb, "b", from_player=1)
        _to_human(mb, "c", from_player=2)
        conn = _Conn(write_lines=["CHAT_NOTIFY_SENT|x"])

        asyncio.run(server._send_chat_notifications(conn, mb, _cfg()))

        assert len(conn.writes) == 2
        assert '"MCPCHAT:1"' in conn.writes[0]
        assert "Lady Six Sky has a message for you" in conn.writes[0]
        assert '"MCPCHAT:2"' in conn.writes[1]
        assert mb.unnotified_senders(0) == []

    def test_not_sent_twice(self, roster):
        mb = MessageMailbox()
        _to_human(mb, "a")
        conn = _Conn(write_lines=["CHAT_NOTIFY_SENT|1"])
        asyncio.run(server._send_chat_notifications(conn, mb, _cfg()))
        asyncio.run(server._send_chat_notifications(conn, mb, _cfg()))
        assert len(conn.writes) == 1

    def test_unconfirmed_send_is_retried(self, roster):
        mb = MessageMailbox()
        _to_human(mb, "a")
        conn = _Conn(write_lines=[])
        asyncio.run(server._send_chat_notifications(conn, mb, _cfg()))
        assert mb.unnotified_senders(0) == [1]


# ---------------------------------------------------------------------------
# Server: notification click
# ---------------------------------------------------------------------------


class TestHandleChatNotificationClick:
    def _run(self, conn, mb, from_pid=1):
        asyncio.run(server._handle_chat_notification_click(
            conn, mb, {"from": from_pid, "pid": 0}, _cfg()))

    def test_shows_all_unshown_messages(self):
        mb = MessageMailbox()
        _to_human(mb, "first")
        _to_human(mb, "second")
        _to_human(mb, "from someone else", from_player=2)
        mb.mark_notified(0, 1)
        conn = _Conn(named_lines=["LEADER_MESSAGE_SHOWN|1"])

        self._run(conn, mb)

        assert len(conn.named) == 1
        state, lua = conn.named[0]
        assert state == "DiplomacyActionView"
        assert "local agent = 1" in lua
        assert 'local text = "first[NEWLINE][NEWLINE]second"' in lua
        assert mb.unpresented_from(0, 1) == []
        assert len(mb.unpresented_from(0, 2)) == 1
        assert mb.last_inbound_sender(0) == 1

    def test_uses_animation_of_newest_message_that_has_one(self):
        mb = MessageMailbox()
        for text, anim in (("a", "HAPPY_POSITIVE"), ("b", "UNHAPPY_NEGATIVE"), ("c", "")):
            mb.post(Message(
                from_player=1, to_player=0, text=text, direction="out",
                notified=False, presented=False, animation=anim,
            ))
        conn = _Conn(named_lines=["LEADER_MESSAGE_SHOWN|1"])

        self._run(conn, mb)

        assert 'local chosenAnim = "UNHAPPY_NEGATIVE"' in conn.named[0][1]

    def test_nothing_to_show_makes_no_call(self):
        conn = _Conn()
        self._run(conn, MessageMailbox())
        assert conn.named == []

    def test_busy_screen_makes_messages_due_again(self):
        mb = MessageMailbox()
        _to_human(mb, "a")
        mb.mark_notified(0, 1)
        conn = _Conn(named_lines=["ERR:LEADER_SCREEN_BUSY"])

        self._run(conn, mb)

        assert len(mb.unpresented_from(0, 1)) == 1
        assert mb.unnotified_senders(0) == [1]

    def test_absent_state_makes_messages_due_again(self):
        """execute_in_named_state returns [] when the state does not exist."""
        mb = MessageMailbox()
        _to_human(mb, "a")
        mb.mark_notified(0, 1)
        self._run(_Conn(named_lines=[]), mb)
        assert mb.unnotified_senders(0) == [1]

    def test_connection_error_makes_messages_due_again(self):
        mb = MessageMailbox()
        _to_human(mb, "a")
        mb.mark_notified(0, 1)
        self._run(_Conn(named_error=RuntimeError("gone")), mb)
        assert len(mb.unpresented_from(0, 1)) == 1
        assert mb.unnotified_senders(0) == [1]
