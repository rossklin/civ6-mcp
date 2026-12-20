"""Game feedback log: query builder, parser, text, and where it is reported.

The Lua only runs in a live game; these tests cover the Python side with a
fake connection that plays the log's answers back.
"""

from __future__ import annotations

import asyncio
import json

from civ_mcp import command_executor, lua as lq
from civ_mcp.change_tracker import collect_feedback, mark_effects
from civ_mcp.command_executor import execute_commands
from civ_mcp.lua._helpers import SENTINEL


class _FakeConn:
    """Answers each effect log query with the next scripted response."""

    def __init__(self, responses: list[list[str]]):
        self.responses = list(responses)
        self.since: list[int] = []

    async def execute_write(self, lua: str) -> list[str]:
        marker = "local since = "
        start = lua.index(marker) + len(marker)
        self.since.append(int(lua[start : lua.index("\n", start)]))
        return self.responses.pop(0)


class _FakeGame:
    """The fake connection has no execute_read, so the world watch of the
    change tracker fails and the batches run with the feedback log alone."""

    def __init__(self, responses: list[list[str]]):
        self.conn = _FakeConn(responses)
        self._effect_seq: int | None = None
        self._change_notes: list[str] = []
        self._congress_due_turn = None

    async def unit_action(self, unit_id: int, unit_action: str) -> str:
        return f"ACTION|{unit_action} done"


def _run(gs, commands) -> str:
    lines = asyncio.run(execute_commands(gs, json.dumps(commands)))
    assert isinstance(lines, list) and all(isinstance(s, str) for s in lines)
    return "\n".join(lines)


# --- builder ---------------------------------------------------------------


def test_query_has_no_placeholders_and_one_terminator():
    q = lq.build_effect_log_query(17)
    assert "local since = 17\n" in q
    assert "__SINCE_SEQ__" not in q and "__MCP_SENTINEL_TAG__" not in q
    assert q.count(f'print("{SENTINEL}")') == 1


def test_listeners_read_the_real_local_player():
    """The seat perspective rewrite replaces the plain call everywhere in a
    script. The listeners run during every player's turn, so they must use a
    spelling the rewrite leaves alone; the reader must use the plain one."""
    from civ_mcp.connection import LOCAL_PLAYER_EXPR, apply_perspective

    q = apply_perspective(lq.build_effect_log_query(0), 3)
    assert LOCAL_PLAYER_EXPR not in q
    assert 'Game["GetLocalPlayer"]' in q
    assert "local me = 3\n" in q


# --- text ------------------------------------------------------------------


def test_clean_game_text_handles_the_tags_seen_live():
    assert lq.clean_game_text("[COLOR_RED]-36[ENDCOLOR]") == "-36"
    assert lq.clean_game_text("[COLOR_FLOAT_FAITH]+58 [ICON_Faith][ENDCOLOR]") == (
        "+58 Faith"
    )
    assert lq.clean_game_text(
        "You received 58 [ICON_Faith] Faith in plunder from your pillaging."
    ) == "You received 58 Faith in plunder from your pillaging."
    assert lq.clean_game_text("[Icon_Housing] Housing[NEWLINE]low") == "Housing; low"
    assert lq.clean_game_text(
        "You [ICON_GoingTo] Trajan [ICON_RESOURCE_COTTON]Cotton[NEWLINE]"
        "You [ICON_GoingTo] Pedro II [ICON_RESOURCE_COTTON]Cotton"
    ) == "You -> Trajan Cotton; You -> Pedro II Cotton"
    assert lq.clean_game_text("[ICON_RESOURCE_IVORY]Ivory") == "Ivory"
    assert lq.clean_game_text(
        "difficulty gaining new [ICON_Citizen] Citizens."
    ) == "difficulty gaining new Citizens."


