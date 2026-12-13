"""Unit tests for Lua response parsers.

Each parser takes list[str] (pipe-delimited lines from Lua print()) and returns
typed dataclasses. These tests verify the parsing logic with realistic fixtures.
"""

import pytest

from civ_mcp.lua.cities import parse_city_snapshot_response
from civ_mcp.lua.overview import parse_gameover_response, parse_overview_response
from civ_mcp.lua.units import (
    parse_attack_outcome,
    parse_capture_outcome,
    parse_threat_scan_response,
    parse_units_response,
)
from civ_mcp.lua.notifications import parse_end_turn_blocking
from civ_mcp.narrate import narrate_units


# ---------------------------------------------------------------------------
# parse_gameover_response
# ---------------------------------------------------------------------------


class TestParseGameover:
    def test_game_active(self):
        assert parse_gameover_response(["GAME_ACTIVE"]) is None

    def test_victory(self):
        lines = ["GAME_OVER|VICTORY|Gandhi|SCIENCE|alive|Gandhi"]
        result = parse_gameover_response(lines)
        assert result is not None
        assert result.is_game_over is True
        assert result.is_defeat is False
        assert result.winner_name == "Gandhi"
        assert result.victory_type == "SCIENCE"
        assert result.player_alive is True
        assert result.winner_leader == "Gandhi"

    def test_defeat(self):
        lines = ["GAME_OVER|DEFEAT|Gilgamesh|DOMINATION|dead|Gilgamesh"]
        result = parse_gameover_response(lines)
        assert result is not None
        assert result.is_defeat is True
        assert result.victory_type == "DOMINATION"
        assert result.player_alive is False

    def test_empty_lines(self):
        assert parse_gameover_response([]) is None

    def test_minimal_fields(self):
        """Only 2 fields — optional fields should get defaults."""
        lines = ["GAME_OVER|VICTORY"]
        result = parse_gameover_response(lines)
        assert result is not None
        assert result.winner_name == "Unknown"
        assert result.victory_type == "Unknown"


# ---------------------------------------------------------------------------
# parse_overview_response
# ---------------------------------------------------------------------------


class TestParseOverview:
    # Minimal 19-field main line: turn|pid|civ|leader|gold|gpt|sci|cul|faith|
    #   research|civic|cities|units|score|favor|fpt|pop|gold_income|maintenance
    MAIN_LINE = (
        "42|0|CIVILIZATION_INDIA|Gandhi|500.0|10.5|25.0|18.0|12.0|"
        "TECH_POTTERY|CIVIC_CODE_OF_LAWS|3|5|120|10|2|15|35.0|24.5"
    )

    def test_basic_fields(self):
        result = parse_overview_response([self.MAIN_LINE])
        assert result.turn == 42
        assert result.player_id == 0
        assert result.civ_name == "CIVILIZATION_INDIA"
        assert result.leader_name == "Gandhi"
        assert result.gold == 500.0
        assert result.gold_per_turn == 10.5
        assert result.science_yield == 25.0
        assert result.culture_yield == 18.0
        assert result.faith == 12.0
        assert result.current_research == "TECH_POTTERY"
        assert result.current_civic == "CIVIC_CODE_OF_LAWS"
        assert result.num_cities == 3
        assert result.num_units == 5
        assert result.score == 120

    def test_rankings(self):
        lines = [
            self.MAIN_LINE,
            "RANK|0|India|120",
            "RANK|1|Sumeria|95",
        ]
        result = parse_overview_response(lines)
        assert result.rankings is not None
        assert len(result.rankings) == 2
        assert result.rankings[0].civ_name == "India"
        assert result.rankings[1].score == 95

    def test_era_info(self):
        lines = [self.MAIN_LINE, "ERA|Classical|15|12|24"]
        result = parse_overview_response(lines)
        assert result.era_name == "Classical"
        assert result.era_score == 15
        assert result.era_dark_threshold == 12
        assert result.era_golden_threshold == 24

    def test_exploration(self):
        lines = [self.MAIN_LINE, "EXPLORE|200|1000"]
        result = parse_overview_response(lines)
        assert result.explored_land == 200
        assert result.total_land == 1000

    def test_empty_raises(self):
        with pytest.raises(ValueError, match="Empty overview response"):
            parse_overview_response([])

    def test_too_few_fields_raises(self):
        with pytest.raises(ValueError, match="expected >=14"):
            parse_overview_response(["1|2|3"])


