"""get_trade_options: the engine's possible deal items for both sides
(trade_options.lua), each with the deal param that puts it into a deal.
Fixture from the live T125 probe: Maya (P1) at war with Cree (P0), which
holds Maya's former city Uxmal."""

from civ_mcp.lua.diplomacy import build_trade_options_query, format_trade_options

WAR_LINES = [
    "CIV|Cree|1",
    "OPT|offer|GOLD|118|0",
    "OPT|offer|RESOURCE|RESOURCE_IRON|1|35|1",
    "OPT|offer|RESOURCE|RESOURCE_COTTON|0|1|1",
    "OPT|offer|AGREEMENT|MAKE_PEACE|10|1",
    "OPT|offer|CITY|1|131073|1|city Coba [owner P1, id 131073] from P1",
    "OPT|offer|CITY|0|393221|1|city Uxmal [owner P0, id 393221], formally ceded (occupied by P0) from P1",
    "OPT|request|AGREEMENT|MAKE_PEACE|10|1",
    "OPT|request|CITY|0|393221|1|city Uxmal [owner P0, id 393221], returned to its original owner from P0",
    "---END---",
]


class TestFormatTradeOptions:
    def test_war_lists_peace_and_the_cede_default(self):
        text = format_trade_options(WAR_LINES, 0)
        assert text.startswith("Trade options with Cree (P0):")
        assert "At war: only a peace deal is possible" in text
        assert "formally ceded in a peace deal by default" in text
        assert "MAKE_PEACE, 10 turns (use propose_peace)" in text

    def test_items_carry_their_params(self):
        text = format_trade_options(WAR_LINES, 0)
        assert "Gold: up to 118 (offer_gold)" in text
        assert "RESOURCE_IRON:<1-35> (strategic, one-off amount) (offer_resources)" in text
        assert "RESOURCE_COTTON (luxury, 30 turns) (offer_resources)" in text
        assert "[1, 131073] city Coba [owner P1, id 131073] from P1 (offer_cities)" in text
        assert (
            "[0, 393221] city Uxmal [owner P0, id 393221], returned to its "
            "original owner from P0 (request_cities)"
        ) in text

    def test_agreement_options_are_listed(self):
        lines = [
            "CIV|Rome|0",
            "OPT|request|AGREEMENT|OPEN_BORDERS|30|1",
            "OPT|request|AGREEMENT|THIRD_PARTY_WAR|30|1",
            "OPT|request|AGREEMENT_OPTION|THIRD_PARTY_WAR|0|Poundmaker",
        ]
        text = format_trade_options(lines, 2)
        assert "OPEN_BORDERS, 30 turns (request_open_borders: true)" in text
        assert (
            "THIRD_PARTY_WAR, 30 turns (request_third_party_war: <player ID>); "
            "options: 0 (Poundmaker)"
        ) in text
        assert "You can give (offer_* params):\n  nothing" in text

    def test_errors(self):
        assert format_trade_options(["ERR:NOT_MET|Have not met player 4"], 4) == (
            "Error: NOT_MET|Have not met player 4"
        )
        text = format_trade_options(["CIV|Rome|0", "ERR:OPTIONS|boom"], 2)
        assert "Could not read: OPTIONS|boom" in text

    def test_city_state_is_refused(self):
        """The engine lists deal items for a city-state, which cannot trade."""
        line = "NOT_MAJOR|Ayutthaya (P5) is not a major civilization"
        assert format_trade_options([f"ERR:{line}", "---END---"], 5) == f"Error: {line}"
        lua = build_trade_options_query(5)
        check = lua.index("if not Players[target]:IsMajor() then")
        # After the HasMet check, so an unmet city-state is not named.
        assert lua.index("HasMet(target)") < check < lua.index('print("CIV|"')


def test_query_template_is_filled():
    lua = build_trade_options_query(0)
    assert "__MCP_" not in lua
    assert "local target = 0" in lua
    assert "local function mcpItemText(" in lua
