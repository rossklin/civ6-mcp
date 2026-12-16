"""Tests for the server-side message mailbox (message_mailbox.py)."""

import asyncio
import json

import pytest

from civ_mcp.game_store import GameStore, drop_turns_from, load_store, save_store
from civ_mcp.message_mailbox import Message, MessageMailbox


# ---------------------------------------------------------------------------
# Message
# ---------------------------------------------------------------------------


class TestMessage:
    def test_defaults(self):
        m = Message()
        assert m.message_id == ""
        assert m.from_player == -1
        assert m.to_player == -1
        assert m.text == ""
        assert m.turn == 0
        assert m.direction == ""


# ---------------------------------------------------------------------------
# MessageMailbox — posting
# ---------------------------------------------------------------------------


class TestPost:
    def test_post_assigns_id(self):
        mb = MessageMailbox()
        mid = mb.post(Message(from_player=0, to_player=1, text="hi", direction="out"))
        assert mid == mb.all_messages()[0].message_id
        assert len(mid) > 0

    def test_post_preserves_existing_id(self):
        mb = MessageMailbox()
        m = Message(message_id="fixed123", from_player=0, to_player=1, text="hi")
        mid = mb.post(m)
        assert mid == "fixed123"

    def test_post_appends_in_order(self):
        mb = MessageMailbox()
        mb.post(Message(from_player=0, to_player=1, text="first"))
        mb.post(Message(from_player=0, to_player=1, text="second"))
        msgs = mb.all_messages()
        assert len(msgs) == 2
        assert msgs[0].text == "first"
        assert msgs[1].text == "second"

    def test_inbound_sets_last_sender(self):
        mb = MessageMailbox()
        mb.post(Message(from_player=2, to_player=0, text="hello", direction="in"))
        assert mb.last_inbound_sender(0) == 2

    def test_outbound_does_not_set_last_sender(self):
        mb = MessageMailbox()
        mb.post(Message(from_player=0, to_player=2, text="hi", direction="out"))
        assert mb.last_inbound_sender(2) is None


# ---------------------------------------------------------------------------
# MessageMailbox — persistence in the game store
# ---------------------------------------------------------------------------


@pytest.fixture
def path(tmp_path):
    return tmp_path / "game_abc.json"


def _msg(text, turn, frm=1, to=0, **kw):
    return Message(from_player=frm, to_player=to, text=text, turn=turn, **kw)


class TestPersistence:
    def test_post_is_filed_under_its_turn(self, path):
        mb = MessageMailbox()
        mb.bind(path)
        mb.post(_msg("a", 9))
        mb.post(_msg("b", 10))
        store = load_store(path)
        assert [m["text"] for m in store.turns[9]["messages"]] == ["a"]
        assert [m["text"] for m in store.turns[10]["messages"]] == ["b"]

    def test_unbound_keeps_memory_only(self, path):
        mb = MessageMailbox()
        mb.post(_msg("a", 9))
        assert mb.path is None
        assert not path.exists()

    def test_new_mailbox_loads_stored_messages(self, path):
        mb = MessageMailbox()
        mb.bind(path)
        mb.post(_msg("a", 9, animation="ANGRY", notified=False, presented=False))
        mb.post(_msg("b", 10, frm=2))

        restarted = MessageMailbox()
        restarted.bind(path)
        msgs = restarted.all_messages()
        assert [m.text for m in msgs] == ["a", "b"]
        assert msgs[0] == mb.all_messages()[0]  # every field survives
        assert restarted.unnotified_senders(0) == [1]

    def test_flag_changes_are_written(self, path):
        mb = MessageMailbox()
        mb.bind(path)
        mb.post(_msg("a", 10, notified=False, presented=False))
        mb.mark_notified(0, 1)
        assert load_store(path).turns[10]["messages"][0]["notified"] is True
        msgs = mb.unpresented_from(0, 1)
        mb.reset_notified(msgs)
        assert load_store(path).turns[10]["messages"][0]["notified"] is False
        mb.mark_presented(msgs)
        stored = load_store(path).turns[10]["messages"][0]
        assert stored["presented"] is True and stored["notified"] is True

    def test_keeps_other_parts_of_the_store(self, path):
        store = GameStore()
        store.turn(10)["diaries"] = {"maya": {"notes": "n"}}
        save_store(path, store)
        mb = MessageMailbox()
        mb.bind(path)
        mb.post(_msg("a", 10))
        assert load_store(path).turns[10]["diaries"] == {"maya": {"notes": "n"}}

    def test_messages_posted_before_bind_are_written(self, path):
        mb = MessageMailbox()
        mb.post(_msg("early", 10))
        mb.bind(path)
        assert [m.text for m in mb.all_messages()] == ["early"]
        assert load_store(path).turns[10]["messages"][0]["text"] == "early"

    def test_rebind_same_file_does_not_reread(self, path):
        mb = MessageMailbox()
        mb.bind(path)
        mb.post(_msg("t9", 9))
        save_store(path, GameStore())  # changed behind the mailbox's back
        mb.bind(path)
        assert [m.text for m in mb.all_messages()] == ["t9"]

    def test_reload_rereads_pruned_file(self, path):
        mb = MessageMailbox()
        mb.bind(path)
        for t in (9, 10, 11):
            mb.post(_msg(f"t{t}", t))
        # A save of turn 10 was loaded: the store drops turn 10 and later.
        drop_turns_from(path, 10)
        mb.bind(path, reload=True)
        assert [m.text for m in mb.all_messages()] == ["t9"]

    def test_switching_game_replaces_messages(self, path, tmp_path):
        mb = MessageMailbox()
        mb.bind(path)
        mb.post(_msg("game 1", 10))
        other = tmp_path / "game_def.json"
        mb.bind(other)
        assert mb.all_messages() == []
        mb.bind(path)
        assert [m.text for m in mb.all_messages()] == ["game 1"]

    def test_unreadable_file_stays_unbound_and_untouched(self, path, caplog):
        path.write_text("{not json", encoding="utf-8")
        mb = MessageMailbox()
        mb.bind(path)
        assert mb.path is None
        mb.post(_msg("a", 10))
        assert path.read_text(encoding="utf-8") == "{not json"
        assert "could not read" in caplog.text

    def test_bad_stored_message_is_skipped(self, path, caplog):
        path.write_text(
            json.dumps({"turns": {"5": {"messages": [
                {"from_player": 1, "to_player": 0, "text": "ok", "turn": 5},
                {"from_player": "1", "text": "bad"},
                "not a message",
            ]}}}),
            encoding="utf-8",
        )
        mb = MessageMailbox()
        mb.bind(path)
        assert [m.text for m in mb.all_messages()] == ["ok"]
        assert "skipping stored message" in caplog.text

    def test_reply_routing_rebuilt_from_stored_messages(self, path):
        mb = MessageMailbox()
        mb.bind(path)
        mb.post(_msg("from 1", 9, frm=1, to=0, direction="out"))
        mb.post(_msg("from 2", 10, frm=2, to=0, direction="out"))
        restarted = MessageMailbox()
        restarted.bind(path)
        assert restarted.last_inbound_sender(0) == 2


