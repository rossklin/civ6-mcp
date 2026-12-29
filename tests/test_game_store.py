"""Game store: data filed by turn, the diary in it, and the game key."""

from __future__ import annotations

import asyncio
import json
import types

import pytest

from civ_mcp import diary, game_store
from civ_mcp.connection import LOCAL_PLAYER_EXPR
from civ_mcp.game_state import GameState
from civ_mcp.game_store import GameStore, load_store, save_store
from civ_mcp.lua.game_key import (
    build_game_key_query,
    new_game_id,
    parse_civ_name,
    parse_game_key,
)


@pytest.fixture
def path(tmp_path):
    return tmp_path / "game_abc.json"


# ---------------------------------------------------------------------------
# Store file
# ---------------------------------------------------------------------------


class TestStoreFile:
    def test_path_is_named_by_game_id(self):
        assert game_store.store_path("abc").name == "game_abc.json"

    def test_missing_file_is_empty(self, path):
        assert load_store(path).turns == {}

    def test_round_trip(self, path):
        store = GameStore()
        store.turn(12)["messages"] = [{"text": "hi"}]
        store.turn(3)["diaries"] = {"maya": {"notes": "n"}}
        save_store(path, store)
        data = json.loads(path.read_text(encoding="utf-8"))
        assert list(data["turns"]) == ["3", "12"]  # sorted by turn
        assert load_store(path).turns == store.turns

    def test_empty_turns_not_written(self, path):
        store = GameStore()
        store.turn(4)
        store.turn(5)["diaries"] = {"maya": {}}
        save_store(path, store)
        assert sorted(load_store(path).turns) == [5]

    def test_skips_bad_turns(self, path, caplog):
        path.write_text(
            json.dumps({"turns": {"x": {}, "3": {"diaries": {}}, "4": "bad"}}),
            encoding="utf-8",
        )
        assert load_store(path).turns == {3: {"diaries": {}}}
        assert "bad turn key" in caplog.text
        assert "not an object" in caplog.text

    def test_unreadable_file_raises(self, path):
        path.write_text("{not json", encoding="utf-8")
        with pytest.raises(json.JSONDecodeError):
            load_store(path)

    def test_drop_after_and_from(self):
        store = GameStore(turns={t: {"x": 1} for t in (8, 9, 10, 11)})
        assert store.drop_after(10) == [11]
        assert store.drop_from(9) == [9, 10]
        assert sorted(store.turns) == [8]

    def test_drop_turns_from_file(self, path):
        # A save of turn 9 was loaded.
        store = GameStore(turns={t: {"x": t} for t in (8, 9, 10)})
        save_store(path, store)
        assert game_store.drop_turns_from(path, 9) == [9, 10]
        assert sorted(load_store(path).turns) == [8]

    def test_drop_turns_after_file(self, path):
        # Server start at turn 9: the current turn is kept.
        store = GameStore(turns={t: {"x": t} for t in (8, 9, 10)})
        save_store(path, store)
        assert game_store.drop_turns_after(path, 9) == [10]
        assert sorted(load_store(path).turns) == [8, 9]

    def test_nothing_to_drop_leaves_file_alone(self, path):
        save_store(path, GameStore(turns={8: {"x": 8}}))
        before = path.stat().st_mtime_ns
        assert game_store.drop_turns_after(path, 9) == []
        assert path.stat().st_mtime_ns == before

    def test_drop_turns_from_unreadable_file_leaves_it(self, path):
        path.write_text("{not json", encoding="utf-8")
        with pytest.raises(json.JSONDecodeError):
            game_store.drop_turns_from(path, 9)
        assert path.read_text(encoding="utf-8") == "{not json"


# ---------------------------------------------------------------------------
# Diary
# ---------------------------------------------------------------------------


