"""get_dedications: the text is rendered by dedications.lua."""

import asyncio
from unittest.mock import AsyncMock, MagicMock

from civ_mcp import lua as lq
from civ_mcp.game_state import GameState


def test_query_fills_every_placeholder():
    lua = lq.build_dedications_query()
    assert "__MCP_" not in lua
    assert "__LUA_" not in lua
    assert "local function mcpLocText" in lua
    assert f'print("{lq.SENTINEL}")' in lua


def test_get_dedications_returns_the_lua_text():
    gs = MagicMock()
    gs.conn.execute_write = AsyncMock(
        return_value=["Normal Age - Classical Era", "Active dedications:"]
    )
    text = asyncio.run(GameState.get_dedications(gs))
    assert text == "Normal Age - Classical Era\nActive dedications:"
    gs.conn.execute_write.assert_awaited_once_with(lq.build_dedications_query())
