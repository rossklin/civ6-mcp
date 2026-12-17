"""Tests for how an end-turn hang is reported: as a message to the agent."""


class TestHangIsReported:
    def test_hang_result_becomes_a_message_for_the_agent(self):
        from civ_mcp import server

        msg = server._hang_message("HANG:57|End turn requested (turn is still 57).")
        assert not msg.startswith("HANG:")
        assert "turn 57" in msg
        assert "tell the human" in msg
