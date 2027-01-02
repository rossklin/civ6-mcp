"""Every command that runs through the command runner: its Lua keeps the contract
of command_start.lua, and its GameState method sends it and returns the report.
What the Lua does in the game is only checkable live."""

import asyncio
import re

import pytest

from civ_mcp import lua as lq
from civ_mcp.lua.command_sync import build_command_start, build_no_command
from helpers import make_game
from test_diplo_mailbox import _assert_lua_balanced

# GameState method, its arguments, the Lua it runs
COMMANDS = [
    ("move_unit", (7, 1, 2), lq.build_move_unit(7, 1, 2)),
    ("attack_unit", (7, 1, 2), lq.build_attack_unit(7, 1, 2)),
    ("city_attack", (3, 1, 2), lq.build_city_attack(3, 1, 2)),
    ("city_attack", (3, 1, 2, 4, 5), lq.build_city_attack(3, 1, 2, 4, 5)),
    ("unit_action", (7, "UNITCOMMAND_GIFT"), lq.build_unit_action(7, "UNITCOMMAND_GIFT")),
    ("skip_remaining_units", (), lq.build_skip_remaining_units()),
    ("resolve_city_capture", ("keep",), lq.build_resolve_city_capture("keep")),
    (
        "set_city_production",
        (3, "DISTRICT", "DISTRICT_CAMPUS", 1, 2),
        lq.build_produce_item(3, "DISTRICT", "DISTRICT_CAMPUS", 1, 2),
    ),
    (
        "purchase_item",
        (3, "UNIT", "UNIT_WARRIOR", "YIELD_FAITH"),
        lq.build_purchase_item(3, "UNIT", "UNIT_WARRIOR", "YIELD_FAITH"),
    ),
    ("purchase_tile", (3, 1, 2), lq.build_purchase_tile(3, 1, 2)),
    ("set_city_focus", (3, {"food": "focused"}), lq.build_city_focus(3, {"YIELD_FOOD": "focused"})),
    ("set_research", ("TECH_MINING",), lq.build_set_research("TECH_MINING")),
    ("set_civic", ("CIVIC_CRAFTSMANSHIP",), lq.build_set_civic("CIVIC_CRAFTSMANSHIP")),
    ("set_policies", ({0: "POLICY_A"},), lq.build_set_policies({0: "POLICY_A"})),
    ("appoint_governor", ("GOVERNOR_X",), lq.build_appoint_governor("GOVERNOR_X")),
    (
        "promote_governor",
        ("GOVERNOR_X", "PROMOTION_Y"),
        lq.build_promote_governor("GOVERNOR_X", "PROMOTION_Y"),
    ),
    ("assign_governor", ("GOVERNOR_X", 3), lq.build_assign_governor("GOVERNOR_X", "OWN_CITY", 3)),
    ("send_envoy", (5,), lq.build_send_envoy(5)),
    ("choose_pantheon", ("BELIEF_X",), lq.build_choose_pantheon("BELIEF_X")),
    (
        "found_religion",
        ("RELIGION_X", "BELIEF_A", "BELIEF_B"),
        lq.build_found_religion("RELIGION_X", "BELIEF_A", "BELIEF_B"),
    ),
    ("recruit_great_person", (5,), lq.build_recruit_great_person(5)),
    (
        "patronize_great_person",
        (5, "YIELD_FAITH"),
        lq.build_patronize_great_person(5, "YIELD_FAITH"),
    ),
    ("reject_great_person", (5,), lq.build_reject_great_person(5)),
    (
        "move_great_work",
        (12, 3, "BUILDING_MUSEUM_ART", 2),
        lq.build_move_great_work(12, 3, "BUILDING_MUSEUM_ART", 2),
    ),
    ("choose_artifact", (1,), lq.build_choose_artifact(1)),
    ("make_trade_route", (7, 1, 2), lq.build_make_trade_route(7, 1, 2)),
]
# Commands whose method does more than run the script (tested on their own)
SCRIPTS = [(name, lua) for name, _, lua in COMMANDS] + [
    ("found_city", lq.build_found_city(7)),
    ("change_government", lq.build_change_government("GOVERNMENT_X")),
    *((f"city_state_{op}", lq.build_city_state_op(5, op)) for op in ("LEVY", "WAR", "PEACE")),
    ("none", build_no_command()),
]
# These order in several branches of start(), each with its own return, and a
# government change is refused by the order's own return value. "none" orders
# nothing.
BRANCHED = {
    "none", "move_unit","attack_unit", "change_government", "recruit_great_person",
    "patronize_great_person", "reject_great_person",
}


