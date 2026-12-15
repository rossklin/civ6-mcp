"""Diary storage: entries filed by turn, read as of a game turn."""

from __future__ import annotations

import json

import pytest

from civ_mcp import diary
from civ_mcp.lua.diary import (
    build_diary_key_query,
    new_game_id,
    parse_diary_key,
)


@pytest.fixture
def path(tmp_path):
    return tmp_path / "diary_zulu_42_abc.json"


class TestRecordEntry:
    def test_writes_entry_under_turn(self, path):
        diary.record_entry(path, 10, "attack", "domination", "walls matter")
        data = json.loads(path.read_text(encoding="utf-8"))
        entry = data["entries"]["10"]
        assert entry["next_turn_plan"] == "attack"
        assert entry["long_term_plans"] == "domination"
        assert entry["notes"] == "walls matter"
        assert "timestamp" in entry

    def test_second_write_same_turn(self, path):
        diary.record_entry(path, 10, "plan A", "ltp A", "note 1")
        diary.record_entry(path, 10, "plan B", "", "note 2")
        e = diary.load_entries(path)[10]
        assert e["next_turn_plan"] == "plan B"
        assert e["long_term_plans"] == "ltp A"  # empty keeps the earlier one
        assert e["notes"] == "note 1\nnote 2"

    def test_drops_later_turns(self, path):
        for t in (10, 11, 12):
            diary.record_entry(path, t, f"p{t}", "", "")
        dropped = diary.record_entry(path, 10, "redo", "", "")
        assert dropped == [11, 12]
        assert sorted(diary.load_entries(path)) == [10]

    def test_replace_discards_turn_entry(self, path):
        diary.record_entry(path, 9, "p9", "ltp9", "n9")
        diary.record_entry(path, 10, "old plan", "old ltp", "old note")
        diary.record_entry(path, 10, "new plan", "", "new note", replace=True)
        entries = diary.load_entries(path)
        assert entries[10]["next_turn_plan"] == "new plan"
        assert "long_term_plans" not in entries[10]
        assert entries[10]["notes"] == "new note"
        assert entries[9]["notes"] == "n9"  # earlier turns untouched
        # Long-term plans then come from the earlier turn.
        assert diary.plans_for_turn(entries, 11)["long_term_plans"] == "ltp9"

    def test_unreadable_file_is_not_overwritten(self, path):
        path.write_text("{not json", encoding="utf-8")
        with pytest.raises(json.JSONDecodeError):
            diary.record_entry(path, 10, "p", "", "")
        assert path.read_text(encoding="utf-8") == "{not json"


class TestPlansForTurn:
    def test_empty(self):
        assert diary.plans_for_turn({}, 5) == {
            "next_turn_plan": "",
            "long_term_plans": "",
            "notes": "",
        }

    def test_uses_previous_turn_plan_and_ignores_later(self, path):
        diary.record_entry(path, 8, "p8", "ltp8", "n8")
        diary.record_entry(path, 9, "p9", "", "n9")
        diary.record_entry(path, 10, "p10", "ltp10", "n10")
        entries = diary.load_entries(path)

        at10 = diary.plans_for_turn(entries, 10)
        assert at10 == {
            "next_turn_plan": "p9",
            "long_term_plans": "ltp8",
            "notes": "[T8] n8\n[T9] n9",
        }

        # As after loading the save of turn 9.
        at9 = diary.plans_for_turn(entries, 9)
        assert at9["next_turn_plan"] == "p8"
        assert at9["notes"] == "[T8] n8"

    def test_no_stale_plan_when_previous_turn_missing(self, path):
        diary.record_entry(path, 5, "p5", "ltp", "")
        plans = diary.plans_for_turn(diary.load_entries(path), 8)
        assert plans["next_turn_plan"] == ""
        assert plans["long_term_plans"] == "ltp"


class TestLoadEntries:
    def test_skips_bad_keys(self, path, caplog):
        path.write_text(
            json.dumps({"entries": {"x": {}, "3": {"notes": "ok"}, "4": "bad"}}),
            encoding="utf-8",
        )
        assert diary.load_entries(path) == {3: {"notes": "ok"}}
        assert "bad turn key" in caplog.text


class TestDiaryKey:
    def test_query_embeds_id(self):
        gid = new_game_id()
        lua = build_diary_key_query(gid)
        assert f'"{gid}"' in lua
        assert "__MCP_" not in lua

    def test_parse(self):
        gid = new_game_id()
        key = parse_diary_key(["noise", f"DIARYKEY|{gid}|1|37", "---END---"])
        assert key.game_id == gid
        assert key.created is True
        assert key.turn == 37

    def test_parse_error(self):
        with pytest.raises(RuntimeError, match="SET_PROPERTY"):
            parse_diary_key(["ERR:SET_PROPERTY|nil method", "---END---"])

    def test_parse_rejects_unexpected_id(self):
        with pytest.raises(RuntimeError, match="unexpected game id"):
            parse_diary_key(["DIARYKEY|../../evil|0|5"])

    def test_parse_no_result(self):
        with pytest.raises(RuntimeError, match="no result"):
            parse_diary_key(["---END---"])
