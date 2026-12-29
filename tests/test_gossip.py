"""Gossip section: the query builder and its trace-line filter.

No Lua runtime here: what gossip.lua reads is verified in-game.
"""

import logging

from civ_mcp import lua as lq


def test_query_fills_template():
    q = lq.build_gossip_query()
    assert "__MCP_SENTINEL_TAG__" not in q
    assert "__LUA" not in q
    assert "local function mcpLocText" in q
    assert q.rstrip().endswith(f'print("{lq.SENTINEL}")')


def test_text_drops_and_logs_trace_lines(caplog):
    lines = [
        "Rome [player 2]:",
        "  T85: Trajan has founded a new city.",
        "MCP_TRACE|attempt to call a nil value",
        "The gossip could not be read completely; some may be missing here.",
    ]
    with caplog.at_level(logging.WARNING):
        text = lq.gossip_text(lines)
    assert text.splitlines() == [lines[0], lines[1], lines[3]]
    assert "attempt to call a nil value" in caplog.text