# ---------------------------------------------------------------------------
# parse_units_response
# ---------------------------------------------------------------------------


class TestParseUnits:
    # Fields: id|name|type|x,y|moves/max|hp/max|cs|rs|charges|targets|promo|upgrade|upgrade_target|upgrade_cost|valid_imps|religion
    WARRIOR = "0|Warrior|UNIT_WARRIOR|10,24|2.0/2.0|100/100|20|0|0||0|0|||"
    BUILDER = "1|Builder|UNIT_BUILDER|12,22|2.0/2.0|100/100|0|0|3||0|0|||IMPROVEMENT_FARM;IMPROVEMENT_MINE|"

    def test_basic_warrior(self):
        units = parse_units_response([self.WARRIOR])
        assert len(units) == 1
        u = units[0]
        assert u.unit_id == 0
        assert u.name == "Warrior"
        assert u.unit_type == "UNIT_WARRIOR"
        assert u.x == 10
        assert u.y == 24
        assert u.moves_remaining == 2.0
        assert u.health == 100
        assert u.combat_strength == 20
        assert u.ranged_strength == 0
        assert u.build_charges == 0

    def test_builder_with_improvements(self):
        units = parse_units_response([self.BUILDER])
        u = units[0]
        assert u.build_charges == 3
        assert "IMPROVEMENT_FARM" in u.valid_improvements
        assert "IMPROVEMENT_MINE" in u.valid_improvements

    def test_upgrade_possible_with_resource_cost(self):
        line = "4|Warrior|UNIT_WARRIOR|10,24|2/2|100/100|20|0|0||0|1|UNIT_SWORDSMAN|110~RESOURCE_IRON~20||"
        u = parse_units_response([line])[0]
        assert u.can_upgrade is True
        assert u.upgrade_target == "UNIT_SWORDSMAN"
        assert u.upgrade_cost == 110
        assert u.upgrade_resource == "RESOURCE_IRON"
        assert u.upgrade_resource_cost == 20
        assert "**CAN UPGRADE to UNIT_SWORDSMAN (110g + 20 IRON)**" in narrate_units([u])

    def test_upgrade_not_yet_possible_still_shows_cost(self):
        line = "5|Slinger|UNIT_SLINGER|10,24|2/2|100/100|5|15|0||0|0|UNIT_ARCHER|60||"
        u = parse_units_response([line])[0]
        assert u.can_upgrade is False
        assert u.upgrade_cost == 60
        assert u.upgrade_resource == ""
        text = narrate_units([u])
        assert "[upgrade to UNIT_ARCHER costs 60g]" in text
        assert "CAN UPGRADE" not in text

    def test_no_upgrade_shows_no_flag(self):
        text = narrate_units(parse_units_response([self.WARRIOR]))
        assert "upgrade" not in text.lower()

    def test_multiple_units(self):
        units = parse_units_response([self.WARRIOR, self.BUILDER])
        assert len(units) == 2

    def test_short_line_skipped(self):
        units = parse_units_response(["too|few|fields"])
        assert len(units) == 0

    def test_targets_legacy_bare(self):
        # Legacy bare "x,y" target form (no estimate) still parses.
        line = "2|Archer|UNIT_ARCHER|5,5|2.0/2.0|100/100|25|25|0|14,6;15,7|0|0|||"
        units = parse_units_response([line])
        t = units[0].targets
        assert len(t) == 2
        assert t[0].x == 14 and t[0].y == 6
        assert t[1].x == 15 and t[1].y == 7
        assert t[0].est_damage_to_defender == 0

    def test_targets_with_estimate(self):
        # New format: eName@x,y~hp:N~dd:N~da:N~r:0/1~m:mod,mod
        # dd/da are the engine's predicted damage to defender/attacker.
        tgt = "UNIT_WARRIOR@14,6~hp:100~dd:30~da:18~r:0~m:att Battlecry +7,hills +3"
        line = f"2|Archer|UNIT_ARCHER|5,5|2.0/2.0|100/100|25|25|0|{tgt}|0|0|||"
        units = parse_units_response([line])
        t = units[0].targets
        assert len(t) == 1
        assert t[0].unit_type == "UNIT_WARRIOR"
        assert t[0].x == 14 and t[0].y == 6
        assert t[0].hp == 100
        assert t[0].is_ranged is False
        # Engine damage values carried verbatim
        assert t[0].est_damage_to_defender == 30
        assert t[0].est_damage_to_attacker == 18
        assert "att Battlecry +7" in t[0].modifiers
        assert "hills +3" in t[0].modifiers

    def test_target_ranged_kill(self):
        # Ranged attacker, enough damage to kill: is_kill True, no counter-damage.
        tgt = "UNIT_WARRIOR@14,6~hp:20~dd:25~da:0~r:1~m:"
        line = f"2|Archer|UNIT_ARCHER|5,5|2.0/2.0|100/100|25|25|0|{tgt}|0|0|||"
        units = parse_units_response([line])
        t = units[0].targets[0]
        assert t.is_ranged is True
        assert t.est_damage_to_attacker == 0
        assert t.est_damage_to_defender >= 20
        assert t.is_kill is True

    def test_target_capture_kind(self):
        # Unescorted civilian: capture target, no damage fields.
        tgt = "UNIT_BUILDER@14,6~hp:100~kind:capture"
        line = f"2|Warrior|UNIT_WARRIOR|5,5|2.0/2.0|100/100|20|0|0|{tgt}|0|0|||"
        units = parse_units_response([line])
        t = units[0].targets[0]
        assert t.kind == "capture"
        assert t.unit_type == "UNIT_BUILDER"
        assert t.hp == 100
        assert t.est_damage_to_defender == 0
        assert t.is_kill is False

    def test_target_displace_kind(self):
        # A great person cannot be captured: it retreats to its owner's
        # nearest city, so the target is listed as displace.
        from civ_mcp.narrate import _format_attack_target

        tgt = "UNIT_GREAT_GENERAL@14,6~hp:100~kind:displace"
        line = f"2|Warrior|UNIT_WARRIOR|5,5|2.0/2.0|100/100|20|0|0|{tgt}|0|0|||"
        t = parse_units_response([line])[0].targets[0]
        assert t.kind == "displace"
        assert t.unit_type == "UNIT_GREAT_GENERAL"
        text = _format_attack_target(t)
        assert "CAN DISPLACE: UNIT_GREAT_GENERAL at (14,6)" in text
        assert "CAN CAPTURE" not in text
        assert "retreats to its owner's nearest city" in text

        # Escorted: a melee kill of the escort displaces it, no capture.
        tgt2 = "UNIT_WARRIOR@15,7~hp:60~dd:55~da:10~r:0~displaces:UNIT_GREAT_GENERAL"
        line2 = f"2|Warrior|UNIT_WARRIOR|5,5|2.0/2.0|100/100|20|0|0|{tgt2}|0|0|||"
        t2 = parse_units_response([line2])[0].targets[0]
        assert t2.displaces == "UNIT_GREAT_GENERAL"
        assert t2.captures == ""
        text2 = _format_attack_target(t2)
        assert "does not capture UNIT_GREAT_GENERAL" in text2
        assert "kill escort to capture" not in text2

    def test_target_theological_and_captures(self):
        # Theological combat estimate + escort-capture annotation on a
        # military target.
        tgt = (
            "UNIT_APOSTLE@14,6~hp:100~dd:40~da:22~r:0~kind:theological~m:"
            "def Cross-Cultural Dialogue +5"
        )
        line = f"2|Apostle|UNIT_APOSTLE|5,5|2.0/2.0|100/100|0|0|3|{tgt}|0|0|||"
        units = parse_units_response([line])
        t = units[0].targets[0]
        assert t.kind == "theological"
        assert t.est_damage_to_defender == 40
        assert t.est_damage_to_attacker == 22
        assert "def Cross-Cultural Dialogue +5" in t.modifiers

        tgt2 = "UNIT_BARBARIAN_WARRIOR@15,7~hp:60~dd:55~da:10~r:0~captures:UNIT_SETTLER"
        line2 = f"2|Warrior|UNIT_WARRIOR|5,5|2.0/2.0|100/100|20|0|0|{tgt2}|0|0|||"
        units2 = parse_units_response([line2])
        t2 = units2[0].targets[0]
        assert t2.kind == "attack"  # default when kind absent
        assert t2.captures == "UNIT_SETTLER"

    def test_target_district(self):
        # Hostile defensible district: the DISTRICT_* type is the target,
        # with the defense layer's HP/max and the owning city's name.
        from civ_mcp.narrate import _format_attack_target

        tgt = (
            "DISTRICT_CITY_CENTER@13,14~hp:150~dd:46~da:23~r:0"
            "~kind:district~max:200~city:Maskotew"
        )
        line = f"2|Warrior|UNIT_WARRIOR|12,13|2.0/2.0|100/100|20|0|0|{tgt}|0|0|||"
        t = parse_units_response([line])[0].targets[0]
        assert t.kind == "district"
        assert t.unit_type == "DISTRICT_CITY_CENTER"
        assert (t.x, t.y) == (13, 14)
        assert t.hp == 150 and t.hp_max == 200
        assert t.city == "Maskotew"
        text = _format_attack_target(t)
        assert "CAN ATTACK: DISTRICT_CITY_CENTER of Maskotew at (13,14)" in text
        assert "HP:150/200" in text
        assert "est ~46 dmg, take ~23" in text

    def test_target_district_never_tagged_kill(self):
        # Enough damage to empty the defense layer is not a "kill" for a
        # district (melee takes the city, ranged cannot).
        from civ_mcp.narrate import _format_attack_target

        tgt = "DISTRICT_CITY_CENTER@13,14~hp:20~dd:46~da:0~r:1~kind:district~max:200"
        line = f"2|Archer|UNIT_ARCHER|12,12|2.0/2.0|100/100|15|25|0|{tgt}|0|0|||"
        t = parse_units_response([line])[0].targets[0]
        text = _format_attack_target(t)
        assert "[KILL]" not in text
        assert "DISTRICT_CITY_CENTER at (13,14) HP:20/200" in text


