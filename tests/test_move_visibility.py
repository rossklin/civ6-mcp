"""The tile describer, which words the tiles a batch revealed."""

from civ_mcp import lua as lq


def test_map_and_describe_queries_share_the_tile_describer():
    map_q = lq.build_map_query()
    desc_q = lq.build_describe_tiles_query([(10, 22), (24, 20)])
    for q in (map_q, desc_q):
        # injected exactly once: a token left in a comment would inject it again
        assert q.count("local function describeTile(plot)") == 1
        assert "__LUA_TILE_DESCRIBE__" not in q and "__MCP" not in q
    assert "{10, 22}, {24, 20}" in desc_q


def test_parse_described_tiles_keeps_pipes_inside_the_line():
    out = lq.parse_described_tiles(["TILE|10,22|  (10,22): COAST {F:1 P:0 G:1}, a|b"])
    assert out == {(10, 22): "  (10,22): COAST {F:1 P:0 G:1}, a|b"}


def test_tile_describer_reads_the_settler_lens_loyalty_warnings():
    for q in (lq.build_map_query(), lq.build_describe_tiles_query([(1, 2)])):
        assert "Map.GetContinentPlotsLoyalty()" in q
        assert '"[loyalty:"' in q


def test_tile_describer_trace_lines_are_logged_and_dropped(caplog):
    lines = [
        "MCP_TRACE|tile_describe|Map.GetContinentPlotsLoyalty failed: boom",
        "TILE|1,2|  (1,2): GRASS [VSL][loyalty:-6]",
    ]
    with caplog.at_level("WARNING"):
        assert lq.drop_tile_trace_lines(lines) == lines[1:]
        assert lq.parse_described_tiles(lines) == {
            (1, 2): "  (1,2): GRASS [VSL][loyalty:-6]"
        }
    assert "GetContinentPlotsLoyalty failed: boom" in caplog.text
