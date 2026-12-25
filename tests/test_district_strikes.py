"""City and district ranged strikes: the listing and the city_attack command.

The engine calls themselves are only checkable live; these tests pin the
shared rules, the reply format and the narration.
"""

from __future__ import annotations

import asyncio

import pytest

from civ_mcp import lua as lq
from civ_mcp import narrate as nr
from civ_mcp.lua._helpers import load_lua_template, lua_attack_rules
from civ_mcp.lua.models import FullGameState
from civ_mcp.narrate_unified import narrate_full_state
from civ_mcp.unified_state import (
    _parse_sections,
    _split_sections,
    build_unified_query,
)

STRIKE_CC = (
    "STRIKE|65536|Ur|DISTRICT_CITY_CENTER|1|10,12|28|"
    "UNIT_WARRIOR@11,13~hp:80~dd:35~da:0~r:1~class:MELEE~as:28~ds:20"
    "~md:+3 Ideal Terrain;"
    "UNIT_ARCHER@12,12~hp:20~dd:41~da:0~r:1~class:RANGED"
)
STRIKE_ENC = (
    "STRIKE|65536|Ur|DISTRICT_ENCAMPMENT|0|9,13|30|"
    "UNIT_WARRIOR@11,13~hp:80~dd:37~da:0~r:1~class:MELEE"
)


class TestSharedStrikeRules:
    def test_rules_define_the_strike_helpers(self):
        rules = lua_attack_rules()
        for fn in (
            "strikeProfile",
            "strikeAttackers",
            "strikeCanFire",
            "strikeTargetPlots",
            "classifyStrikeTile",
        ):
            assert f"local function {fn}(" in rules

    def test_listing_and_command_share_the_rules(self):
        rules = lua_attack_rules()
        listing = lq.build_district_strikes_query()
        command = lq.build_city_attack(3, 11, 13)
        for lua in (listing, command):
            assert rules in lua
            # The engine calls are made in the shared rules only
            assert lua.count("CityManager.GetCommandTargets(") == 1
            assert lua.count("CombatManager.SimulateAttackInto(") == 1
            assert "__" not in lua
            assert lua.rstrip().endswith('print("---END---")')
        for template in ("district_strikes.lua", "city_attack.lua"):
            text = load_lua_template(template)
            assert "GetCommandTargets" not in text
            assert "SimulateAttackInto(" not in text
            assert "GetUnitsAt" not in text
        assert "classifyStrikeTile(me, tx, ty)" in listing
        assert "classifyStrikeTile(me, tx, ty)" in command

    def test_a_strike_hits_only_a_military_unit_outside_a_district(self):
        rules = lua_attack_rules()
        assert (
            "if not tile.visible or tile.district ~= nil or tile.def == nil then"
            in rules
        )
        # The war gate stays: no includePeaceful for strikes
        assert "classifyAttackTile(me, tx, ty, false)\n" in rules

    def test_engine_decides_who_fires_and_at_which_tiles(self):
        rules = lua_attack_rules()
        assert (
            "CityManager.CanStartCommand(a.cmd, CityCommandTypes.RANGE_ATTACK) == true"
            in rules
        )
        assert "mods[i] == CityCommandResults.MODIFIER_IS_TARGET" in rules
        # City object for a city center, district object otherwise (as the UI)
        assert "cmd = isCC and city or obj," in rules
        listing = lq.build_district_strikes_query()
        assert "if not strikeCanFire(a) then return end" in listing
        assert "attackTargetToken(a.district, strikeProf, tile, tx, ty)" in listing
        # The listing orders nothing
        assert "RequestCommand" not in listing


