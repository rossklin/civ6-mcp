"""Victory Progress section: the query builder and its trace-line filter.

victory_progress.lua prints the finished text, so its content can only be
checked in a running game.
"""

import logging

from civ_mcp import lua as lq


def test_query_fills_template():
    q = lq.build_victory_progress_query()
    assert "__MCP" not in q and "__LUA" not in q
    assert "local function maxReligions()" in q
    assert "local function mcpProductionStartCheck(" in q
    assert q.rstrip().endswith(f'print("{lq.SENTINEL}")')


def test_targets_come_from_the_game():
    """Targets scale with game speed or rules, so none may be hardcoded."""
    q = lq.build_victory_progress_query()
    assert "GetScienceVictoryPointsTotalNeeded()" in q
    assert "GlobalParameters.DIPLOMATIC_VICTORY_POINTS_REQUIRED" in q
    assert "Game.GetMaxGameTurns()" in q


def test_finished_projects_are_read_per_project():
    """Light years say nothing about which projects are done."""
    q = lq.build_victory_progress_query()
    assert "GetNumProjectsAdvanced(info.Index)" in q
    assert '"PROJECT_LAUNCH_MARS_BASE"' in q


def test_text_drops_and_logs_trace_lines(caplog):
    lines = [
        "DIPLOMATIC (20 diplomatic points)",
        "MCP_TRACE|Diplomatic failed: attempt to call a nil value",
        "  (Diplomatic could not be read completely)",
        "",
    ]
    with caplog.at_level(logging.WARNING):
        text = lq.victory_progress_text(lines)
    assert text.splitlines() == [lines[0], lines[2]]
    assert "victory progress query: Diplomatic failed" in caplog.text