# ---------------------------------------------------------------------------
# parse_attack_outcome
# ---------------------------------------------------------------------------


class TestParseAttackOutcome:
    def test_enemy_killed(self):
        lines = ["OUTCOME|att_hp:88|att_max:100|enemy:KILLED", "---END---"]
        outcome = parse_attack_outcome(lines)
        assert outcome is not None
        assert outcome.attacker_hp == 88
        assert outcome.attacker_max == 100
        assert outcome.enemy_present is False

    def test_enemy_survives(self):
        lines = ["OUTCOME|att_hp:80|att_max:100|enemy:UNIT_WARRIOR|enemy_hp:31|enemy_max:100"]
        outcome = parse_attack_outcome(lines)
        assert outcome is not None
        assert outcome.enemy_present is True
        assert outcome.enemy_type == "UNIT_WARRIOR"
        assert outcome.enemy_hp == 31
        assert outcome.enemy_max == 100
        assert outcome.attacker_hp == 80

    def test_captured_city(self):
        # The target district's city now belongs to the local player
        lines = ["OUTCOME|att_hp:100|att_max:100|enemy:CAPTURED_CITY"]
        outcome = parse_attack_outcome(lines)
        assert outcome is not None
        assert outcome.enemy_present is False
        assert outcome.enemy_type == "CAPTURED_CITY"


