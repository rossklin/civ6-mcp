"""Tests for command_executor param conversion (legacy names, accept strings)."""

from __future__ import annotations

import asyncio
import json

import pytest

from civ_mcp.command_executor import (
    ParamError,
    _bind_to_signature,
    _convert_params,
    execute_commands,
    sanitize_params,
)
from civ_mcp.lua._helpers import FreeText
from civ_mcp.lua.congress import build_congress_vote

# A value that would close the Lua string it is interpolated into.
_INJECTION = 'TECH_X" end print("pwned") --'


class _FakeGame:
    """Stand-in for GameState: records what reached a command method."""

    def __init__(self):
        self.calls: list[tuple] = []
        self.conn = "not a command"
        # The change tracker's state; its reads fail on this conn and the
        # batch runs without them.
        self._effect_seq = None
        self._change_notes: list[str] = []
        self._congress_due_turn = None

    async def set_research(self, tech_name: str) -> str:
        self.calls.append(("set_research", tech_name))
        return f"RESEARCHING|{tech_name}"

    async def move_unit(self, unit_id: int, target_x: int, target_y: int) -> str:
        self.calls.append(("move_unit", unit_id, target_x, target_y))
        return "MOVING_TO"

    async def unit_action(
        self, unit_id: int, unit_action: str, improvement: str | None = None
    ) -> str:
        self.calls.append(("unit_action", unit_id, unit_action, improvement))
        return "OK"

    async def _private(self) -> str:
        self.calls.append(("_private",))
        return "should never run"

    def not_async(self) -> str:
        self.calls.append(("not_async",))
        return "should never run"


def _run(gs, commands) -> str:
    lines = asyncio.run(execute_commands(gs, json.dumps(commands)))
    assert isinstance(lines, list) and all(isinstance(s, str) for s in lines)
    return "\n".join(lines)


class TestSanitizeParams:
    def test_documented_params_pass(self):
        params = {
            "city_id": 3,
            "item_type": "UNIT",
            "item_name": "UNIT_WARRIOR",
            "target_x": None,
        }
        assert sanitize_params("set_city_production", params) == params

    def test_structured_params_pass(self):
        assert sanitize_params(
            "set_policies", {"assignments": {"0": "POLICY_AGOGE", "1": "NONE"}}
        )
        assert sanitize_params(
            "set_policies",
            {"assignments": [{"slot": -123, "policy": "POLICY_AGOGE"}]},
        )

    @pytest.mark.parametrize(
        "value",
        [
            _INJECTION,
            "a b",
            "x)",
            "a.b",
            "a-b",
            "line\nbreak",
            'quote"',
            "single'",
            "[[x]]",
        ],
    )
    def test_strings_with_lua_syntax_are_rejected(self, value):
        with pytest.raises(ParamError):
            sanitize_params("set_research", {"tech_name": value})

    def test_nested_values_are_checked(self):
        with pytest.raises(ParamError):
            sanitize_params("set_policies", {"assignments": {"0": _INJECTION}})
        with pytest.raises(ParamError):
            sanitize_params(
                "set_policies", {"assignments": [{"slot": "1} os.exit() --"}]}
            )
        with pytest.raises(ParamError):
            sanitize_params("set_policies", {"assignments": {'0"] = x --': "NONE"}})

    def test_parameter_names_are_checked(self):
        with pytest.raises(ParamError):
            sanitize_params("set_research", {"tech name": "TECH_X"})

    def test_routing_ints_are_coerced_or_rejected(self):
        assert sanitize_params("propose_trade", {"other_player_id": "2"}) == {
            "other_player_id": 2
        }
        assert sanitize_params("propose_trade", {"offer_gold": 100.0}) == {
            "offer_gold": 100
        }
        for bad in ("0) print(1) --", "Game", True, 1.5, None, [1]):
            with pytest.raises(ParamError):
                sanitize_params("propose_trade", {"other_player_id": bad})

    def test_resource_lists_allow_commas_only(self):
        ok = {"offer_resources": "RESOURCE_IRON, RESOURCE_HORSES"}
        assert sanitize_params("propose_trade", ok) == ok
        with pytest.raises(ParamError):
            sanitize_params("propose_trade", {"offer_resources": 'RESOURCE_IRON"]'})

    def test_free_text_only_for_the_listed_param(self):
        text = 'Hello "friend"; shall we trade?'
        clean = sanitize_params("send_message", {"text": text})
        assert clean == {"text": FreeText(text)}
        # Sanitizing twice (server, then executor) keeps the one wrapper.
        assert sanitize_params("send_message", clean) == clean
        with pytest.raises(ParamError):
            sanitize_params("set_research", {"text": text})
        with pytest.raises(ParamError):
            sanitize_params("send_message", {"text": 5})

    def test_non_finite_numbers_and_deep_nesting_rejected(self):
        with pytest.raises(ParamError):
            sanitize_params("move_unit", {"unit_id": float("nan")})
        with pytest.raises(ParamError):
            sanitize_params("set_policies", {"assignments": [[[[1]]]]})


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


