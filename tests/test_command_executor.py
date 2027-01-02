"""What an agent may send: the checks of a command's params (commands.py) and
of a whole batch (command_executor.py)."""

from __future__ import annotations

import asyncio
import inspect
import json
import re
from importlib.resources import files
from typing import TypedDict, Unpack

import pytest

from civ_mcp.command_executor import execute_commands
from civ_mcp.commands import ParamError, ResourceList, bind_params, command
from civ_mcp.game_state import GameState
from civ_mcp.lua._helpers import FreeText
from civ_mcp.lua.congress import build_congress_vote

# A value that would close the Lua string it is interpolated into.
_INJECTION = 'TECH_X" end print("pwned") --'


class _Terms(TypedDict, total=False):
    gold: int
    resources: ResourceList
    cities: list[tuple[int, int]]


class _FakeGame:
    """Stand-in for GameState: records what reached a command method."""

    def __init__(self):
        self.calls: list[tuple] = []
        self.conn = "not a command"
        # The change tracker's state; its reads fail on this conn and the
        # batch runs without them.
        self._change_notes: list[str] = []
        self._congress_due_turn = None

    @command
    async def set_research(self, tech_name: str) -> str:
        self.calls.append(("set_research", tech_name))
        return f"RESEARCHING|{tech_name}"

    @command
    async def move_unit(
        self, unit_id: int, target_x: int, improvement: str | None = None
    ) -> str:
        self.calls.append(("move_unit", unit_id, target_x, improvement))
        return "MOVING_TO"

    @command
    async def deal(self, other: int, **terms: Unpack[_Terms]) -> str:
        return "DEAL"

    @command
    async def answer(self, accept: bool, proposal_id: str | int | None = None) -> str:
        return "ANSWERED"

    @command
    async def say(self, text: FreeText) -> str:
        return "SAID"

    @command
    async def assign(self, slots: dict[int, str]) -> str:
        return "ASSIGNED"

    @command
    async def fail(self) -> str:
        raise RuntimeError("boom")

    async def not_a_command(self) -> str:
        self.calls.append(("not_a_command",))
        return "should never run"


_GAME = _FakeGame()


def _run(gs, commands) -> str:
    lines = asyncio.run(execute_commands(gs, json.dumps(commands)))
    assert isinstance(lines, list) and all(isinstance(s, str) for s in lines)
    return "\n".join(lines)


class TestBindParams:
    @pytest.mark.parametrize(
        "value",
        [
            _INJECTION, "a b", "x)", "a.b", "a-b", "line\nbreak", 'quote"',
            "single'", "[[x]]", 5, None, ["X"],
        ],
    )
    def test_strings_are_identifiers(self, value):
        with pytest.raises(ParamError, match="tech_name"):
            bind_params(_GAME.set_research, {"tech_name": value})

    def test_ints(self):
        assert bind_params(
            _GAME.move_unit, {"unit_id": "4", "target_x": 1.0}
        ) == {"unit_id": 4, "target_x": 1}
        for bad in ("0) print(1) --", "Game", True, 1.5, None, [1], float("nan")):
            with pytest.raises(ParamError, match="unit_id must be an integer"):
                bind_params(_GAME.move_unit, {"unit_id": bad, "target_x": 1})

    def test_optional_params_take_null(self):
        params = {"unit_id": 1, "target_x": 1, "improvement": None}
        assert bind_params(_GAME.move_unit, params) == params

    def test_bools_may_be_words(self):
        for value, expected in ((True, True), ("true", True), ("No", False)):
            assert bind_params(_GAME.answer, {"accept": value}) == {"accept": expected}
        # Not taken for a refusal, which cannot be undone
        for bad in ("maybe", 1, None):
            with pytest.raises(ParamError, match="accept must be true or false"):
                bind_params(_GAME.answer, {"accept": bad})

    def test_an_id_of_digits_keeps_its_zeros(self):
        for value in ("012345678901", 123456789012, "3f9a1c0b72de"):
            bound = bind_params(_GAME.answer, {"accept": True, "proposal_id": value})
            assert bound["proposal_id"] == value

    def test_free_text_is_wrapped(self):
        text = 'Hello "friend"; shall we trade?'
        assert bind_params(_GAME.say, {"text": text}) == {"text": FreeText(text)}
        with pytest.raises(ParamError):
            bind_params(_GAME.say, {"text": 5})

    def test_keys_and_values_of_an_object(self):
        bound = bind_params(_GAME.assign, {"slots": {"0": "POLICY_A"}})
        assert bound == {"slots": {0: "POLICY_A"}}
        for bad in ({"0": _INJECTION}, {'0"] = x --': "NONE"}, ["POLICY_A"]):
            with pytest.raises(ParamError, match="slots"):
                bind_params(_GAME.assign, {"slots": bad})

    def test_typed_keyword_params(self):
        bound = bind_params(
            _GAME.deal,
            {"other": 3, "gold": "5", "resources": "RESOURCE_IRON:20", "cities": [[0, "7"]]},
        )
        assert bound == {
            "other": 3, "gold": 5, "resources": [("RESOURCE_IRON", 20)], "cities": [(0, 7)],
        }
        for bad in ({"cities": [[1]]}, {"cities": [7]}, {"cities": "0,7"}, {"gould": 5}):
            with pytest.raises(ParamError):
                bind_params(_GAME.deal, {"other": 3, **bad})

    def test_names_are_checked(self):
        with pytest.raises(ParamError, match=r"unknown parameter 'x' \(it takes: tech_name\)"):
            bind_params(_GAME.set_research, {"tech_name": "A", "x": 1})
        with pytest.raises(ParamError, match="missing parameter: unit_id, target_x"):
            bind_params(_GAME.move_unit, {})

    def test_old_names_still_work(self):
        """Diary plans written against older instructions use them."""
        bound = bind_params(_GAME.move_unit, {"unit_index": 5, "target_x": 1})
        assert bound["unit_id"] == 5