def test_parse_and_format_each_kind():
    seq, effects = lq.parse_effect_log(
        [
            "FX|4|3|F|23|23|+1 New Population|your Warrior|",
            "FX|5|3|N|-1|-1|Tribal Village Contacted"
            "|NOTIFICATION_PRIDE_MOMENT_RECORDED|Villagers bring gifts. (+1 Era Score)",
            "FX|6|3|S|-1|-1|Your Hul'che (0 damage) destroyed an enemy Scout!||",
            "FX|7|3|N|-1|-1|Command Units|NOTIFICATION_COMMAND_UNITS|Move a unit.",
            "FX_SEQ|7",
        ]
    )
    assert seq == 7
    assert [e.kind for e in effects] == ["F", "N", "S", "N"]
    assert lq.format_effects(effects) == [
        "+1 New Population at (23,23) [your Warrior]",
        "Notification: Tribal Village Contacted - "
        "Villagers bring gifts. (+1 Era Score)",
        "Your Hul'che (0 damage) destroyed an enemy Scout!",
    ]


_ROLLOVER = [  # lines taken from the live T85 -> T86 rollover
    "FX|1|85|F|10|20|[COLOR_GREEN]+10[ENDCOLOR]|Cree Warrior|",
    "FX|2|85|F|23|20|[COLOR_GREEN]+15[ENDCOLOR]|your Warrior|",
    "FX|3|86|F|10|20|[COLOR_LIGHTBLUE]+4XP[ENDCOLOR]|Cree Warrior|",
    "FX|4|86|F|10|19|[COLOR_RED]-36[ENDCOLOR]|your Warrior|",
    "FX|5|86|F|10|20|[COLOR_RED]-21[ENDCOLOR]|Cree Warrior|",
    "FX|6|86|N|-1|-1|Choose a Civic|NOTIFICATION_CHOOSE_CIVIC|Choose one.",
    "FX|7|86|F|17|17|+54 [ICON_Faith]||",
    "FX|8|86|F|14|13|+5XP|your Scout|",
    "FX_SEQ|8",
]


def test_own_unit_hp_floaters_are_left_to_the_world_watch():
    """The world watch reports our units' HP from the units themselves; the
    floaters are not raised for units out of the local player's view."""
    _, effects = lq.parse_effect_log(_ROLLOVER)
    assert lq.format_effects(effects) == [
        "+10 at (10,20) [Cree Warrior]",
        "+4XP at (10,20) [Cree Warrior]",
        "-21 at (10,20) [Cree Warrior]",
        "Notification: Choose a Civic - Choose one.",
        "+54 Faith at (17,17)",
        "+5XP at (14,13) [your Scout]",
    ]


def test_with_the_state_notifications_are_left_out():
    """The Notifications section of the full game state lists them."""
    _, effects = lq.parse_effect_log(_ROLLOVER)
    lines = lq.format_effects(effects, with_state=True)
    assert len(lines) == 5
    assert not any(line.startswith("Notification:") for line in lines)


def test_completed_production_is_reported_with_and_without_the_state():
    """Line shape from the live T54 -> T55 rollover."""
    _, effects = lq.parse_effect_log(
        [
            "FX|9|55|P|-1|-1|Adab completed production of DISTRICT_HOLY_SITE||",
            "FX_SEQ|9",
        ]
    )
    expected = ["Adab completed production of DISTRICT_HOLY_SITE"]
    assert lq.format_effects(effects) == expected
    assert lq.format_effects(effects, with_state=True) == expected


