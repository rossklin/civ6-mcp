"""Tests for autosave cleanup and for how an end-turn hang is reported.

The server used to restart the game and reload a save on a hang or on
repeated connection errors.  That is gone: a hang is reported to the agent.
"""

import os

from civ_mcp.game_lifecycle import cleanup_old_autosaves


# ---------------------------------------------------------------------------
# cleanup_old_autosaves
# ---------------------------------------------------------------------------


class TestCleanupAutosaves:
    def test_keeps_n_most_recent(self, tmp_path, monkeypatch):
        """With 12 saves and keep=8, the 4 oldest are deleted."""
        monkeypatch.setattr("civ_mcp.game_launcher.SINGLE_SAVE_DIR", str(tmp_path))
        # Create 12 fake saves with staggered mtimes
        for i in range(12):
            p = tmp_path / f"0_MCP_{i:04d}.Civ6Save"
            p.write_text("x")
            os.utime(p, (1000 + i, 1000 + i))

        cleanup_old_autosaves(keep=8)

        remaining = sorted(p.name for p in tmp_path.glob("0_MCP_*.Civ6Save"))
        assert len(remaining) == 8
        # The 8 newest (highest mtime) should survive
        expected = sorted(f"0_MCP_{i:04d}.Civ6Save" for i in range(4, 12))
        assert remaining == expected

    def test_no_delete_when_under_limit(self, tmp_path, monkeypatch):
        monkeypatch.setattr("civ_mcp.game_launcher.SINGLE_SAVE_DIR", str(tmp_path))
        for i in range(5):
            (tmp_path / f"0_MCP_{i:04d}.Civ6Save").write_text("x")

        cleanup_old_autosaves(keep=8)
        assert len(list(tmp_path.glob("0_MCP_*.Civ6Save"))) == 5

    def test_exactly_at_limit(self, tmp_path, monkeypatch):
        monkeypatch.setattr("civ_mcp.game_launcher.SINGLE_SAVE_DIR", str(tmp_path))
        for i in range(8):
            (tmp_path / f"0_MCP_{i:04d}.Civ6Save").write_text("x")

        cleanup_old_autosaves(keep=8)
        assert len(list(tmp_path.glob("0_MCP_*.Civ6Save"))) == 8


# ---------------------------------------------------------------------------
# Hangs are reported, never recovered from automatically
# ---------------------------------------------------------------------------


class TestHangIsReported:
    def test_hang_result_becomes_a_message_for_the_agent(self):
        from civ_mcp import server

        msg = server._hang_message(
            "HANG:57:0_MCP_0057|End turn requested (turn is still 57)."
        )
        assert not msg.startswith("HANG:")
        assert "turn 57" in msg
        assert "0_MCP_0057" in msg
        assert "tell the human" in msg

    def test_server_has_no_automatic_restart(self):
        """restart_and_load kills the game, so only the explicit tool may
        call it: never an error path."""
        import inspect

        from civ_mcp import server

        for fn in (server._logged, server.end_turn):
            assert "restart_and_load" not in inspect.getsource(fn)