class TestFreeText:
    """Free text can only become Lua through .quoted()."""

    HOSTILE = 'hi" ) os.exit() --\\\nnext'

    def test_string_interpolation_is_refused(self):
        text = FreeText(self.HOSTILE)
        with pytest.raises(TypeError):
            f"local text = {text}"
        with pytest.raises(TypeError):
            str(text)
        with pytest.raises(TypeError):
            "local text = " + text
        with pytest.raises(TypeError):
            "local text = %s" % text

    def test_raw_and_quoted(self):
        text = FreeText(self.HOSTILE)
        assert text.raw() == self.HOSTILE
        assert text.quoted() == '"hi\\" ) os.exit() --\\\\\\nnext"'

    def test_only_wraps_strings(self):
        with pytest.raises(TypeError):
            FreeText(5)

    def test_chat_builder_requires_free_text(self):
        from civ_mcp.handoff import build_send_chat_message_lua

        with pytest.raises(TypeError):
            build_send_chat_message_lua(1, 0, self.HOSTILE)
        lua = build_send_chat_message_lua(1, 0, FreeText(self.HOSTILE))
        # The builder turns line breaks into the game's [NEWLINE] tag.
        shown = FreeText(self.HOSTILE.replace("\n", "[NEWLINE]"))
        assert f"local text = {shown.quoted()} " in lua


class TestBatchValidation:
    _GOOD = {"action": "set_research", "params": {"tech_name": "TECH_X"}}

    def test_valid_command_reaches_the_method(self):
        gs = _FakeGame()
        assert _run(gs, [self._GOOD]) == "set_research: RESEARCHING|TECH_X"
        assert gs.calls == [("set_research", "TECH_X")]

    def test_one_bad_command_refuses_the_batch_and_all_are_named(self):
        gs = _FakeGame()
        out = _run(
            gs,
            [
                self._GOOD,
                {"action": "set_research", "params": {"tech_name": _INJECTION}},
                {"action": "set_research", "params": {"tech": "TECH_Y"}},
                {"action": "end_turn"},
                "end_turn",
            ],
        )
        assert gs.calls == []
        assert out.startswith("Error: nothing was executed")
        assert "- command 2: set_research: tech_name may only contain" in out
        assert "- command 3: set_research: unknown parameter 'tech'" in out
        assert "- command 4: unknown action 'end_turn'" in out
        assert "- command 5: must be an object" in out
        assert "command 1:" not in out

    @pytest.mark.parametrize(
        "action", ["not_a_command", "conn", "calls", "__class__", "__init__", None, 5]
    )
    def test_only_commands_are_reachable(self, action):
        gs = _FakeGame()
        assert "unknown action" in _run(gs, [{"action": action, "params": {}}])
        assert gs.calls == []

    @pytest.mark.parametrize("text", ["{", '{"action": "x"}', '"x"'])
    def test_not_a_list_of_commands(self, text):
        (line,) = asyncio.run(execute_commands(_FakeGame(), text))
        assert line.startswith("Error: nothing was executed")

    def test_an_empty_batch(self):
        assert _run(_FakeGame(), []) == "No commands to execute."

    def test_a_command_that_raises_does_not_stop_the_batch(self, caplog):
        out = _run(_FakeGame(), [{"action": "fail"}, self._GOOD])
        assert out.splitlines() == ["fail: ERROR — boom", "set_research: RESEARCHING|TECH_X"]
        assert "RuntimeError" in caplog.text  # with its traceback


class TestGameStateCommands:
    """The real commands against the agents' instructions."""

    COMMANDS = {
        name: method
        for name, method in inspect.getmembers(GameState)
        if getattr(method, "is_command", False)
    }

    def _documented(self) -> list[dict]:
        """Every example command in the instructions."""
        text = (files("civ_mcp") / "INSTRUCTIONS.md").read_text(encoding="utf-8")
        decoder = json.JSONDecoder()
        found = []
        for m in re.finditer(r'\{"action": "\w+", "params"', text):
            found.append(decoder.raw_decode(text, m.start())[0])
        return found

    def test_the_documented_commands_are_the_commands(self):
        assert {c["action"] for c in self._documented()} == set(self.COMMANDS)

    def test_the_documented_params_are_accepted(self):
        gs = GameState.__new__(GameState)
        for cmd in self._documented():
            # Placeholders that stand for a name or a number
            text = json.dumps(cmd["params"]).replace("...", "X").replace("<slot_index>", "0")
            bind_params(getattr(gs, cmd["action"]), json.loads(text))

    def test_the_game_shows_the_result_of_each_before_the_next(self):
        """Through run_command, or with a sync by the executor."""
        nothing_to_wait_for = {"send_message", "place_map_tack", "remove_map_tack"}
        for name, method in self.COMMANDS.items():
            if method.sync_after or name in nothing_to_wait_for:
                continue
            # The capture command shares its method with end_turn
            assert re.search(
                r"run_command\(|self\._resolve_city_capture\(", inspect.getsource(method)
            ), name


class TestCongressVotesAreInts:
    def test_numeric_votes_build(self):
        lua = build_congress_vote("-55", 2, 3, 4)
        assert "local hash = -55\n" in lua
        assert "local option = 2\n" in lua
        assert "local targetIndex = 3\n" in lua
        assert "local numVotes = 4\n" in lua
        assert "__MCP_" not in lua

    def test_non_numeric_vote_field_raises(self):
        with pytest.raises((ValueError, TypeError)):
            build_congress_vote(1, "os", 0, 1)