class TestRecordEntry:
    def test_writes_entry_under_turn_and_civ(self):
        store = GameStore()
        diary.record_entry(store, "zulu", 10, "attack", "domination", "walls")
        entry = store.turns[10]["diaries"]["zulu"]
        assert entry["next_turn_plan"] == "attack"
        assert entry["long_term_plans"] == "domination"
        assert entry["notes"] == "walls"
        assert "timestamp" in entry

    def test_second_write_same_turn(self):
        store = GameStore()
        diary.record_entry(store, "zulu", 10, "plan A", "ltp A", "note 1")
        diary.record_entry(store, "zulu", 10, "plan B", "", "note 2")
        e = diary.get_entry(store, "zulu", 10)
        assert e["next_turn_plan"] == "plan B"
        assert e["long_term_plans"] == "ltp A"  # empty keeps the earlier one
        assert e["notes"] == "note 1\nnote 2"

    def test_civs_are_separate(self):
        store = GameStore()
        diary.record_entry(store, "zulu", 10, "zp", "", "zn")
        diary.record_entry(store, "maya", 10, "mp", "", "mn")
        assert diary.plans_for_turn(store, "zulu", 11)["next_turn_plan"] == "zp"
        assert diary.plans_for_turn(store, "maya", 11)["notes"] == "[T10] mn"

    def test_keeps_other_parts_of_the_turn(self):
        store = GameStore()
        store.turn(10)["messages"] = [{"text": "hi"}]
        diary.record_entry(store, "zulu", 10, "p", "", "")
        assert store.turns[10]["messages"] == [{"text": "hi"}]

    def test_reload_then_write_starts_turn_fresh(self):
        # A save of turn 10 loaded: the store drops turn 10 and later, so
        # the next write does not merge into the abandoned game's entry.
        store = GameStore()
        diary.record_entry(store, "zulu", 9, "p9", "ltp9", "n9")
        diary.record_entry(store, "zulu", 10, "old", "old ltp", "old note")
        store.drop_from(10)
        diary.record_entry(store, "zulu", 10, "new", "", "new note")
        e = diary.get_entry(store, "zulu", 10)
        assert e["notes"] == "new note"
        assert "long_term_plans" not in e
        assert diary.plans_for_turn(store, "zulu", 11)["long_term_plans"] == "ltp9"


class TestPlansForTurn:
    def test_empty(self):
        assert diary.plans_for_turn(GameStore(), "zulu", 5) == {
            "next_turn_plan": "",
            "long_term_plans": "",
            "notes": "",
        }

    def test_uses_previous_turn_plan_and_ignores_later(self):
        store = GameStore()
        diary.record_entry(store, "zulu", 8, "p8", "ltp8", "n8")
        diary.record_entry(store, "zulu", 9, "p9", "", "n9")
        diary.record_entry(store, "zulu", 10, "p10", "ltp10", "n10")

        assert diary.plans_for_turn(store, "zulu", 10) == {
            "next_turn_plan": "p9",
            "long_term_plans": "ltp8",
            "notes": "[T8] n8\n[T9] n9",
        }

        # As after loading the save of turn 9.
        at9 = diary.plans_for_turn(store, "zulu", 9)
        assert at9["next_turn_plan"] == "p8"
        assert at9["notes"] == "[T8] n8"

    def test_no_stale_plan_when_previous_turn_missing(self):
        store = GameStore()
        diary.record_entry(store, "zulu", 5, "p5", "ltp", "")
        plans = diary.plans_for_turn(store, "zulu", 8)
        assert plans["next_turn_plan"] == ""
        assert plans["long_term_plans"] == "ltp"

    def test_turns_without_diary_are_skipped(self):
        store = GameStore()
        store.turn(6)["messages"] = [{"text": "hi"}]
        diary.record_entry(store, "zulu", 7, "p7", "", "n7")
        assert diary.plans_for_turn(store, "zulu", 8)["notes"] == "[T7] n7"

    def test_bad_entry_is_skipped(self, caplog):
        store = GameStore(turns={7: {"diaries": {"zulu": "bad"}}})
        assert diary.plans_for_turn(store, "zulu", 8)["notes"] == ""
        assert "not an object" in caplog.text


# ---------------------------------------------------------------------------
# Game key
# ---------------------------------------------------------------------------


class TestGameKey:
    def test_query_embeds_id(self):
        gid = new_game_id()
        lua = build_game_key_query(gid)
        assert f'"{gid}"' in lua
        assert "__MCP_" not in lua

    def test_parse(self):
        gid = new_game_id()
        key = parse_game_key(["noise", f"GAMEKEY|{gid}|1|37", "---END---"])
        assert key.game_id == gid
        assert key.created is True
        assert key.turn == 37

    def test_parse_error(self):
        with pytest.raises(RuntimeError, match="SET_PROPERTY"):
            parse_game_key(["ERR:SET_PROPERTY|nil method", "---END---"])

    def test_parse_rejects_unexpected_id(self):
        with pytest.raises(RuntimeError, match="unexpected game id"):
            parse_game_key(["GAMEKEY|../../evil|0|5"])

    def test_parse_no_result(self):
        with pytest.raises(RuntimeError, match="no result"):
            parse_game_key(["---END---"])


class TestCivName:
    def test_is_read_for_the_seat_in_gamecore(self):
        """update_diary asks for it while the other players move, when InGame
        queries are to be avoided. The stub has no execute_write."""
        sent: list[str] = []

        async def execute_read(lua):
            sent.append(lua)
            return ["CIVTYPE|CIVILIZATION_MAYA"]

        gs = GameState(types.SimpleNamespace(execute_read=execute_read))
        assert asyncio.run(gs.get_civ_name()) == "maya"
        # The text the connection replaces with the seat's player id.
        assert LOCAL_PLAYER_EXPR in sent[0]
        assert "__MCP_" not in sent[0]

    def test_parse_no_result(self):
        with pytest.raises(RuntimeError, match="no result"):
            parse_civ_name(["---END---"])
