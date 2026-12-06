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
