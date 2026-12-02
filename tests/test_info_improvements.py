"""Parsers and narration for the game-state info improvements:
faith per turn, religion beliefs, pantheon name, nearby resources,
own-unit id snapshots, the foreign units section and the tool hints."""

from __future__ import annotations

from civ_mcp import narrate as nr
from civ_mcp.lua.map import parse_empire_resources_response
from civ_mcp.lua.models import FullGameState
from civ_mcp.lua.notifications import BLOCKING_TOOL_MAP, NOTIFICATION_TOOL_MAP
from civ_mcp.lua.overview import parse_overview_response
from civ_mcp.lua.religion import (
    parse_religion_beliefs_response,
    parse_religion_status_response,
)
from civ_mcp.lua.units import (
    build_foreign_units_query,
    build_own_unit_ids_query,
    parse_own_unit_ids,
)
from civ_mcp.narrate_unified import narrate_full_state

_OVERVIEW = "85|1|Maya|Lady Six Sky|500.0|12.0|45.2|30.1|120.0|Writing|Mysticism|4|9|210|30|2|25|40.0|28.0"


class TestOverviewYields:
    def test_faith_per_turn_shown(self):
        text = nr.narrate_overview(parse_overview_response([_OVERVIEW + "|5.5"]))
        assert "Science: 45.2/turn" in text
        assert "Culture: 30.1/turn" in text
        assert "Faith: 120 (+5.5/turn)" in text

    def test_faith_rate_omitted_when_not_reported(self):
        ov = parse_overview_response([_OVERVIEW])
        assert ov.faith_per_turn is None
        assert "Faith: 120 |" in nr.narrate_overview(ov)


class TestReligionBeliefs:
    def test_pantheon_name_replaces_index(self):
        status = parse_religion_beliefs_response(
            [
                "STATUS|relCreated=-1|pantheon=7|faith=40",
                "PANTHEON|BELIEF_GOD_OF_THE_FORGE|God of the Forge",
            ]
        )
        text = nr.narrate_religion_founding_status(status)
        assert "Pantheon: God of the Forge (BELIEF_GOD_OF_THE_FORGE)" in text
        assert "index" not in text

    def test_own_beliefs_listed_when_founded(self):
        status = parse_religion_beliefs_response(
            [
                "MYRELIGION|RELIGION_HINDUISM|Hinduism",
                "STATUS|relCreated=3|pantheon=7|faith=40",
                "PANTHEON|BELIEF_GOD_OF_THE_FORGE|God of the Forge",
                "MYBELIEF|BELIEF_CLASS_FOLLOWER|BELIEF_WORK_ETHIC|Work Ethic|Production from adjacency",
            ]
        )
        text = nr.narrate_religion_founding_status(status)
        assert "[Follower] Work Ethic (BELIEF_WORK_ETHIC): Production from adjacency" in text

    def test_status_lists_founded_religions_ours_first(self):
        rs = parse_religion_status_response(
            [
                "RFOUNDED|3|Rome|Catholicism|0",
                "RBELIEF|3|BELIEF_CLASS_FOUNDER|BELIEF_TITHE|Tithe|Gold per follower",
                "RFOUNDED|1|Maya|Hinduism|1",
                "RBELIEF|1|BELIEF_CLASS_FOLLOWER|BELIEF_WORK_ETHIC|Work Ethic|Production",
            ]
        )
        assert [r.religion_name for r in rs.religions] == ["Hinduism", "Catholicism"]
        text = nr.narrate_religion_status(rs)
        assert "Hinduism (OURS)" in text
        assert "[Follower] Work Ethic: Production" in text
        assert "Catholicism (founded by Rome)" in text
        assert "[Founder] Tithe: Gold per follower" in text

    def test_tracker_lists_religion_with_no_majority(self):
        rs = parse_religion_status_response(
            [
                "RSUMMARY|Zoroastrianism|0|3",
                "RSUMMARY|Eastern Orthodoxy|1|3",
                "RFOUNDED|1|Sumeria|Zoroastrianism|1",
            ]
        )
        text = nr.narrate_religion_status(rs)
        assert "\n\nReligious Victory Tracker:" in text
        assert "Zoroastrianism: majority in 0/3 civilizations" in text
        assert text.index("Eastern Orthodoxy: majority") < text.index(
            "Zoroastrianism: majority"
        )

    def test_status_warning_is_shown(self):
        rs = parse_religion_status_response(["RWARN|founded religions lookup failed: x"])
        assert "WARNING: founded religions lookup failed: x" in nr.narrate_religion_status(rs)


