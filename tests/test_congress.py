"""World Congress: status parsing, narration and the Lua builders.

The sample lines are what congress_status.lua printed in a live game
(Sumeria, T55-T56, 2026-12-05): before the first session, with the session
open, and after it.
"""

import asyncio

from civ_mcp.end_turn import CongressSession, congress_command_block
from civ_mcp.lua.congress import (
    build_congress_session_check,
    build_congress_submit,
    build_congress_vote,
    build_seat_turn_active,
    build_world_congress_query,
    parse_congress_session_check,
    parse_seat_turn_active,
    parse_world_congress_response,
)
from civ_mcp.narrate import narrate_world_congress

_COSTS = "0,4,12,24,40"

_BEFORE = [f"WC_STATUS|false|0|31|4|{_COSTS}"]

_IN_SESSION = [
    f"WC_STATUS|true|0|31|4|{_COSTS}",
    "WC_RES|-1311232414|WC_RES_WORLD_RELIGION|World Religion|RELIGION|"
    "+10 Strength for all units of this Religion.|"
    "All players may condemn units of the chosen Religion.|0|-1||"
    "0:Eastern Orthodoxy~1:Zoroastrianism",
    "WC_RES|1549938231|WC_RES_SOVEREIGNTY|Sovereignty|MINOR_CIV|"
    "+100% yield from Trade Routes.|No Suzerain bonus.|0|-1||"
    "0:Scientific~1:Religious",
]

_AFTER = [
    f"WC_STATUS|false|19|5|4|{_COSTS}",
    "WC_RES|-1311232414|WC_RES_WORLD_RELIGION|World Religion|RELIGION|"
    "+10 Strength for all units of this Religion.|"
    "All players may condemn units of the chosen Religion.|1|0|Eastern Orthodoxy|",
    "WC_VOTE|WC_RES_WORLD_RELIGION|0|Russia|A|4|Eastern Orthodoxy",
    "WC_VOTE|WC_RES_WORLD_RELIGION|1|Sumeria|A|1|Zoroastrianism",
    "WC_VOTE|WC_RES_WORLD_RELIGION|2|Unmet Player|A|1|Zoroastrianism",
]


class TestParse:
    def test_before_the_first_session(self):
        status = parse_world_congress_response(_BEFORE)
        assert not status.is_in_session
        assert status.turns_until_next == 0
        assert status.favor == 31
        assert status.favor_costs == [0, 4, 12, 24, 40]
        assert status.resolutions == []

    def test_in_session(self):
        status = parse_world_congress_response(_IN_SESSION)
        assert status.is_in_session
        assert [r.resolution_hash for r in status.resolutions] == [
            -1311232414,
            1549938231,
        ]
        assert status.resolutions[0].possible_targets == [
            "0:Eastern Orthodoxy",
            "1:Zoroastrianism",
        ]

    def test_icon_tags_are_removed_from_effect_text(self):
        status = parse_world_congress_response(
            [
                "WC_RES|1|WC_RES_X|X|RELIGION|"
                "+10 Strength for all units of this [ICON_Religion] Religion.|"
                "Doing so grants 25 [ICON_Favor] Diplomatic Favor.|0|-1||"
            ]
        )
        (res,) = status.resolutions
        assert res.effect_a == "+10 Strength for all units of this Religion."
        assert res.effect_b == "Doing so grants 25 Diplomatic Favor."

    def test_an_icon_is_not_turned_into_a_word(self):
        # Seen live: "[ICON_TradeRoute] Trade Routes" became "Traderoute
        # Trade Routes" when the icon was replaced by its name.
        status = parse_world_congress_response(
            [
                "WC_RES|1|WC_RES_X|X|MINOR_CIV|"
                "when sending [ICON_TradeRoute] Trade Routes to a City-State.|"
                "towards [ICON_GreatPerson] Great People of this class.|0|-1||"
            ]
        )
        (res,) = status.resolutions
        assert res.effect_a == "when sending Trade Routes to a City-State."
        assert res.effect_b == "towards Great People of this class."

    def test_votes_are_attached_to_their_resolution(self):
        status = parse_world_congress_response(_AFTER)
        (res,) = status.resolutions
        assert res.is_passed and res.winner == 0
        assert res.chosen_thing == "Eastern Orthodoxy"
        assert [(v.player_name, v.votes, v.target) for v in res.votes] == [
            ("Russia", 4, "Eastern Orthodoxy"),
            ("Sumeria", 1, "Zoroastrianism"),
            ("Unmet Player", 1, "Zoroastrianism"),
        ]

    def test_malformed_and_orphan_vote_lines_are_skipped(self):
        status = parse_world_congress_response(
            _AFTER
            + [
                "WC_VOTE|WC_RES_WORLD_RELIGION|x|Russia|A|4|Eastern Orthodoxy",
                "WC_VOTE|WC_RES_NOT_LISTED|0|Russia|A|4|Gold",
                "WC_VOTE|short",
            ]
        )
        assert len(status.resolutions[0].votes) == 3

    def test_no_output_gives_no_meeting_data(self):
        status = parse_world_congress_response(["ERR:NO_WORLD_CONGRESS|not yet"])
        assert status.turns_until_next == -1