class TestCityAttackCommand:
    def test_city_center_by_default(self):
        lua = lq.build_city_attack(3, 11, 13)
        assert "local cityId = 3" in lua
        assert "local dx, dy = nil, nil" in lua
        assert "local tx, ty = 11, 13" in lua

    def test_district_tile_selects_an_encampment(self):
        lua = lq.build_city_attack(3, 11, 13, 9, 14)
        assert "local dx, dy = 9, 14" in lua
        assert "ERR:NO_STRIKE_DISTRICT" in lua

    def test_district_tile_needs_both_coordinates(self):
        with pytest.raises(ValueError):
            lq.build_city_attack(3, 11, 13, district_x=9)

    def test_refusals_come_before_the_order(self):
        lua = lq.build_city_attack(3, 11, 13)
        order = lua.index("CityManager.RequestCommand(")
        for err in (
            "ERR:CITY_NOT_FOUND",
            "ERR:NOT_VISIBLE",
            "ERR:DISTRICT_TARGET",
            "ERR:NOT_MILITARY",
            "ERR:NOT_AT_WAR",
            "ERR:NO_ENEMY",
            "ERR:NOT_A_TARGET",
            "ERR:NO_WALLS",
            "ERR:NO_TARGETS",
            "ERR:CANNOT_ATTACK",
        ):
            assert lua.index(err) < order
        assert "pCity:GetID() ~= cityId" in lua
        assert "OK:CITY_RANGE_ATTACK|" in lua

    def test_game_state_refuses_half_a_district_tile(self):
        from civ_mcp.game_state import GameState

        class Conn:
            async def execute_write(self, lua):
                raise AssertionError("nothing may be sent")

            execute_read = execute_write

        gs = GameState.__new__(GameState)
        gs.conn = Conn()
        out = asyncio.run(gs.city_attack(3, 11, 13, district_x=9))
        assert out.startswith("Error: BAD_PARAMS")

    def _strike(self, read_replies):
        """Run city_attack against a fake connection; returns (text, conn)."""
        from civ_mcp.game_state import GameState

        class Conn:
            def __init__(self):
                self.reads: list[str] = []
                self.writes = 0

            async def execute_write(self, lua):
                self.writes += 1
                return ["OK:CITY_RANGE_ATTACK|Ur -> UNIT_SCOUT@14,11|est_damage:48"]

            async def execute_read(self, lua):
                self.reads.append(lua)
                return read_replies[min(len(self.reads), len(read_replies)) - 1]

        gs = GameState.__new__(GameState)
        gs.conn = Conn()
        return asyncio.run(gs.city_attack(3, 14, 11)), gs.conn

    def test_outcome_is_read_from_gamecore_without_an_attacker(self, monkeypatch):
        """InGame shows the new HP a moment late, so the target is read in
        GameCore with the query attack_unit uses: once before the order, then
        polled until the HP changes."""
        import civ_mcp.game_state as game_state

        async def no_sleep(_):
            return None

        monkeypatch.setattr(game_state.asyncio, "sleep", no_sleep)

        def scout(hp):
            return ["ATTACKER|none", f"TARGET|MILITARY|UNIT_SCOUT|0|5|{hp}|100|0|0|0"]

        text, conn = self._strike([scout(70), scout(70), scout(18)])
        assert text.endswith("Post-combat: enemy HP: 70 -> 18/100")
        assert "your" not in text
        # One order, the rest are GameCore reads
        assert conn.writes == 1 and len(conn.reads) == 3
        assert "local attackerId = nil" in conn.reads[0]
        assert "__" not in conn.reads[0]

        text, _ = self._strike([scout(18), ["ATTACKER|none"]])
        assert text.endswith("Post-combat: enemy HP: 18 -> KILLED")

        text, conn = self._strike([scout(70)])
        assert len(conn.reads) == 5
        assert "has not changed (70/100)" in text

        # Without the state before it, no strike is ordered
        text, conn = self._strike([["ERR:DISTRICT_LOOKUP|boom"]])
        assert text.startswith("Error: COMBAT_STATE_UNREADABLE")
        assert conn.writes == 0

    def test_outcome_query_still_checks_a_unit_attackers_id(self):
        lua = lq.build_attack_outcome_query(7, 12, 4)
        assert "local attackerId = 7" in lua
        assert "attacker:GetID() ~= attackerId" in lua

    def test_executor_accepts_the_optional_district_params(self):
        from civ_mcp.command_executor import _bind_to_signature
        from civ_mcp.game_state import GameState

        bound = _bind_to_signature(
            GameState.city_attack,
            {"city_id": 3, "target_x": 11, "target_y": 13, "district_x": 9, "district_y": 14},
        )
        assert bound["district_x"] == 9 and bound["district_y"] == 14


class TestStrikeListing:
    def test_parse(self, caplog):
        with caplog.at_level("WARNING"):
            strikes = lq.parse_district_strikes_response(
                [
                    "MCP_TRACE|attack_rules|GetAttackStrength failed for Ur: boom",
                    STRIKE_CC,
                    STRIKE_ENC,
                    "STRIKE|oops",
                    "",
                ]
            )
        assert len(strikes) == 2
        cc, enc = strikes
        assert (cc.city_id, cc.city_name, cc.is_city_center) == (65536, "Ur", True)
        assert (cc.x, cc.y, cc.strength) == (10, 12, 28)
        assert [t.unit_type for t in cc.targets] == ["UNIT_WARRIOR", "UNIT_ARCHER"]
        assert cc.targets[1].is_kill and cc.targets[0].is_ranged
        assert enc.district_type == "DISTRICT_ENCAMPMENT" and not enc.is_city_center
        assert "GetAttackStrength failed" in caplog.text
        assert "malformed line" in caplog.text

    def test_narration_names_the_command_params(self):
        text = nr.narrate_district_strikes(
            lq.parse_district_strikes_response([STRIKE_CC, STRIKE_ENC])
        )
        assert "Ur city center at (10,12), ranged strength 28" in text
        assert "city_attack with city_id 65536 and the target's" in text
        assert "Ur DISTRICT_ENCAMPMENT at (9,13), ranged strength 30" in text
        assert "city_id 65536, district_x 9, district_y 13" in text
        assert (
            ">> CAN STRIKE: UNIT_WARRIOR at (11,13) HP:80 class:MELEE"
            " — est ~35 dmg (ranged), strength 28 vs 20 (target's: +3 Ideal Terrain)"
        ) in text
        assert ">> CAN STRIKE: UNIT_ARCHER at (12,12) HP:20 class:RANGED — est ~41 dmg [KILL]" in text

    def test_section_of_the_full_game_state(self):
        assert 'print("===FS_DISTRICT_STRIKES")' in build_unified_query()
        state = FullGameState()
        sections = _split_sections(
            ["===FS_DISTRICT_STRIKES", STRIKE_CC, lq.SENTINEL]
        )
        _parse_sections(state, sections)
        assert len(state.district_strikes) == 1
        text = narrate_full_state(state)
        assert "## City and District Strikes" in text
        # Left out when nothing can fire
        assert "City and District Strikes" not in narrate_full_state(FullGameState())

    def test_cities_section_no_longer_scans_for_targets(self):
        assert "cityTargets" not in load_lua_template("cities.lua")
