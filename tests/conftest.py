"""Shared pytest fixtures."""

import pytest

from civ_mcp import seats as seats_mod


@pytest.fixture(autouse=True)
def _no_seat_token_leak():
    """Tests that call tool functions directly set the seat token themselves
    (the seat_tool wrapper does it in the server).  Clear it afterwards so a
    token never carries over into the next test."""
    yield
    seats_mod.set_seat_token(None)


@pytest.fixture(autouse=True)
def _no_diplomacy_clear_after_batches(monkeypatch):
    """execute_commands ends a batch with the diplomacy clean-up of end_turn.
    Tests that run a batch against a stub game have no diplomacy to clear,
    and the clean-up's queries would eat the replies they queued. A test of
    the clean-up itself sets command_executor.clear_diplomacy_after_batch
    again."""
    from civ_mcp import command_executor

    async def nothing(gs):
        return None

    monkeypatch.setattr(command_executor, "clear_diplomacy_after_batch", nothing)
