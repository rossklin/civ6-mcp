"""Builder tasks: the game's own improvement recommendations.

builder_tasks.lua asks each city's AI for the recommendations the game shows
on the map when a builder is selected and emits TASK| and BUILDER| lines;
parse_builder_tasks and narrate_builder_tasks turn them into the Builder
Tasks section. No Lua runtime here: the live behavior is verified in-game.
"""

from civ_mcp import lua as lq
from civ_mcp.narrate import narrate_builder_tasks

_LINES = [
    "TASK|21,16|Recommended improvement: Quarry|IMPROVEMENT_QUARRY|0|Uxmal|1376258|4|-1",
    "TASK|17,17|Recommended improvement: Pasture|IMPROVEMENT_PASTURE|0|Uxmal|1376258|0|-1",
    "TASK|18,17|Farm|IMPROVEMENT_FARM|1|Uxmal|1376258|1|-1",
    "WARN:TASK_CITY|Coba|no city AI",
    "TASK|broken",
    "BUILDER|1376258|17,17|3|2.0",
    "BUILDER|1638410|24,20|3|0.0",
]


class TestQuery:
    def test_template_uses_the_engine_recommendations(self):
        lua = lq.build_builder_tasks_query()
        assert "GetImprovementRecommendationsForBuilder" in lua
        assert "LOC_TOOLTIP_IMPROVEMENT_RECOMMENDATION" in lua
        assert "IsImprovementPillaged" in lua
        assert "__MCP_" not in lua
        assert 'print("---END---")' in lua

    def test_no_hardcoded_resource_map_or_terrain_heuristics(self):
        lua = lq.build_builder_tasks_query()
        assert "RESOURCE_NITER" not in lua
        assert "IMPROVEMENT_LUMBER_MILL" not in lua


class TestParse:
    def test_tasks_and_builders(self):
        tasks, builders = lq.parse_builder_tasks(_LINES)
        assert len(tasks) == 3
        quarry = tasks[0]
        assert (quarry.x, quarry.y) == (21, 16)
        assert quarry.message == "Recommended improvement: Quarry"
        assert quarry.improvement == "IMPROVEMENT_QUARRY"
        assert quarry.pillaged is False
        assert quarry.city_name == "Uxmal"
        assert quarry.nearest_builder_id == 1376258
        assert quarry.distance == 4
        assert tasks[2].pillaged is True
        assert [b.unit_id for b in builders] == [1376258, 1638410]
        assert builders[1].moves == 0.0


class TestNarrate:
    def test_message_is_shown_as_the_engine_gives_it(self):
        text = narrate_builder_tasks(*lq.parse_builder_tasks(_LINES))
        assert (
            "  (21,16): Recommended improvement: Quarry (IMPROVEMENT_QUARRY)"
            " [city: Uxmal] — nearest builder id:1376258, 4 tiles"
        ) in text
        assert "game's own recommendations" in text
        assert "does NOT check" not in text

    def test_nearest_recommendation_first(self):
        text = narrate_builder_tasks(*lq.parse_builder_tasks(_LINES))
        assert text.index("(17,17)") < text.index("(21,16)")
        assert "(2 recommendations, 1 idle builders)" in text

    def test_pillaged_improvements_listed_first_with_the_repair_action(self):
        text = narrate_builder_tasks(*lq.parse_builder_tasks(_LINES))
        assert text.startswith(
            "PILLAGED IMPROVEMENTS (1) — repair with a builder on the tile:"
            " unit_action UNITOPERATION_REPAIR\n"
            "  (18,17): Pillaged Farm (IMPROVEMENT_FARM) [city: Uxmal]"
            " — nearest builder id:1376258, 1 tile\n"
        )

    def test_pillaged_improvements_listed_without_a_builder(self):
        tasks, _ = lq.parse_builder_tasks(
            ["TASK|18,17|Farm|IMPROVEMENT_FARM|1|Uxmal|-1|999|-1"]
        )
        text = narrate_builder_tasks(tasks, [])
        assert "(18,17): Pillaged Farm (IMPROVEMENT_FARM) [city: Uxmal]" in text
        assert "nearest builder" not in text
        assert text.endswith("No builders with charges available.")

    def test_task_blocked_by_a_drought_is_marked_and_comes_last(self):
        tasks, _ = lq.parse_builder_tasks(
            [
                "TASK|7,10|Farm|IMPROVEMENT_FARM|1|Chicago|5|1|4",
                "TASK|7,11|Farm|IMPROVEMENT_FARM|1|Chicago|5|2|1",
                "TASK|9,11|Mine|IMPROVEMENT_MINE|1|Chicago|5|3|-1",
            ]
        )
        lines = narrate_builder_tasks(tasks, []).splitlines()
        assert lines[1:4] == [
            "  (9,11): Pillaged Mine (IMPROVEMENT_MINE) [city: Chicago]"
            " — nearest builder id:5, 3 tiles",
            "  (7,10): Pillaged Farm (IMPROVEMENT_FARM) [city: Chicago]"
            " — BLOCKED by a drought, 4 more turns — nearest builder id:5, 1 tile",
            "  (7,11): Pillaged Farm (IMPROVEMENT_FARM) [city: Chicago]"
            " — BLOCKED by a drought, 1 more turn — nearest builder id:5, 2 tiles",
        ]

    def test_builder_lists(self):
        text = narrate_builder_tasks(*lq.parse_builder_tasks(_LINES))
        assert "IDLE BUILDERS (1):" in text
        assert "BUSY BUILDERS (1):" in text

    def test_no_builders(self):
        assert narrate_builder_tasks([], []) == "No builders with charges available."

    def test_builders_but_no_recommendations(self):
        _, builders = lq.parse_builder_tasks(_LINES[-2:])
        text = narrate_builder_tasks([], builders)
        assert "The game recommends no improvements right now." in text
