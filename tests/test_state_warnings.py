"""Warnings shown in the game state sections they belong to.

They used to be lines of the turn report, which is gone (the change tracker
reports changes only): a gold deficit on the overview's gold line, a
stockpile at its cap on its line, unused trade route capacity on the Trade
Routes line.
"""

from civ_mcp import lua as lq
from civ_mcp import narrate as nr


def _overview(gold: float, gold_per_turn: float) -> lq.GameOverview:
    return lq.GameOverview(
        turn=50, player_id=1, civ_name="Maya", leader_name="Lady Six Sky",
        gold=gold, gold_per_turn=gold_per_turn, science_yield=10.0,
        culture_yield=5.0, faith=0.0, current_research="None",
        current_civic="None", num_cities=3, num_units=5,
    )


def _gold_line(ov: lq.GameOverview) -> str:
    return next(l for l in nr.narrate_overview(ov).split("\n") if l.startswith("Gold:"))


def test_a_deficit_says_when_the_treasury_is_empty():
    line = _gold_line(_overview(gold=100, gold_per_turn=-7))
    assert "!! DEFICIT: treasury empty in ~14 turns" in line


def test_no_deficit_warning_with_income():
    assert "DEFICIT" not in _gold_line(_overview(gold=100, gold_per_turn=3))


def _stockpile_line(s: lq.ResourceStockpile) -> str:
    text = nr.narrate_empire_resources([s], [], {})
    return next(l for l in text.split("\n") if l.strip().startswith(s.name))


def test_a_growing_stockpile_at_its_cap_is_flagged():
    s = lq.ResourceStockpile(name="Iron", amount=50, cap=50, per_turn=3, demand=1, imported=0)
    assert "!! AT CAP" in _stockpile_line(s)


def test_a_stockpile_below_its_cap_or_not_growing_is_not_flagged():
    below = lq.ResourceStockpile(name="Iron", amount=40, cap=50, per_turn=3, demand=1, imported=0)
    flat = lq.ResourceStockpile(name="Iron", amount=50, cap=50, per_turn=1, demand=1, imported=0)
    assert "AT CAP" not in _stockpile_line(below)
    assert "AT CAP" not in _stockpile_line(flat)


def test_unused_trade_route_capacity_is_flagged():
    text = nr.narrate_trade_routes(lq.TradeRouteStatus(capacity=3, active_count=1))
    assert text.split("\n")[0] == "Trade Routes: 1/3 active !! 2 unused"
    full = nr.narrate_trade_routes(lq.TradeRouteStatus(capacity=2, active_count=2))
    assert full.split("\n")[0] == "Trade Routes: 2/2 active"