def test_notifications_section_shows_the_summary_of_news_only():
    from civ_mcp.narrate import narrate_notifications

    notifs = lq.parse_notifications_response(
        [
            "NOTIF|NOTIFICATION_WONDER_COMPLETED|Wonder Completed|86|-1,-1"
            "|Trajan has finished building the world wonder Oracle.|NONE",
            "NOTIF|NOTIFICATION_CHOOSE_CIVIC|Choose a Civic|86|-1,-1"
            "|Choose a new civic to begin developing.|ENDTURN_BLOCKING_CIVIC",
            "NOTIF|NOTIFICATION_HOUSING_PREVENTING_GROWTH|Need More Housing|86|-1,-1"
            "|Coba needs more [ICON_Housing] Housing to keep growing.|NONE",
            "NOTIF|NOTIFICATION_OLD_FORMAT|No summary field|86|3,4",
        ]
    )
    text = narrate_notifications(notifs)
    assert "== Action Required (1) ==" in text
    assert "  * Choose a Civic  -> Use set_civic(civic_name)" in text
    assert (
        "  - Wonder Completed: Trajan has finished building the world wonder Oracle."
        in text
    )
    assert "  - Need More Housing: Coba needs more Housing to keep growing." in text
    assert "  - No summary field at (3,4)" in text
    assert "Choose a new civic to begin developing" not in text


def test_action_required_follows_the_end_turn_blocking_type(caplog):
    notifs = lq.parse_notifications_response(
        [
            # "GOVERNOR" in the type name is not what makes it an action.
            "NOTIF|NOTIFICATION_GOVERNOR_ESTABLISHED|Governor established in Coba"
            "|86|5,6|Magnus is now established in Coba.|NONE",
            "NOTIF|NOTIFICATION_COMMAND_UNITS|Command Units|86|-1,-1"
            "|A unit needs orders.|ENDTURN_BLOCKING_UNITS",
            # No hint by type name: the hint of the blocking type is used.
            "NOTIF|NOTIFICATION_CONSIDER_RAZE_CITY|Keep or raze|86|7,8"
            "|Decide.|ENDTURN_BLOCKING_CONSIDER_RAZE_CITY",
            "NOTIF|NOTIFICATION_NEW|New blocker|86|-1,-1|Text.|UNKNOWN_99",
            "NOTIF|NOTIFICATION_BROKEN|Broken|86|-1,-1|Text.|ERR",
            "NOTIF_ERR|12|attempt to call a nil value",
        ]
    )
    by_type = {n.type_name: n for n in notifs}
    assert len(notifs) == 5

    governor = by_type["NOTIFICATION_GOVERNOR_ESTABLISHED"]
    assert not governor.is_action_required and governor.blocking_type is None

    units = by_type["NOTIFICATION_COMMAND_UNITS"]
    assert units.is_action_required
    assert units.blocking_type == "ENDTURN_BLOCKING_UNITS"

    raze = by_type["NOTIFICATION_CONSIDER_RAZE_CITY"]
    assert raze.is_action_required
    assert raze.resolution_hint == lq.BLOCKING_TOOL_MAP[raze.blocking_type]

    assert by_type["NOTIFICATION_NEW"].is_action_required
    assert not by_type["NOTIFICATION_BROKEN"].is_action_required

    warnings = "\n".join(r.getMessage() for r in caplog.records)
    assert "UNKNOWN_99" in warnings
    assert "NOTIFICATION_BROKEN" in warnings
    assert "NOTIF_ERR|12" in warnings


def test_parse_reports_a_missing_sequence_and_skips_bad_lines():
    seq, effects = lq.parse_effect_log(["FX|x|3|F|1|1|text||", "FX|short"])
    assert seq is None and effects == []


# --- per-seat feed ---------------------------------------------------------


def test_first_read_only_marks_the_place():
    gs = _FakeGame([["FX_SEQ|40"]])
    assert asyncio.run(collect_feedback(gs)) == []
    assert gs._effect_seq == 40
    assert gs.conn.since == [lq.EFFECT_MARK_ONLY]


def test_later_reads_ask_for_what_is_newer():
    gs = _FakeGame([["FX_SEQ|40"], ["FX|41|9|F|1|2|+5XP|your Scout|", "FX_SEQ|41"]])
    asyncio.run(mark_effects(gs))
    assert asyncio.run(collect_feedback(gs)) == ["+5XP at (1,2) [your Scout]"]
    assert gs.conn.since == [lq.EFFECT_MARK_ONLY, 40]
    assert gs._effect_seq == 41