class TestNearbyResources:
    def test_nearest_city_and_distance(self):
        _, _, nearby, _ = parse_empire_resources_response(
            ["NEARBY|IRON|strategic|12,8|Coba|2"]
        )
        text = nr.narrate_empire_resources([], [], nearby, {})
        assert "[S] IRON at (12,8) — 2 tiles from Coba" in text


class TestOwnUnitIds:
    def test_parse(self):
        units = parse_own_unit_ids(
            ["UNITID|65537|UNIT_GREAT_SCIENTIST|10|12", "UNITID|bad", "noise"]
        )
        assert units == {65537: ("UNIT_GREAT_SCIENTIST", 10, 12)}

    def test_templates_have_no_unreplaced_tags(self):
        for lua in (build_own_unit_ids_query(), build_foreign_units_query()):
            assert "__MCP_" not in lua
            assert '"---END---"' in lua


class TestUnitIdCheck:
    """Unit lookups must compare the id that came back: the engine resolves
    an id by its low bits, so a wrong id can return a different unit."""

    def test_helpers_check_the_returned_id(self):
        from civ_mcp.lua._helpers import _lua_get_unit, _lua_get_unit_gamecore

        for lua in (_lua_get_unit(7), _lua_get_unit_gamecore(7)):
            assert "unit:GetID() ~= 7" in lua
            assert "ERR:UNIT_NOT_FOUND|You have no unit with id 7" in lua

    def test_templates_check_the_returned_id(self):
        from civ_mcp.lua.units import (
            build_attack_unit,
            build_move_unit,
            build_pathing_estimate_query,
            build_unit_action,
        )

        for lua in (
            build_move_unit(7, 1, 2),
            build_attack_unit(7, 1, 2),
            build_unit_action(7, "UNITOPERATION_FORTIFY"),
            build_pathing_estimate_query(7, 1, 2),
        ):
            assert "unit:GetID() ~= 7" in lua
            assert "You have no unit with id 7" in lua
            assert "__" not in lua.replace("__civmcp", "")

    def test_pathing_estimate_ends_with_sentinel(self):
        from civ_mcp.lua.units import build_pathing_estimate_query

        assert build_pathing_estimate_query(7, 1, 2).rstrip().endswith('print("---END---")')


class TestSharedBeliefHelpers:
    def test_both_religion_queries_include_the_helpers(self):
        from civ_mcp.lua.religion import (
            build_religion_beliefs_query,
            build_religion_status_query,
        )

        for lua in (build_religion_beliefs_query(), build_religion_status_query()):
            assert "{BELIEF_HELPERS}" not in lua
            assert lua.count("local function mcpBeliefLines") == 1
            assert "mcpBeliefLines(rel)" in lua
        assert "mcpTakenBeliefs()" in build_religion_beliefs_query()


class TestForeignUnitsSection:
    def test_section_follows_units(self):
        text = narrate_full_state(
            FullGameState(), foreign_units="Rome (P3) - AT WAR\n  UNIT_WARRIOR at (1,2)"
        )
        assert "## Foreign Units" in text
        assert "Rome (P3) - AT WAR" in text

    def test_section_omitted_without_data(self):
        assert "## Foreign Units" not in narrate_full_state(FullGameState())


class TestToolHints:
    def test_hints_name_existing_commands(self):
        hints = " ".join(BLOCKING_TOOL_MAP.values()) + " ".join(
            NOTIFICATION_TOOL_MAP.values()
        )
        for stale in (
            "category='civic'",
            "get_city_states",
            "send_envoy(player_id",
            "city_action",
            "respond_to_diplomacy",
            "get_world_congress",
        ):
            assert stale not in hints
        assert "set_civic" in BLOCKING_TOOL_MAP["ENDTURN_BLOCKING_CIVIC"]
        assert (
            "city_state_player_id"
            in BLOCKING_TOOL_MAP["ENDTURN_BLOCKING_GIVE_INFLUENCE_TOKEN"]
        )
