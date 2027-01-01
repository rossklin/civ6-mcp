"""Tests for how a human's chat message is addressed to an agent civ."""

import asyncio

import pytest

from civ_mcp import handoff, server
from civ_mcp.handoff import HandoffConfig
from civ_mcp.message_mailbox import MessageMailbox


@pytest.fixture(autouse=True)
def roster(monkeypatch):
    """P0 is the human; P1, P4, P5 and P12 are agents; P3 is a built-in AI."""
    names = {
        0: ("Cree", "Poundmaker", True),
        1: ("Maya", "Lady Six Sky", True),
        3: ("Kongo", "Mvemba a Nzinga", True),
        4: ("England", "Eleanor of Aquitaine", True),
        5: ("France", "Eleanor of Aquitaine", True),
        12: ("Rome", "Trajan", True),
    }

    async def _get_roster(conn, player_ids):
        return {p: names[p] for p in player_ids if p in names}

    monkeypatch.setattr(handoff, "get_roster", _get_roster)


def _resolve(text, last_sender=None):
    """Return (recipient, text as it would be stored)."""
    mb = MessageMailbox()
    if last_sender is not None:
        mb.set_last_inbound_sender(0, last_sender)
    data = {"from": 0, "text": text}
    cfg = HandoffConfig(human_id=0, agent_ids=(1, 4, 5, 12))
    target = asyncio.run(server._resolve_chat_recipient(None, mb, data, cfg))
    return target, data["text"]


class TestPlayerIdPrefix:
    @pytest.mark.parametrize(
        "text", ["P12: hello", "p12:hello", "  P12 :  hello"]
    )
    def test_routes_and_strips(self, text):
        assert _resolve(text) == (12, "hello")

    def test_whole_id_is_read(self):
        """P12 must not be taken for P1."""
        assert _resolve("P1: hello") == (1, "hello")
        assert _resolve("P12: hello") == (12, "hello")

    def test_rest_of_the_text_is_kept(self):
        assert _resolve("P1: ask P12: why?\nnow") == (1, "ask P12: why?\nnow")

    @pytest.mark.parametrize("pid", [0, 3, 99])
    def test_not_an_agent_goes_to_nobody(self, pid, caplog):
        """The human, a built-in AI or an unused ID: never the last sender."""
        text = f"P{pid}: hello"
        with caplog.at_level("WARNING"):
            assert _resolve(text, last_sender=1) == (None, text)
        assert f"P{pid}, not an agent" in caplog.text

    def test_colon_is_required(self):
        assert _resolve("P12 hello") == (None, "P12 hello")


class TestReplyPrefix:
    def test_goes_to_the_last_sender(self):
        assert _resolve("Reply: ok", last_sender=12) == (12, "ok")

    def test_without_a_last_sender(self):
        assert _resolve("Reply: ok") == (None, "Reply: ok")


class TestNamePrefix:
    @pytest.mark.parametrize("text", [
        "Lady Six Sky of Maya: hello",
        "lady six sky: hello",
        "  Lady : hello",
    ])
    def test_unique_match_routes_and_strips(self, text):
        assert _resolve(text) == (1, "hello")

    @pytest.mark.parametrize("name", ["Eleanor", "Eleanor of Aquitaine"])
    def test_shared_leader_goes_to_nobody(self, name, caplog):
        text = f"{name}: hello"
        with caplog.at_level("WARNING"):
            assert _resolve(text, last_sender=4) == (None, text)
        assert "matches several civs" in caplog.text

    def test_civ_name_settles_a_shared_leader(self):
        assert _resolve("Eleanor of Aquitaine of England: hi") == (4, "hi")
        assert _resolve("Eleanor of Aquitaine of France: hi") == (5, "hi")

    @pytest.mark.parametrize("text", [
        "Trajan hello",              # no colon
        "Trajan, my offer: 5 gold",  # the colon does not end the name
        ": hello",                   # no name
        "T: hello",                  # less than the first word
        "Traja: hello",
        "Poundmaker: hello",         # the human
        "Mvemba: hello",             # a built-in AI
    ])
    def test_no_match_goes_to_nobody(self, text):
        assert _resolve(text, last_sender=12) == (None, text)

    def test_rest_of_the_text_is_kept(self):
        assert _resolve("Trajan: offer: 5 gold") == (12, "offer: 5 gold")

    def test_typo_does_not_reach_the_last_sender(self):
        text = "Lady Sixx Sky: hello"
        assert _resolve(text, last_sender=12) == (None, text)