# ---------------------------------------------------------------------------
# Server: attaching the game store (start and save load)
# ---------------------------------------------------------------------------


class _Game:
    """Stand-in GameState answering the game store location."""

    def __init__(self, path, turn, error=None):
        self.path, self.turn, self.error = path, turn, error

    async def get_store_location(self):
        if self.error is not None:
            raise self.error
        return self.path, self.turn


class TestAttachGameStore:
    def _stored(self, path, turns=(8, 9, 10)):
        mb = MessageMailbox()
        mb.bind(path)
        for t in turns:
            mb.post(_msg(f"t{t}", t))

    def _attach(self, game, mb, after_load):
        from civ_mcp import server

        asyncio.run(server._attach_game_store(game, mb, after_load=after_load))

    def test_server_start_keeps_current_turn(self, path):
        self._stored(path)
        mb = MessageMailbox()
        self._attach(_Game(path, 9), mb, after_load=False)
        assert mb.path == path
        assert [m.text for m in mb.all_messages()] == ["t8", "t9"]
        assert sorted(load_store(path).turns) == [8, 9]

    def test_save_load_drops_loaded_turn(self, path):
        self._stored(path)
        mb = MessageMailbox()
        mb.bind(path)
        self._attach(_Game(path, 9), mb, after_load=True)
        assert [m.text for m in mb.all_messages()] == ["t8"]
        assert sorted(load_store(path).turns) == [8]

    def test_unreadable_game_key_is_logged(self, path, caplog):
        mb = MessageMailbox()
        self._attach(_Game(path, 9, RuntimeError("no game")), mb, after_load=True)
        assert mb.path is None
        assert "could not read the game key" in caplog.text


# ---------------------------------------------------------------------------
# MessageMailbox — queries
# ---------------------------------------------------------------------------


class TestForPlayer:
    def test_incoming_and_outgoing(self):
        mb = MessageMailbox()
        mb.post(Message(from_player=0, to_player=1, text="out", direction="out"))
        mb.post(Message(from_player=2, to_player=0, text="in", direction="in"))
        msgs = mb.for_player(0)
        assert len(msgs) == 2
        assert msgs[0].text == "out"
        assert msgs[1].text == "in"

    def test_excludes_other_players(self):
        mb = MessageMailbox()
        mb.post(Message(from_player=1, to_player=2, text="not me"))
        assert mb.for_player(0) == []

    def test_limit_caps_newest(self):
        mb = MessageMailbox()
        for i in range(10):
            mb.post(Message(from_player=0, to_player=1, text=f"m{i}"))
        msgs = mb.for_player(0, limit=3)
        assert len(msgs) == 3
        assert msgs[-1].text == "m9"
        assert msgs[0].text == "m7"


class TestLastInboundSender:
    def test_most_recent_wins(self):
        mb = MessageMailbox()
        mb.post(Message(from_player=1, to_player=0, text="a", direction="in"))
        mb.post(Message(from_player=2, to_player=0, text="b", direction="in"))
        assert mb.last_inbound_sender(0) == 2

    def test_set_explicitly(self):
        mb = MessageMailbox()
        mb.set_last_inbound_sender(0, 3)
        assert mb.last_inbound_sender(0) == 3

    def test_unknown_player_returns_none(self):
        mb = MessageMailbox()
        assert mb.last_inbound_sender(99) is None
