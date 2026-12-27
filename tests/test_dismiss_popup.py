"""Tests for the popup clean-up (game_lifecycle.dismiss_popup)."""

import asyncio
import logging
import re

import pytest

from civ_mcp import game_lifecycle
from civ_mcp.lua import SENTINEL, build_cinematic_reset

# Popups that set the cinematic mode and restore the lens in their Close().
CINEMATIC = {"WonderBuiltPopup", "NaturalWonderPopup", "NaturalDisasterPopup"}


class FakeGame:
    """A stack of popups of which only the first is visible.

    ``hidden_for`` keeps the stack out of sight for that many cinematic
    checks, as between a popup's ShowPopup() and its first frame.
    """

    def __init__(self, stack, states, cinematic=None, broken=(), hidden_for=0):
        self.stack = list(stack)
        self.lua_states = dict(states)
        self.cinematic = bool(CINEMATIC & set(stack)) if cinematic is None else cinematic
        self.broken = set(broken)
        self.hidden_for = hidden_for
        self.lens_restores = 0
        self.probed: list[int] = []

    def _visible(self):
        return self.stack[0] if self.stack and not self.hidden_for else None

    async def execute_write(self, lua, timeout=5.0, perspective=True):
        if "CINEMATIC|" in lua:
            return self._cinematic_check("local reset = true" in lua)
        assert "RestoreActiveLens" not in lua
        assert "SetInterfaceMode" not in lua
        if "EXCL_VISIBLE" in lua:
            return ["EXCL_VISIBLE"] if self._visible() else []
        if "STILL_VISIBLE" in lua:
            return [f"STILL_VISIBLE|{self._visible()}"] if self._visible() else []
        return []

    def _cinematic_check(self, reset):
        if not self.cinematic:
            return ["CINEMATIC|NO"]
        if self._visible():
            return [f"CINEMATIC|POPUP|{self._visible()}"]
        if self.hidden_for:
            self.hidden_for -= 1
        if not reset:
            return ["CINEMATIC|STUCK"]
        self.cinematic = False
        self.lens_restores += 1
        return ["CINEMATIC|RESET"]

    async def execute_in_state(self, index, lua, timeout=5.0, perspective=True):
        if "GetID" in lua:
            self.probed.append(index)
            raise RuntimeError("ERR:Invalid Lua State")
        name = self.lua_states[index]
        if name in self.broken:
            raise RuntimeError("ERR:Invalid Lua State")
        if self._visible() != name:
            return []
        self.stack.pop(0)
        if name in CINEMATIC:
            self.cinematic = False
            self.lens_restores += 1
        return ["DISMISSED"]


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    async def instant(_seconds):
        return None

    monkeypatch.setattr(asyncio, "sleep", instant)


def _dismiss(game):
    return asyncio.run(game_lifecycle.dismiss_popup(game))


def test_a_wonder_popup_restores_the_lens_once():
    game = FakeGame(["WonderBuiltPopup"], {7: "WonderBuiltPopup"})
    assert _dismiss(game) == "Dismissed: WonderBuiltPopup"
    assert game.lens_restores == 1


def test_a_popup_revealed_by_the_one_above_is_not_probed_for():
    """The tech popup's state is looked at before the one above it closes."""
    game = FakeGame(
        ["HistoricMoments", "TechCivicCompletedPopup"],
        {5: "TechCivicCompletedPopup", 9: "HistoricMoments"},
    )
    assert _dismiss(game) == "Dismissed: HistoricMoments, TechCivicCompletedPopup"
    assert game.probed == []


@pytest.mark.parametrize(
    ("states", "broken"),
    [({}, ()), ({5: "EraCompletePopup"}, ("EraCompletePopup",))],
    ids=["unknown state", "state no longer answers"],
)
def test_a_popup_without_a_working_state_is_probed_for(states, broken):
    game = FakeGame(["EraCompletePopup"], states, broken=broken)
    _dismiss(game)
    assert {50, 199} <= set(game.probed)


def test_a_cinematic_mode_without_a_popup_is_reset(caplog):
    game = FakeGame([], {}, cinematic=True)
    with caplog.at_level(logging.WARNING):
        assert _dismiss(game) == "Dismissed: cinematic_camera"
    assert game.lens_restores == 1
    assert "left on without a popup" in caplog.text


def test_a_cinematic_popup_that_is_not_visible_yet_closes_itself():
    game = FakeGame(["WonderBuiltPopup"], {7: "WonderBuiltPopup"}, hidden_for=1)
    assert _dismiss(game) == "Dismissed: WonderBuiltPopup"
    assert game.lens_restores == 1


def test_nothing_to_do():
    game = FakeGame([], {})
    assert _dismiss(game) == "No popups to dismiss."
    assert game.lens_restores == 0


def test_a_failing_cinematic_check_is_logged(caplog):
    game = FakeGame([], {})

    def broken(reset):
        raise RuntimeError("boom")

    game._cinematic_check = broken
    with caplog.at_level(logging.WARNING):
        assert _dismiss(game) == "No popups to dismiss."
    assert "Cinematic mode check failed" in caplog.text


@pytest.mark.parametrize("reset", [True, False])
def test_reset_lua_placeholders_are_filled(reset):
    lua = build_cinematic_reset(["WonderBuiltPopup", "HistoricMoments"], reset)
    assert 'local popups = { "WonderBuiltPopup", "HistoricMoments" }' in lua
    assert f"local reset = {str(reset).lower()}" in lua
    assert not re.search(r"__MCP_[A-Z]", lua)
    assert SENTINEL in lua
