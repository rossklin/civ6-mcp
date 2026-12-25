"""Active Disasters section: the query builder and its trace-line filter.

No Lua runtime here: what disasters.lua reads is verified in-game.
"""

import logging

from civ_mcp import lua as lq


def test_query_fills_template():
    q = lq.build_disasters_query()
    assert "__MCP" not in q
    assert "__LUA" not in q
    assert "local function mcpLocText" in q
    assert q.rstrip().endswith(f'print("{lq.SENTINEL}")')


def test_text_drops_and_logs_trace_lines(caplog):
    lines = [
        "Major Drought (4 more turns): (7,10) Chicago, (7,11) Chicago",
        "MCP_TRACE|attempt to call a nil value",
        "The disasters could not be read completely; some may be missing here.",
    ]
    with caplog.at_level(logging.WARNING):
        text = lq.disasters_text(lines)
    assert text.splitlines() == [lines[0], lines[2]]
    assert "attempt to call a nil value" in caplog.text