class TestParseCaptureOutcome:
    def test_ours_lines_collected(self):
        # OURS| lists local-player units on the target tile — the ownership
        # evidence that verifies a civilian capture (no damage lands).
        assert parse_capture_outcome(
            ["OURS|UNIT_WARRIOR", "OURS|UNIT_SETTLER", "---END---"]
        ) == ["UNIT_WARRIOR", "UNIT_SETTLER"]

    def test_no_ours_lines_empty(self):
        assert parse_capture_outcome(["---END---"]) == []

    def test_no_outcome_line(self):
        assert parse_attack_outcome(["some other line"]) is None


# ---------------------------------------------------------------------------
# parse_threat_scan_response
# ---------------------------------------------------------------------------


class TestParseThreatScan:
    def test_standard_threat(self):
        line = "THREAT|63|Barbarian|UNIT_WARRIOR|15,30|100/100|CS:20|RS:0|dist:3|cs:0|uid:42"
        threats = parse_threat_scan_response([line])
        assert len(threats) == 1
        t = threats[0]
        assert t.owner_id == 63
        assert t.owner_name == "Barbarian"
        assert t.unit_type == "UNIT_WARRIOR"
        assert t.x == 15
        assert t.y == 30
        assert t.hp == 100
        assert t.combat_strength == 20
        assert t.distance == 3
        assert t.unit_id == 42

    def test_city_state_threat(self):
        line = (
            "THREAT|10|Zanzibar|UNIT_ARCHER|8,12|80/100|CS:25|RS:25|dist:2|cs:1|uid:5"
        )
        threats = parse_threat_scan_response([line])
        assert threats[0].is_city_state is True

    def test_non_threat_lines_skipped(self):
        threats = parse_threat_scan_response(["SOME_OTHER_LINE", "ALSO_NOT_THREAT"])
        assert len(threats) == 0

    def test_legacy_format(self):
        """Older format without owner_id/owner_name."""
        line = "THREAT|UNIT_WARRIOR|15,30|100/100|CS:20|RS:0|dist:3"
        threats = parse_threat_scan_response([line])
        assert len(threats) == 1
        assert threats[0].unit_type == "UNIT_WARRIOR"
        assert threats[0].x == 15