class TestNarrate:
    def test_session_opening_this_turn_is_announced(self):
        text = narrate_world_congress(parse_world_congress_response(_BEFORE))
        assert "opens when you end this turn" in text
        assert "Not yet convened" not in text
        assert "queue_wc_votes" not in text

    def test_turns_left_matches_the_game_ui(self):
        # The engine's counter is one lower than the game's own button shows.
        text = narrate_world_congress(parse_world_congress_response(_AFTER))
        assert "next session in 20 turns" in text

    def test_no_meeting_data(self):
        text = narrate_world_congress(parse_world_congress_response([]))
        assert "no session scheduled" in text

    def test_in_session_lists_what_a_vote_needs(self):
        text = narrate_world_congress(parse_world_congress_response(_IN_SESSION))
        assert "IN SESSION" in text
        assert "resolution_hash: -1311232414" in text
        assert "Option 1 (A): +10 Strength" in text
        assert "Option 2 (B): All players may condemn" in text
        assert "[target_index 1] Zoroastrianism" in text
        assert "1 vote=free, 2=4, 3=12, 4=24, 5=40" in text
        assert "vote_world_congress" in text
        assert "end_turn()" in text

    def test_price_list_stops_at_the_first_unaffordable_price(self):
        status = parse_world_congress_response(_IN_SESSION)
        status.favor = 10
        assert "1 vote=free, 2=4, 3=12" in narrate_world_congress(status)
        assert "4=24" not in narrate_world_congress(status)

    def test_outcome_and_votes_after_the_session(self):
        text = narrate_world_congress(parse_world_congress_response(_AFTER))
        assert "World Religion: option A (Eastern Orthodoxy)" in text
        assert "Russia: 4 vote(s) for A, Eastern Orthodoxy" in text
        assert "Sumeria: 1 vote(s) for A, Zoroastrianism" in text
        # The turn report keys on "->", so the section must not contain it.
        assert "->" not in text


class _FakeConn:
    """Answers the session check with a fixed line and counts the queries."""

    def __init__(self, session_open: bool):
        self.session_open = session_open
        self.queries = 0

    async def execute_write(self, lua, perspective=True):
        self.queries += 1
        return [f"WC_SESSION|{str(self.session_open).lower()}"]


class _FakeGame:
    def __init__(self, session, session_open=True):
        self._wc_session = session
        self.conn = _FakeConn(session_open)


def _block(gs, actions):
    return asyncio.run(congress_command_block(gs, None, actions))


class TestCommandBlock:
    """Only votes are accepted while a session waits for the seat."""

    def _session(self):
        return CongressSession(turn=55, snapshot=None, threats=[])

    def test_no_session_blocks_nothing(self):
        gs = _FakeGame(None)
        assert _block(gs, ["move_unit", "set_research"]) is None
        assert gs.conn.queries == 0

    def test_votes_pass_without_asking_the_game(self):
        gs = _FakeGame(self._session())
        assert _block(gs, ["vote_world_congress", "vote_world_congress"]) is None
        assert gs.conn.queries == 0

    def test_other_commands_refuse_the_whole_batch(self):
        gs = _FakeGame(self._session())
        message = _block(gs, ["vote_world_congress", "move_unit", "set_research"])
        assert message is not None and message.startswith("Error:")
        assert "move_unit, set_research refused" in message
        assert "Nothing was executed" in message
        assert gs._wc_session is not None

    def test_a_session_that_closed_elsewhere_is_cleared(self):
        # A save reloaded mid-session leaves the remembered session behind.
        gs = _FakeGame(self._session(), session_open=False)
        assert _block(gs, ["move_unit"]) is None
        assert gs._wc_session is None


class TestBuilders:
    def test_templates_are_fully_substituted(self):
        for lua in (
            build_world_congress_query(),
            build_congress_vote(-5, 1, 0, 2),
            build_congress_submit(),
            build_congress_session_check(1),
            build_congress_session_check(None),
            build_seat_turn_active(1, 55),
            build_seat_turn_active(None, None),
        ):
            assert "__MCP_" not in lua
            assert "---END---" in lua

    def test_outcome_is_read_from_the_chosen_label(self):
        # Seen live: a resolution that passed as A had res.Winner == 1, and
        # reading that as the option reported the wrong outcome.
        lua = build_world_congress_query()
        assert 'res.ChosenLabel == "A"' in lua
        assert "winner = res.Winner" not in lua

    def test_seat_and_turn_are_embedded_as_numbers(self):
        assert "local seat = 3\n" in build_congress_session_check(3)
        lua = build_seat_turn_active(3, 55)
        assert "local seat = 3\n" in lua
        assert "Game.GetCurrentGameTurn() == 55" in lua

    def test_check_parsers(self):
        assert parse_congress_session_check(["WC_SESSION|true"])
        assert not parse_congress_session_check(["WC_SESSION|false"])
        assert not parse_congress_session_check(["ERR|boom"])
        assert parse_seat_turn_active(["SEAT_TURN|true"])
        assert not parse_seat_turn_active([])