class TestBindToSignature:
    def test_unknown_parameter_rejected(self):
        with pytest.raises(ParamError, match="unknown parameter"):
            _bind_to_signature(_FakeGame().set_research, {"tech_name": "A", "x": 1})

    def test_int_parameters_must_be_ints(self):
        method = _FakeGame().move_unit
        assert _bind_to_signature(
            method, {"unit_id": "4", "target_x": 1.0, "target_y": 2}
        ) == {"unit_id": 4, "target_x": 1, "target_y": 2}
        for bad in ("Game", True, 1.5, None):
            with pytest.raises(ParamError):
                _bind_to_signature(method, {"unit_id": bad})

    def test_string_parameters_must_be_strings(self):
        with pytest.raises(ParamError):
            _bind_to_signature(_FakeGame().set_research, {"tech_name": 5})

    def test_optional_parameter_accepts_null(self):
        method = _FakeGame().unit_action
        assert _bind_to_signature(method, {"improvement": None}) == {
            "improvement": None
        }
        with pytest.raises(ParamError):
            _bind_to_signature(method, {"unit_action": None})

    def test_real_game_state_signatures_are_supported(self):
        """Every annotation used by a GameState command must be one the
        binder understands, or that command would be refused outright."""
        import inspect

        from civ_mcp.game_state import GameState

        samples = {"int": 1, "str": "X", "bool": True, "list": [], "dict": {}}
        for name, method in inspect.getmembers(GameState, inspect.iscoroutinefunction):
            if name.startswith("_"):
                continue
            for pname, p in inspect.signature(method).parameters.items():
                if pname in ("self", "seat", "overview", "managed_ids"):
                    continue
                kind = str(p.annotation).replace(" | None", "").split("[")[0]
                assert kind in samples, f"{name}.{pname}: {p.annotation}"
                _bind_to_signature(method, {pname: samples[kind]})


class TestExecuteCommandsValidation:
    def test_valid_command_reaches_the_method(self):
        gs = _FakeGame()
        out = _run(gs, [{"action": "set_research", "params": {"tech_name": "TECH_X"}}])
        assert gs.calls == [("set_research", "TECH_X")]
        assert "RESEARCHING|TECH_X" in out

    def test_injection_never_reaches_the_method(self):
        gs = _FakeGame()
        out = _run(
            gs, [{"action": "set_research", "params": {"tech_name": _INJECTION}}]
        )
        assert gs.calls == []
        assert "BAD PARAMS" in out

    def test_int_param_given_lua_is_rejected(self):
        gs = _FakeGame()
        out = _run(
            gs,
            [
                {
                    "action": "move_unit",
                    "params": {"unit_id": "Game", "target_x": 1, "target_y": 2},
                }
            ],
        )
        assert gs.calls == []
        assert "BAD PARAMS" in out

    def test_private_and_non_command_attributes_unreachable(self):
        gs = _FakeGame()
        for action in ("_private", "not_async", "conn", "__class__"):
            out = _run(gs, [{"action": action, "params": {}}])
            assert "UNKNOWN" in out
        assert gs.calls == []

    def test_one_bad_command_does_not_block_the_rest(self):
        gs = _FakeGame()
        out = _run(
            gs,
            [
                {"action": "set_research", "params": {"tech_name": _INJECTION}},
                {"action": "set_research", "params": {"tech_name": "TECH_Y"}},
            ],
        )
        assert gs.calls == [("set_research", "TECH_Y")]
        assert "set_research: BAD PARAMS" in out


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


class TestConvertParams:
    def test_unit_id_passthrough(self):
        # unit_id is the engine's per-player unit ID — passed through verbatim.
        assert _convert_params({"unit_id": 5}) == {"unit_id": 5}

    def test_legacy_unit_index_alias(self):
        # Diary plans written before the unification used "unit_index" with
        # the same numeric value; it must still reach the method as unit_id.
        assert _convert_params({"unit_index": 5}) == {"unit_id": 5}

    def test_legacy_target_unit_index_alias(self):
        assert _convert_params({"target_unit_index": 7}) == {
            "target_unit_id": 7
        }

    def test_accept_string_coercion(self):
        assert _convert_params({"accept": "yes"}) == {"accept": True}
        assert _convert_params({"accept": "false"}) == {"accept": False}

    def test_other_params_untouched(self):
        params = {"target_x": 10, "target_y": 20, "improvement_name": "IMPROVEMENT_MINE"}
        assert _convert_params(params) == params