def test_a_failed_read_returns_none_and_keeps_the_place():
    gs = _FakeGame([])  # no responses: execute_write raises IndexError
    gs._effect_seq = 12
    assert asyncio.run(collect_feedback(gs)) is None
    assert gs._effect_seq == 12


def test_feedback_that_landed_after_the_last_batch_opens_the_next(monkeypatch):
    """Seen live: the notification for a war declaration arrived after its
    batch had returned. It must not be skipped by the next batch."""
    monkeypatch.setattr(command_executor, "_FEEDBACK_SETTLE_SECONDS", 0)
    gs = _FakeGame(
        [
            [
                "FX|21|85|N|-1|-1|Declaration of War|NOTIFICATION_DECLARE_WAR"
                "|Lady Six Sky has declared war on Trajan.",
                "FX_SEQ|21",
            ],
            ["FX_SEQ|21"],
            ["FX_SEQ|21"],
        ]
    )
    gs._effect_seq = 20
    out = _run(
        gs,
        [{"action": "unit_action", "params": {"unit_id": 1, "unit_action": "X"}}],
    )
    assert out.splitlines() == [
        "Since your last command:",
        "    game: Notification: Declaration of War - "
        "Lady Six Sky has declared war on Trajan.",
        "unit_action: ACTION|X done",
    ]
    assert gs.conn.since == [20, 21, 21]


# --- execute_commands ------------------------------------------------------


def test_feedback_is_listed_under_its_command(monkeypatch):
    monkeypatch.setattr(command_executor, "_FEEDBACK_SETTLE_SECONDS", 0)
    gs = _FakeGame(
        [
            ["FX_SEQ|10"],  # mark before the batch
            [  # after command 1
                "FX|11|89|S|-1|-1|You received 58 [ICON_Faith] Faith in plunder"
                " from your pillaging.||",
                "FX|12|89|F|14|13|[COLOR_FLOAT_FAITH]+58 [ICON_Faith][ENDCOLOR]"
                "|your Scout|",
                "FX_SEQ|12",
            ],
            ["FX_SEQ|12"],  # after command 2
            ["FX|13|89|F|14|13|+5XP|your Scout|", "FX_SEQ|13"],  # after the batch
        ]
    )
    pillage = {"unit_id": 1, "unit_action": "UNITOPERATION_PILLAGE"}
    fortify = {"unit_id": 1, "unit_action": "UNITOPERATION_FORTIFY"}
    out = _run(
        gs,
        [
            {"action": "unit_action", "params": pillage},
            {"action": "unit_action", "params": fortify},
        ],
    )
    assert out.splitlines() == [
        "unit_action: ACTION|UNITOPERATION_PILLAGE done",
        "    game: You received 58 Faith in plunder from your pillaging.",
        "    game: +58 Faith at (14,13) [your Scout]",
        "unit_action: ACTION|UNITOPERATION_FORTIFY done",
        "After the batch:",
        "    game: +5XP at (14,13) [your Scout]",
    ]
    assert gs.conn.since == [lq.EFFECT_MARK_ONLY, 10, 12, 12]


def test_batch_runs_without_feedback_when_the_log_is_unreachable(monkeypatch):
    monkeypatch.setattr(command_executor, "_FEEDBACK_SETTLE_SECONDS", 0)
    gs = _FakeGame([])  # the mark itself fails
    out = _run(
        gs,
        [{"action": "unit_action", "params": {"unit_id": 1, "unit_action": "X"}}],
    )
    assert out == "unit_action: ACTION|X done"
    assert gs.conn.since == [lq.EFFECT_MARK_ONLY]  # asked once, then stopped


def test_no_settle_read_when_no_command_ran(monkeypatch):
    monkeypatch.setattr(command_executor, "_FEEDBACK_SETTLE_SECONDS", 0)
    gs = _FakeGame([["FX_SEQ|10"]])
    out = _run(gs, [{"action": "no_such_command", "params": {}}])
    assert "UNKNOWN" in out
    assert gs.conn.since == [lq.EFFECT_MARK_ONLY]
