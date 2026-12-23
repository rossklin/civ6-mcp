"""World Congress: status parsing, narration and the Lua builders.

The sample lines are what congress_status.lua printed in a live game
(Sumeria, T55-T56, 2026-12-05): before the first session, with the session
open, and after it.
"""

import asyncio

from civ_mcp import end_turn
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

_BEFORE = [f"WC_STATUS|false|0|31|4|{_COSTS}|"]

# Seen live on 2026-12-08 (Zulu, T30 of a quick-speed game, Ancient era): the
# engine's counter has run out although the congress does not exist yet.
_TOO_EARLY = ["WC_STATUS|false|0|0|5|0,0,0,0,0,0|Medieval Era"]

# A game whose mod sets the first session to an era that does not exist.
_NEVER = ["WC_STATUS|false|0|11|5|0,0,0,0,0,0|", "WC_NEVER"]

# The status line as it was before the era field was added.
_BEFORE_OLD_FORMAT = [f"WC_STATUS|false|0|31|4|{_COSTS}"]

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
        assert status.first_session_era == ""
        assert status.session_due_this_turn

    def test_before_the_congress_exists(self):
        status = parse_world_congress_response(_TOO_EARLY)
        assert status.first_session_era == "Medieval Era"
        assert status.turns_until_next == 0
        assert not status.session_due_this_turn

    def test_status_line_without_the_era_field(self):
        status = parse_world_congress_response(_BEFORE_OLD_FORMAT)
        assert status.first_session_era == ""
        assert status.session_due_this_turn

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
        assert "held at the end of this turn" in text
        assert "You cannot vote" in text
        assert "may spend your favor" in text
        assert "Not yet convened" not in text
        assert "queue_wc_votes" not in text

    def test_no_session_is_announced_before_the_congress_exists(self):
        text = narrate_world_congress(parse_world_congress_response(_TOO_EARLY))
        assert "not convened yet" in text
        assert "Medieval Era" in text
        assert "held at the end of this turn" not in text

    def test_game_without_a_congress(self):
        status = parse_world_congress_response(_NEVER)
        assert not status.session_due_this_turn
        text = narrate_world_congress(status)
        assert "There is no World Congress in this game." in text
        assert "session" not in text
        assert "Favor: 11" in text

    def test_turns_left_matches_the_game_ui(self):
        # The engine's counter is one lower than the game's own button shows.
        text = narrate_world_congress(parse_world_congress_response(_AFTER))
        assert "next session in 20 turns" in text

    def test_no_meeting_data(self):
        text = narrate_world_congress(parse_world_congress_response([]))
        assert "no session scheduled" in text

    def test_in_session_offers_no_vote(self):
        # Agents do not vote: an open session is only described.
        text = narrate_world_congress(parse_world_congress_response(_IN_SESSION))
        assert "in session" in text
        assert "You cannot vote" in text
        assert "World Religion" in text
        assert "Option A: +10 Strength" in text
        assert "vote_world_congress" not in text
        assert "resolution_hash" not in text

    def test_outcome_and_votes_after_the_session(self):
        text = narrate_world_congress(parse_world_congress_response(_AFTER))
        assert "World Religion: option A (Eastern Orthodoxy)" in text
        assert "Russia: 4 vote(s) for A, Eastern Orthodoxy" in text
        assert "Sumeria: 1 vote(s) for A, Zoroastrianism" in text
        # The turn report keys on "->", so the section must not contain it.
        assert "->" not in text


class _FakeGame:
    """Stand-in for GameState with a fixed World Congress status."""

    def __init__(self, status_lines, vote_result="Cast 1 vote(s)", submit="CONGRESS_SUBMITTED"):
        self._status_lines = status_lines
        self._vote_result = vote_result
        self._submit = submit
        self.votes: list[tuple[int, int, int, int]] = []
        self.submits = 0
        self._congress_due_turn = None
        self._wc_auto_turn = None
        self._wc_auto_submits = 0
        self._change_notes: list[str] = []
        self._pending_end_turn = True
        self._pending_end_turn_from = 55

    async def get_world_congress(self):
        return parse_world_congress_response(self._status_lines)

    async def _vote_world_congress(self, resolution_hash, option, target_index, num_votes):
        self.votes.append((resolution_hash, option, target_index, num_votes))
        return self._vote_result

    async def _submit_congress(self):
        self.submits += 1
        return self._submit


