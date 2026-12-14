"""Great People section: the query builder and its trace-line filter."""

import logging

from civ_mcp import lua as lq


def test_query_fills_template():
    q = lq.build_great_people_query()
    assert "__MCP" not in q
    assert q.rstrip().endswith(f'print("{lq.SENTINEL}")')
    # Ability text comes from the timeline entry, as in the game's screen
    for field in ("ActionUsageText", "ActionEffectText", "PassiveEffectText"):
        assert f"entry.{field}" in q


def test_text_drops_and_logs_trace_lines(caplog):
    lines = [
        "1 Great People:",
        "MCP_TRACE|great_people: no ability text for GREAT_PERSON_INDIVIDUAL_X",
        "Great Prophet: Hildegard of Bingen (Medieval Era) - Unclaimed - your points: 400/360 [CAN RECRUIT]",
        "    Requires: Must be on a completed Holy Site.",
    ]
    with caplog.at_level(logging.WARNING):
        text = lq.great_people_text(lines)
    assert "MCP_TRACE" not in text
    assert text.splitlines() == [lines[0], lines[2], lines[3]]
    assert "no ability text for GREAT_PERSON_INDIVIDUAL_X" in caplog.text