# ---------------------------------------------------------------------------
# parse_end_turn_blocking
# ---------------------------------------------------------------------------


class TestParseEndTurnBlocking:
    def test_none(self):
        assert parse_end_turn_blocking(["NONE"]) == []

    def test_single_blocker(self):
        blockers = parse_end_turn_blocking(
            ["BLOCKING|UNIT_NEEDS_ORDERS|Warrior at 10,24"]
        )
        assert len(blockers) == 1
        assert blockers[0] == ("UNIT_NEEDS_ORDERS", "Warrior at 10,24")

    def test_multiple_blockers(self):
        lines = [
            "BLOCKING|UNIT_NEEDS_ORDERS|Warrior at 10,24",
            "BLOCKING|CHOOSE_PRODUCTION|Delhi needs production",
        ]
        blockers = parse_end_turn_blocking(lines)
        assert len(blockers) == 2

    def test_empty_lines(self):
        assert parse_end_turn_blocking([]) == []


# ---------------------------------------------------------------------------
# parse_city_snapshot_response
# ---------------------------------------------------------------------------


class TestParseCitySnapshot:
    def test_producing_city(self):
        line = "CITY|0|Athens|7|UNIT_SETTLER|3.2|12|100.0|0.5|-1|1.00|0"
        cities = parse_city_snapshot_response([line])
        assert len(cities) == 1
        c = cities[0]
        assert c.city_id == 0
        assert c.name == "Athens"
        assert c.population == 7
        assert c.currently_building == "UNIT_SETTLER"
        assert c.food_surplus == pytest.approx(3.2)
        assert c.turns_to_grow == 12
        assert c.loyalty == pytest.approx(100.0)
        assert c.loyalty_per_turn == pytest.approx(0.5)
        assert c.turns_to_starve == -1
        assert c.housing_multiplier == pytest.approx(1.0)
        assert c.occupied is False

    def test_idle_city(self):
        # "nothing" producing, stagnant (neither growing nor starving) at
        # the housing cap, loyalty pressure
        line = "CITY|1|Corinth|4|nothing|1.0|-1|73.5|-2.0|-1|0.00|0"
        cities = parse_city_snapshot_response([line])
        c = cities[0]
        assert c.currently_building == "nothing"
        assert c.turns_to_grow == -1
        assert c.turns_to_starve == -1
        assert c.housing_multiplier == pytest.approx(0.0)
        assert c.loyalty_per_turn == pytest.approx(-2.0)

    def test_starving_occupied_city(self):
        line = "CITY|4|Argos|5|nothing|-2.0|-1|50.0|-1.0|3|1.00|1"
        c = parse_city_snapshot_response([line])[0]
        assert c.turns_to_starve == 3
        assert c.occupied is True

    def test_float_formatted_ints(self):
        # Lua may print integers as floats ("7.0"); _int() normalizes both.
        line = "CITY|2|Thebes|9.0|BUILDING_GRANARY|2.5|8.0|95.0|-0.3|-1.0|0.50|0"
        cities = parse_city_snapshot_response([line])
        assert cities[0].population == 9
        assert cities[0].turns_to_grow == 8
        assert cities[0].turns_to_starve == -1

    def test_non_city_lines_skipped(self):
        lines = ["FORMATION|9|1|SETTLER", "some unsolicited tuner print"]
        assert parse_city_snapshot_response(lines) == []

    def test_malformed_line_skipped(self):
        assert parse_city_snapshot_response(["CITY|3|Sparta"]) == []

    def test_line_without_growth_fields_skipped(self):
        # The pre-starvation format (9 fields) is no longer accepted.
        line = "CITY|0|Athens|7|UNIT_SETTLER|3.2|12|100.0|0.5"
        assert parse_city_snapshot_response([line]) == []


