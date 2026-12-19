"""Tests for the server window's reading of install statuses."""

from civ_mcp.gui import _AMBER, _GREEN, _RED, _status_colour


class TestStatusColour:
    def test_in_place(self):
        for status in (
            "installed",
            "updated",
            "present",
            "installed|install_count=2",
            "installed|hook=engine|install_count=1",
        ):
            assert _status_colour(status) == _GREEN, status

    def test_screen_not_opened_yet(self):
        assert _status_colour("absent") == _AMBER

    def test_failures(self):
        for status in ("failed: state gone", "unknown", "no_handoff", ""):
            assert _status_colour(status) == _RED, status