class TestSessionDue:
    """end_turn remembers the turn a session is held on, for the next report."""

    def test_noted_on_the_session_turn(self):
        gs = _FakeGame(_BEFORE)
        asyncio.run(end_turn._note_congress_due(gs, 55))
        assert gs._congress_due_turn == 55

    def test_not_noted_on_other_turns(self):
        for lines in (_AFTER, _IN_SESSION, _TOO_EARLY, []):
            gs = _FakeGame(lines)
            asyncio.run(end_turn._note_congress_due(gs, 55))
            assert gs._congress_due_turn is None


class TestSessionOpenedForAnAgent:
    """The fallback: default votes, submit, and a note for the turn report."""

    def test_default_votes_then_submit(self):
        gs = _FakeGame(_IN_SESSION)
        assert asyncio.run(end_turn._auto_resolve_congress(gs, 55)) is None
        assert gs.votes == [(-1311232414, 1, 0, 1), (1549938231, 1, 0, 1)]
        assert gs.submits == 1
        assert len(gs._change_notes) == 2
        assert "World Religion for option A on Eastern Orthodoxy" in gs._change_notes[0]

    def test_a_second_stage_is_submitted_without_voting_again(self):
        gs = _FakeGame(_IN_SESSION)
        asyncio.run(end_turn._auto_resolve_congress(gs, 55))
        assert asyncio.run(end_turn._auto_resolve_congress(gs, 55)) is None
        assert len(gs.votes) == 2
        assert gs.submits == 2

    def test_gives_up_after_three_submits(self):
        gs = _FakeGame(_IN_SESSION)
        for _ in range(3):
            assert asyncio.run(end_turn._auto_resolve_congress(gs, 55)) is None
        message = asyncio.run(end_turn._auto_resolve_congress(gs, 55))
        assert message is not None and "did not close" in message
        assert gs.submits == 3
        assert gs._pending_end_turn is False

    def test_a_refused_submit_is_reported(self):
        gs = _FakeGame(_IN_SESSION, submit="Error: NOT_IN_SESSION|x")
        message = asyncio.run(end_turn._auto_resolve_congress(gs, 55))
        assert message is not None and "could not be closed" in message

    def test_the_count_starts_again_on_a_new_turn(self):
        gs = _FakeGame(_IN_SESSION)
        for _ in range(3):
            asyncio.run(end_turn._auto_resolve_congress(gs, 55))
        assert asyncio.run(end_turn._auto_resolve_congress(gs, 75)) is None


class TestOutcomeInTheChangeReport:
    def test_nothing_without_a_session(self):
        gs = _FakeGame(_AFTER)
        assert asyncio.run(end_turn.congress_outcome_notes(gs)) == []

    def test_outcome_after_the_session(self):
        gs = _FakeGame(_AFTER)
        gs._congress_due_turn = 55
        messages = asyncio.run(end_turn.congress_outcome_notes(gs))
        assert "the session was held" in messages[0]
        assert messages[1].startswith(
            "World Congress: World Religion passed as option A (Eastern Orthodoxy):"
        )
        # Reported once.
        assert gs._congress_due_turn is None
        assert asyncio.run(end_turn.congress_outcome_notes(gs)) == []

    def test_held_back_until_the_session_has_happened(self):
        gs = _FakeGame(_BEFORE)
        gs._congress_due_turn = 55
        assert asyncio.run(end_turn.congress_outcome_notes(gs)) == []
        assert gs._congress_due_turn == 55


class TestBuilders:
    def test_templates_are_fully_substituted(self):
        for lua in (
            build_world_congress_query(),
            build_congress_vote(-5, 1, 0, 2),
            build_congress_submit(),
            build_congress_session_check(1),
            build_seat_turn_active(1, 55),
            build_seat_turn_active(1, None),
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