class TestGrowthAlerts:
    @staticmethod
    def _alerts(**kwargs):
        from civ_mcp import lua as lq
        from civ_mcp.end_turn import _growth_alerts

        city = lq.CitySnapshot(
            city_id=1, name="Sippar", population=6,
            currently_building="nothing", **kwargs,
        )
        return [e.message for e in _growth_alerts([city])]

    def test_growing_city_is_silent(self):
        assert self._alerts(food_surplus=3.0, turns_to_grow=5) == []

    def test_positive_surplus_without_growth_is_stagnant(self):
        # The case an agent reported: +1.0 food/t and -1 turns to grow.
        msgs = self._alerts(
            food_surplus=1.0, turns_to_grow=-1, housing_multiplier=0.0
        )
        assert len(msgs) == 1
        assert msgs[0].startswith("STAGNANT: Sippar")
        assert "x0.00" in msgs[0] and "needs housing" in msgs[0]

    def test_zero_surplus_is_stagnant(self):
        msgs = self._alerts(food_surplus=0.0, turns_to_grow=-1)
        assert len(msgs) == 1
        assert "0 food surplus" in msgs[0]

    def test_starving_names_the_turns(self):
        msgs = self._alerts(food_surplus=-2.0, turns_to_grow=-1, turns_to_starve=3)
        assert len(msgs) == 1
        assert msgs[0].startswith("STARVING: Sippar")
        assert "in 3 turns" in msgs[0]

    def test_occupied_city_without_growth_is_silent(self):
        assert self._alerts(food_surplus=1.0, turns_to_grow=-1, occupied=True) == []

    def test_occupied_city_still_reports_starvation(self):
        msgs = self._alerts(
            food_surplus=-1.0, turns_to_grow=-1, turns_to_starve=4, occupied=True
        )
        assert len(msgs) == 1 and msgs[0].startswith("STARVING")

    def test_slow_growth(self):
        msgs = self._alerts(food_surplus=0.5, turns_to_grow=20)
        assert len(msgs) == 1 and msgs[0].startswith("SLOW GROWTH")

    def test_empty_lines(self):
        assert parse_city_snapshot_response([]) == []