class Conn:
    """Answers execute_write from a queue and records what was sent."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.sent: list[str] = []

    async def execute_write(self, lua, perspective=True):
        self.sent.append(lua)
        return self.replies.pop(0)


def run(method, args, *replies):
    conn = Conn(*replies)
    return asyncio.run(getattr(make_game(conn), method)(*args)), conn


@pytest.mark.parametrize(("method", "args", "lua"), COMMANDS, ids=lambda v: v if isinstance(v, str) and len(v) < 30 else "")
def test_the_method_runs_the_command_and_returns_its_report(method, args, lua):
    result, conn = run(method, args, ["SENT|1"], ["OK|DONE|x"])
    assert result == "DONE|x"
    assert conn.sent[0] == build_command_start(lua)
    assert len(conn.sent) == 2
    result, conn = run(method, args, ["ERR|NO|because"])
    assert result == "Error: NO|because"
    assert len(conn.sent) == 1


class TestContract:
    @pytest.mark.parametrize(("name", "lua"), SCRIPTS, ids=[n for n, _ in SCRIPTS])
    def test_script(self, name, lua):
        assert "local function start()" in lua
        assert "local function report(" in lua
        assert not re.search(r"__[A-Z]\w*__", lua), "a placeholder is left"
        # A result is returned, not printed: report() runs from a later script,
        # where its prints are dropped.
        for call in re.findall(r"print\((.*)", lua):
            assert call.startswith('"MCP_TRACE|'), call
        _assert_lua_balanced(build_command_start(lua))

    @pytest.mark.parametrize(
        "lua", [pytest.param(lua, id=n) for n, lua in SCRIPTS if n not in BRANCHED]
    )
    def test_nothing_is_refused_after_an_order(self, lua):
        """An order that went out before a refusal would have no marker."""
        body = lua[lua.index("local function start()") :]
        body = body[: body.index("\nend")]
        orders = [m.start() for m in re.finditer(r"\.Request\w+\(", body)]
        refusals = [m.start() for m in re.finditer(r"return nil, ", body)]
        assert not orders or all(r < orders[0] for r in refusals)


class TestPlayerKind:
    """City-states take other operations than civilizations."""

    def test_levy(self):
        result, conn = run(
            "levy_military", (4,), ["KIND|CITY_STATE|Nalanda"], ["SENT|1"], ["OK|LEVIED|x"]
        )
        assert result == "LEVIED|x"
        assert conn.sent[0] == lq.build_player_kind_query(4)
        assert conn.sent[1] == build_command_start(lq.build_city_state_op(4, "LEVY"))

    @pytest.mark.parametrize(
        ("kind", "why"),
        [("KIND|MAJOR", "it is a major civilization"), ("KIND|OTHER|unmet", "unmet")],
    )
    def test_levy_from_another_player_sends_nothing(self, kind, why):
        result, conn = run("levy_military", (4,), [kind])
        assert result == f"Error: NOT_A_CITY_STATE|Player 4: {why}"
        assert len(conn.sent) == 1

    @pytest.mark.parametrize(
        ("method", "args", "op"),
        [
            ("send_diplomatic_action", (3, "DECLARE_SURPRISE_WAR"), "WAR"),
            ("propose_peace", (3,), "PEACE"),
        ],
    )
    def test_war_and_peace_use_the_operation(self, method, args, op):
        result, conn = run(
            method, args, ["KIND|CITY_STATE|Cardiff"], ["SENT|1"], ["OK|DONE"]
        )
        assert result == "DONE"
        assert conn.sent[1] == build_command_start(lq.build_city_state_op(3, op))
        assert "RequestSession" not in "".join(conn.sent)

    @pytest.mark.parametrize(
        "action", ["DECLARE_FORMAL_WAR", "DENOUNCE", "DIPLOMATIC_DELEGATION"]
    )
    def test_other_actions_are_refused(self, action):
        result, conn = run(
            "send_diplomatic_action", (3, action), ["KIND|CITY_STATE|Cardiff"]
        )
        assert result.startswith("Error: NOT_FOR_CITY_STATES|")
        assert len(conn.sent) == 1

    def test_unknown_operation_is_refused(self):
        with pytest.raises(ValueError):
            lq.build_city_state_op(4, "RAZE")


class TestFollowUpQueries:
    def test_found_city_describes_the_new_city(self):
        # Id 0 is a real city (the capital)
        result, conn = run(
            "found_city", (7,), ["SENT|1"], ["OK|FOUNDED|4,5|city_id:0"], ["Ur at (4,5)"]
        )
        assert result == "FOUNDED|4,5|city_id:0\nNew city:\nUr at (4,5)"
        assert conn.sent[2] == lq.build_cities_query(only_city_ids=[0])

    @pytest.mark.parametrize("code", ["CANNOT_FOUND", "FOUND_FAILED"])
    def test_found_city_refused(self, code):
        result, conn = run("found_city", (7,), [f"ERR|{code}|x"])
        assert result.startswith(f"Error: {code}|x") and "map tacks" in result
        assert len(conn.sent) == 1

    def test_change_government_lists_the_new_slots(self):
        result, conn = run(
            "change_government",
            ("GOVERNMENT_OLIGARCHY",),
            ["SENT|1"],
            ["OK|GOVERNMENT_CHANGED|GOVERNMENT_OLIGARCHY|Oligarchy"],
            ["Government: Oligarchy\n3 policy slots:"],
        )
        assert result.endswith("|Oligarchy\nGovernment: Oligarchy\n3 policy slots:")
        assert conn.sent[2] == lq.build_policies_query(slots_only=True)

    @pytest.mark.parametrize("reply", ["ERR|GOV_LOCKED|x", "OK|ANARCHY|x"])
    def test_no_slots_without_a_new_government(self, reply):
        replies = [["SENT|1"], [reply]] if reply.startswith("OK") else [[reply]]
        _, conn = run("change_government", ("GOVERNMENT_X",), *replies)
        assert len(conn.sent) == len(replies)


class TestBuilders:
    def test_research_is_requested_as_the_choosers_do(self):
        """The engine ignores a request with the row index and no insert mode."""
        for lua in (lq.build_set_research("TECH_X"), lq.build_set_civic("CIVIC_X")):
            assert "PlayerOperations.PARAM_CIVIC_TYPE] = row.Hash" in lua
            assert "PARAM_INSERT_MODE] = PlayerOperations.VALUE_EXCLUSIVE" in lua

    def test_policies_check_the_price_before_they_unlock(self):
        """The engine charges the unlock even when we cannot pay it."""
        lua = lq.build_set_policies({0: "policy_a", 1: "POLICY_B"})
        assert '{0, "POLICY_A"}, {1, "POLICY_B"}' in lua
        assert lua.index("if cost > balance then") < lua.index(
            "PlayerOperations.UNLOCK_POLICIES, {})"
        )

    def test_type_names_are_quoted_and_upper_cased(self):
        assert 'local GOVERNOR = "GOVERNOR_X"' in lq.build_appoint_governor("governor_x")
        hostile = 'X" print("pwned") --'
        for lua in (
            lq.build_appoint_governor(hostile),
            lq.build_change_government(hostile),
            lq.build_choose_pantheon(hostile),
            lq.build_set_research(hostile),
            lq.build_purchase_item(3, "UNIT", hostile, hostile),
            lq.build_resolve_city_capture(hostile),
        ):
            assert 'print("pwned")' not in lua.lower()

    def test_great_people_are_paid_with_gold_or_faith_only(self):
        assert "YieldTypes.FAITH" in lq.build_patronize_great_person(5, "yield_faith")
        with pytest.raises(ValueError):
            lq.build_patronize_great_person(5, "YIELD_FOOD")

    def test_founding_leaves_the_screen_alone(self):
        """A raw ShowIngameUI unbalances the bulk-hide counter (engine notes)."""
        assert "ShowIngameUI" not in lq.build_found_city(7)
