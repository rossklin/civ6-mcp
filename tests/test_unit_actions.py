"""Tests for the UACTION enumeration (available unit actions in game state).

units.lua emits ``UACTION|unit_id|action_id|category|needs[|detail]`` lines
beside the per-unit UNITS| lines; parse_units_response attaches them to the
matching UnitInfo and narrate_units renders them as a compact unit_action
hint list. The unit_action.lua executor template is covered by tag-
substitution and content checks (no Lua runtime here — live behavior is
verified in-game).
"""

import asyncio

import pytest

from civ_mcp import lua as lq
from civ_mcp.game_state import GameState
from civ_mcp.narrate import narrate_units

# Realistic shaped output of build_units_query: one UNITS| line per unit
# (16 columns) plus FORMATION|/UACTION| lines emitted in later passes.
# UACTION|unit_id|action_id|category|needs|disabled|detail[|reasons]
_SAMPLE_LINES = [
    # id|name|type|x,y|moves/max|hp/max|cs|rs|charges|targets|promo|canUp|upName|upCost|imps|religion
    "7|Warrior|UNIT_WARRIOR|10,20|2/2|100/100|20|0|0||||0|||",
    "12|Settler|UNIT_SETTLER|11,21|2/2|100/100|0|0|0||||0|||",
    "15|Trader|UNIT_TRADER|9,19|2/2|100/100|0|0|0||||0|||",
    "21|Great Engineer|UNIT_GREAT_ENGINEER|5,5|2/2|100/100|0|0|1||||0|||",
    "UACTION|7|UNITOPERATION_FORTIFY|INPLACE|none|0|",
    "UACTION|7|UNITOPERATION_ALERT|INPLACE|none|0|",
    "UACTION|7|UNITCOMMAND_CONDEMN_HERETIC|SPECIFIC|none|0|",
    "UACTION|7|UNITCOMMAND_ENTER_FORMATION|SPECIFIC|unit|0|partners:12",
    "UACTION|7|UNITOPERATION_COASTAL_RAID|ATTACK|plot|0|",
    "UACTION|7|UNITOPERATION_WMD_STRIKE|ATTACK|wmd|0|types:WMD_NUCLEAR_DEVICE",
    "UACTION|7|UNITCOMMAND_FORM_CORPS|SPECIFIC|unit|1||Requires the Nationalism civic",
    "UACTION|7|UNITCOMMAND_UPGRADE|SPECIFIC|none|1||Requires 320 Gold",
    "UACTION|12|UNITCOMMAND_GIFT|INPLACE|none|0|",
    "UACTION|21|UNITCOMMAND_ACTIVATE_GREAT_PERSON|SPECIFIC|none|1||Must be on a completed Industrial Zone district",
    "FORMATION|7|12|SETTLER",
]


class TestParseUnitActions:
    def test_actions_attach_to_correct_unit(self):
        units = lq.parse_units_response(_SAMPLE_LINES)
        by_id = {u.unit_id: u for u in units}
        assert len(by_id[7].available_actions) == 8
        assert len(by_id[12].available_actions) == 1

    def test_action_fields(self):
        units = lq.parse_units_response(_SAMPLE_LINES)
        fortify = next(
            a
            for a in units[0].available_actions
            if a.action_id == "UNITOPERATION_FORTIFY"
        )
        assert fortify.category == "INPLACE"
        assert fortify.needs == "none"
        assert fortify.detail == ""
        assert fortify.disabled is False
        assert fortify.reasons == []
        partners = next(
            a
            for a in units[0].available_actions
            if a.action_id == "UNITCOMMAND_ENTER_FORMATION"
        )
        assert partners.needs == "unit"
        assert partners.detail == "partners:12"
        wmd = next(
            a
            for a in units[0].available_actions
            if a.action_id == "UNITOPERATION_WMD_STRIKE"
        )
        assert wmd.needs == "wmd"
        assert wmd.detail == "types:WMD_NUCLEAR_DEVICE"

    def test_disabled_actions_carry_reasons(self):
        units = lq.parse_units_response(_SAMPLE_LINES)
        by_id = {u.unit_id: u for u in units}
        corps = next(
            a
            for a in by_id[7].available_actions
            if a.action_id == "UNITCOMMAND_FORM_CORPS"
        )
        assert corps.disabled is True
        assert corps.reasons == ["Requires the Nationalism civic"]
        gp = next(
            a
            for a in by_id[21].available_actions
            if a.action_id == "UNITCOMMAND_ACTIVATE_GREAT_PERSON"
        )
        assert gp.disabled is True
        assert gp.reasons == ["Must be on a completed Industrial Zone district"]

    def test_unit_without_actions_gets_empty_list(self):
        units = lq.parse_units_response(
            [
                "3|Scout|UNIT_SCOUT|1,1|3/3|100/100|10|0|0||||0|||",
            ]
        )
        assert units[0].available_actions == []

    def test_malformed_lines_skipped(self):
        units = lq.parse_units_response(
            [
                "7|Warrior|UNIT_WARRIOR|10,20|2/2|100/100|20|0|0||||0|||",
                "UACTION|x|UNITOPERATION_FORTIFY|INPLACE|none|0|",  # bad unit id
                "UACTION|7|UNITOPERATION_FORTIFY|INPLACE",  # too few fields
                "UACTION|7|UNITOPERATION_SLEEP|INPLACE|none|0|",
            ]
        )
        assert len(units[0].available_actions) == 1
        assert units[0].available_actions[0].action_id == "UNITOPERATION_SLEEP"

    def test_formation_parsing_unaffected(self):
        units = lq.parse_units_response(_SAMPLE_LINES)
        by_id = {u.unit_id: u for u in units}
        assert by_id[7].formation_linked_to == 12


class TestNarrateUnitActions:
    def test_renders_compact_action_line(self):
        units = lq.parse_units_response(_SAMPLE_LINES)
        text = narrate_units(units)
        warrior_block = text.split("[id:7]")[1].split("[id:12]")[0]
        # Full ids (exactly what the unit_action command takes — the prefix
        # cannot be guessed), needs hints appended, detail kept
        unit_action_line = next(
            ln for ln in warrior_block.splitlines() if ">> unit_action:" in ln
        )
        assert unit_action_line.strip() == (
            ">> unit_action: UNITOPERATION_FORTIFY, UNITOPERATION_ALERT, "
            "UNITCOMMAND_CONDEMN_HERETIC, "
            "UNITCOMMAND_ENTER_FORMATION(target_unit_id)[partners:12], "
            "UNITOPERATION_COASTAL_RAID(x,y), "
            "UNITOPERATION_WMD_STRIKE(wmd_type,x,y)[types:WMD_NUCLEAR_DEVICE]"
        )
        # Disabled actions land on the "not yet possible" line with the
        # engine's reason; enabled ones never mix in
        assert (
            "not yet possible: UNITCOMMAND_FORM_CORPS — Requires the Nationalism civic"
            in warrior_block
        )
        assert "UNITCOMMAND_UPGRADE — Requires 320 Gold" in warrior_block
        unit_action_line = next(
            ln for ln in warrior_block.splitlines() if ">> unit_action:" in ln
        )
        assert "FORM_CORPS" not in unit_action_line
        # Unit without actions shows no hint line (trader id 15 has none)
        trader_block = text.split("[id:15]")[1]
        assert "unit_action:" not in trader_block

    def test_queued_destination_is_parsed_and_shown(self):
        units = lq.parse_units_response(
            [
                # 17th column: destination of a queued multi-turn move
                "7|Warrior|UNIT_WARRIOR|10,20|0/2|100/100|20|0|0||||0||||11,21",
                "8|Scout|UNIT_SCOUT|1,1|3/3|100/100|10|0|0||||0||||",
                # older 16-column line still parses
                "9|Builder|UNIT_BUILDER|2,2|2/2|100/100|0|0|3||||0|||",
            ]
        )
        by_id = {u.unit_id: u for u in units}
        assert by_id[7].queued_destination == (11, 21)
        assert by_id[8].queued_destination is None
        assert by_id[9].queued_destination is None
        text = narrate_units(units)
        assert "[MOVING TO (11,21)]" in text.split("[id:7]")[0]
        assert text.count("MOVING TO") == 1

    def test_fallback_reasons_for_builder_actions_are_in_the_template(self):
        """The engine returns no reason for these common builder cases, so
        units.lua names the cause itself (text only checkable live)."""
        lua = lq.build_units_query()
        for text in (
            "this tile is outside your territory",
            "this tile holds a district or city center",
            "this tile has no feature to remove",
        ):
            assert text in lua
        assert "UnitManager.GetQueuedDestination(u)" in lua


class TestLuaTemplate:
    def test_template_contains_enumeration(self):
        """units.lua ships the UACTION pass and the deny-list of dedicated
        commands (parse would silently drop the whole feature otherwise)."""
        lua = lq.build_units_query()
        assert 'print("UACTION|"' in lua or "UACTION|" in lua
        for denied in (
            "UNITOPERATION_MOVE_TO",
            "UNITOPERATION_RANGE_ATTACK",
            "UNITOPERATION_AIR_ATTACK",
            "UNITOPERATION_FOUND_CITY",
            "UNITOPERATION_FOUND_RELIGION",
            "UNITOPERATION_EVANGELIZE_BELIEF",
            "UNITOPERATION_MAKE_TRADE_ROUTE",
            "UNITOPERATION_SKIP_TURN",
            "UNITCOMMAND_NAME_UNIT",
        ):
            assert f"{denied} = true" in lua
        # Tag substitution happened
        assert "__MCP_SENTINEL_TAG__" not in lua
        assert "__LUA_OCCUPANCY_CLASS__" not in lua


class TestBuildUnitAction:
    def test_minimal_substitution(self):
        lua = lq.build_unit_action(7, "UNITCOMMAND_CONDEMN_HERETIC")
        assert 'local actionId = "UNITCOMMAND_CONDEMN_HERETIC"' in lua
        assert "UnitManager.GetUnit(me, 7)" in lua
        # All optional flags off
        assert "if false then" in lua
        # No unsubstituted tags remain
        for tag in (
            "__UNIT_ID__",
            "__ACTION_ID__",
            "__HAS_PLOT__",
            "__P_X__",
            "__P_Y__",
            "__HAS_TARGET_UNIT__",
            "__TARGET_UNIT_ID__",
            "__HAS_IMPROVEMENT__",
            "__IMPROVEMENT__",
            "__HAS_PROMOTION__",
            "__PROMOTION_TYPE__",
            "__HAS_WMD__",
            "__WMD_TYPE__",
            "__MCP_SENTINEL_TAG__",
        ):
            assert tag not in lua

    def test_plot_params_substituted(self):
        lua = lq.build_unit_action(
            3, "UNITOPERATION_COASTAL_RAID", target_x=12, target_y=4
        )
        assert "if true then" in lua
        assert "PARAM_X0" in lua  # spy-key routing lives in the template

    def test_all_params_substituted(self):
        lua = lq.build_unit_action(
            9,
            "UNITOPERATION_WMD_STRIKE",
            target_x=1,
            target_y=2,
            wmd_type="WMD_NUCLEAR_DEVICE",
        )
        assert '"WMD_NUCLEAR_DEVICE"' in lua

    def test_mismatched_coords_rejected(self):
        with pytest.raises(ValueError):
            lq.build_unit_action(7, "UNITOPERATION_REBASE", target_x=5)

    def test_wmd_requires_plot(self):
        with pytest.raises(ValueError):
            lq.build_unit_action(7, "UNITOPERATION_WMD_STRIKE", wmd_type="WMD_NUCLEAR_DEVICE")

    def test_target_dimensions_mutually_exclusive(self):
        # improvement + plot: the Lua improvement branch would overwrite
        # PARAM_X/PARAM_Y with the unit's own tile — must be rejected loudly
        with pytest.raises(ValueError):
            lq.build_unit_action(
                7,
                "UNITOPERATION_BUILD_IMPROVEMENT",
                target_x=5,
                target_y=6,
                improvement="IMPROVEMENT_FARM",
            )
        with pytest.raises(ValueError):
            lq.build_unit_action(
                7, "UNITCOMMAND_FORM_CORPS", target_unit_id=9, improvement="IMPROVEMENT_FORT"
            )
        with pytest.raises(ValueError):
            lq.build_unit_action(
                7, "UNITCOMMAND_FORM_CORPS", target_unit_id=9, target_x=1, target_y=2
            )

    def test_promotion_excludes_other_params(self):
        with pytest.raises(ValueError):
            lq.build_unit_action(
                7,
                "UNITCOMMAND_PROMOTE",
                promotion_type="PROMOTION_CITY_ASSAULT",
                target_x=1,
                target_y=2,
            )
        with pytest.raises(ValueError):
            lq.build_unit_action(
                7,
                "UNITCOMMAND_PROMOTE",
                promotion_type="PROMOTION_CITY_ASSAULT",
                target_unit_id=9,
            )

    def test_wmd_plot_combination_is_valid(self):
        lua = lq.build_unit_action(
            7,
            "UNITOPERATION_WMD_STRIKE",
            target_x=10,
            target_y=20,
            wmd_type="WMD_NUCLEAR_DEVICE",
        )
        assert "if true then" in lua
        with pytest.raises(ValueError):
            lq.build_unit_action(
                7,
                "UNITOPERATION_WMD_STRIKE",
                target_x=10,
                target_y=20,
                wmd_type="WMD_NUCLEAR_DEVICE",
                target_unit_id=9,
            )

    def test_deny_list_and_execution_paths_present(self):
        lua = lq.build_unit_action(1, "UNITCOMMAND_GIFT")
        # Same deny-list as the state enumeration
        for denied in (
            "UNITOPERATION_MOVE_TO",
            "UNITOPERATION_RANGE_ATTACK",
            "UNITOPERATION_FOUND_CITY",
            "UNITCOMMAND_NAME_UNIT",
        ):
            assert f"{denied} = true" in lua
        # Generic execution paths and repo-verified quirks
        assert "UnitManager.RequestCommand" in lua
        assert "UnitManager.RequestOperation" in lua
        assert "local params = {{}}" in lua
        assert "PARAM_X0" in lua
        assert "UnitCommandResults.PROMOTIONS" in lua

    def test_corps_partner_enumeration_present(self):
        """units.lua enumerates FORM_CORPS/FORM_ARMY partners through
        GetCommandTargets — the same call the UI's targeting overlay uses
        (WorldInput.lua) — since CanStartCommand-results UNITS is only
        filled for ENTER_FORMATION."""
        lua = lq.build_units_query()
        assert "UnitManager.GetCommandTargets" in lua
        assert "UnitCommandTypes.FORM_CORPS" in lua
        assert "UnitCommandTypes.FORM_ARMY" in lua

    def test_own_tile_ops_carry_plot_params(self):
        """Own-tile operations pass the unit's plot in the strict check /
        request — the paramless check passed a builder on a featureless
        city center (live-verified T85)."""
        for lua in (
            lq.build_units_query(),
            lq.build_unit_action(1, "UNITOPERATION_REMOVE_FEATURE"),
        ):
            assert "OWN_TILE_OPS" in lua
            for op in (
                "UNITOPERATION_REMOVE_FEATURE",
                "UNITOPERATION_REMOVE_IMPROVEMENT",
                "UNITOPERATION_REPAIR",
                "UNITOPERATION_BUILD_ROUTE",
                "UNITOPERATION_SPREAD_RELIGION",
            ):
                assert f"{op} = true" in lua

    def test_reason_extraction_is_kind_split(self):
        """Failure reasons come from the FAILURE_REASONS array for both
        kinds; the nested sub-table scan is commands-only — operation
        results nest effect DESCRIPTIONS there (live-verified T85:
        BUILD_IMPROVEMENT surfaced 'Provides 0.5 Housing')."""
        state_lua = lq.build_units_query()
        assert "strictReasons(tRes, true)" in state_lua  # commands
        assert "strictReasons(tRes, false)" in state_lua  # operations
        assert "strictReasons(tRes2, true)" in state_lua
        assert "strictReasons(tRes2, false)" in state_lua
        exec_lua = lq.build_unit_action(1, "UNITCOMMAND_GIFT")
        assert "collectReasons(results, reasons, isCommand)" in exec_lua

    def test_build_improvement_requires_improvement_param(self):
        """Bare BUILD_IMPROVEMENT (no improvement=) is rejected loudly —
        the engine would silently no-op a paramless request."""
        lua = lq.build_unit_action(1, "UNITOPERATION_BUILD_IMPROVEMENT")
        assert "ERR:MISSING_PARAM" in lua
        # ...and the properly-parametrized call doesn't trip the guard
        ok_lua = lq.build_unit_action(
            1, "UNITOPERATION_BUILD_IMPROVEMENT", improvement="IMPROVEMENT_MINE"
        )
        assert 'GameInfo.Improvements["IMPROVEMENT_MINE"]' in ok_lua


class TestBuildAttackUnit:
    """attack_unit.lua ports the target-validity rules from the units.lua
    listing (checked against the game's own UI source). Tag checks pin the
    substitution; content checks pin the corrected rules — the old inline
    builder required war for EVERY attack (wrongly blocking theological
    combat, which needs none) and picked the enemy by Combat>0 instead of by
    occupancy class. No Lua runtime here — live behavior is verified
    in-game."""

    def test_substitution(self):
        lua = lq.build_attack_unit(7, 12, 4)
        assert "UnitManager.GetUnit(me, 7)" in lua
        assert "local tx, ty = 12, 4" in lua
        for tag in (
            "__UNIT_ID__",
            "__TARGET_X__",
            "__TARGET_Y__",
            "__MCP_SENTINEL_TAG__",
            "__LUA_OCCUPANCY_CLASS__",
            "__LUA_ATTACK_RULES__",
        ):
            assert tag not in lua

    def test_listing_and_command_share_one_definition_of_the_rules(self):
        """units.lua (what is listed) and attack_unit.lua (what can be
        attacked) get the same attack_rules.lua snippet, and neither keeps a
        copy of the tile classification or of the simulation call."""
        from civ_mcp.lua._helpers import lua_attack_rules, load_lua_template

        rules = lua_attack_rules()
        for fn in (
            "occupancyClass",
            "attackProfile",
            "classifyAttackTile",
            "simulateAttack",
            "attackTargetToken",
        ):
            assert f"local function {fn}(" in rules
        for lua in (
            lq.build_units_query(),
            lq.build_attack_unit(7, 12, 4),
            lq.build_combat_estimate_query(7, 12, 4),
        ):
            assert rules in lua
            assert lua.count("Units.GetUnitsInPlotLayerID(") == 1
            assert lua.count("CityManager.GetDistrictAt(") == 1
            assert lua.count("CombatManager.SimulateAttackInto(") == 1
        for template in ("units.lua", "attack_unit.lua", "combat_estimate.lua"):
            text = load_lua_template(template)
            assert "GetUnitsInPlotLayerID" not in text
            assert "SimulateAttackInto(" not in text
        assert "classifyAttackTile(id, tx, ty, aIsReligious)" in lq.build_units_query()
        assert "classifyAttackTile(me, tx, ty, aIsReligious)" in lq.build_attack_unit(7, 12, 4)
        # The listing and the estimate tool build a target's line with the
        # same function, so they give the same estimate for the same target
        assert "attackTargetToken(u, prof, tile, tx, ty)" in lq.build_units_query()
        assert "attackTargetToken(unit, prof, tile, tx, ty)" in (
            lq.build_combat_estimate_query(7, 12, 4)
        )

    def test_only_tiles_and_units_in_view_are_targets(self):
        """A tile in the fog, or a unit the player cannot see (a stealth
        unit), is no target - for the listing and the command alike."""
        from civ_mcp.lua._helpers import lua_attack_rules

        rules = lua_attack_rules()
        assert "if not vis:IsVisible(plot:GetIndex()) then return t end" in rules
        assert "if otherOwner ~= me and vis:IsUnitVisible(other) then" in rules
        # The district read comes after the tile visibility check
        assert rules.index("vis:IsVisible(plot:GetIndex())") < rules.index(
            "CityManager.GetDistrictAt(tx, ty)"
        )
        lua = lq.build_attack_unit(7, 12, 4)
        assert "if not tile.visible then" in lua
        assert "ERR:NOT_VISIBLE" in lua
        # Refused before any operation is requested
        assert lua.index("ERR:NOT_VISIBLE") < lua.index("UnitManager.RequestOperation")

    def test_siege_units_fire_by_the_ui_rule(self):
        """Siege units have Bombard and no RangedCombat in GameInfo.Units, so
        a RangedCombat test treated a Catapult as a melee unit. The rules
        read the live ranged and bombard strength, and simulate with BOMBARD
        when it is the higher one (UnitPanel.lua GetCombatResults)."""
        from civ_mcp.lua._helpers import lua_attack_rules

        rules = lua_attack_rules()
        assert 'live("GetRangedCombat", entry and entry.RangedCombat)' in rules
        assert 'live("GetBombardCombat", entry and entry.Bombard)' in rules
        assert "p.firesRanged = (p.rs > 0 or p.bs > 0) and not p.isReligious" in rules
        assert "if p.bs > p.rs then p.combatType = CombatTypes.BOMBARD end" in rules
        assert "SimulateAttackInto(unit:GetComponentID(), profile.combatType, tx, ty)" in rules

    def test_bombard_strength_is_shown_in_place_of_ranged_strength(self):
        """A siege unit fires with its bombard strength: the units reply
        carries it in a trailing column and the Units section shows it where
        a ranged unit shows RS. The Foreign Units section does the same."""
        assert '.. unitOperation(uid) .. "|" .. bombard)' in lq.build_units_query()
        fields = ["0"] * 26
        fields[0:6] = ["9", "Catapult", "UNIT_CATAPULT", "3,4", "2/2", "100/100"]
        fields[6], fields[7], fields[22], fields[25] = "25", "0", "2", "35"
        for i in (9, 10, 12, 14, 15, 16, 17, 19, 20, 21, 23, 24):
            fields[i] = ""
        (catapult,) = lq.parse_units_response(["|".join(fields)])
        assert (catapult.ranged_strength, catapult.bombard_strength) == (0, 35)
        text = narrate_units([catapult])
        assert "CS:25 bombard:35 range:2" in text
        assert "RS:" not in text
        # A reply without the column (an archer line of 25 fields) has none
        (archer,) = lq.parse_units_response(["|".join(fields[:25])])
        assert archer.bombard_strength == 0
        foreign = lq.build_foreign_units_query()
        assert "local bs = info and info.Bombard or 0" in foreign
        assert 'fireLabel = " bombard:"' in foreign

    def test_melee_attacks_follow_land_and_sea_rules(self):
        """CanStartOperation(MOVE_TO) is true for a melee ship against a unit
        on land, and the engine then drops the order (reported by agents: the
        target was listed and attack_unit said "Combat could not resolve").
        The shared rules refuse it for the listing, the command and the
        estimate: a ship attacks onto land only against a city center, a land
        unit never attacks onto water, and a unit target must pass the
        engine's CanAttackTarget (the test of the UI's combat preview)."""
        from civ_mcp.lua._helpers import lua_attack_rules

        rules = lua_attack_rules()
        assert "local function moveAttackDomainBlock(profile, tile, tx, ty)" in rules
        assert "local function moveAttackBlock(unit, profile, tile, tx, ty, sim)" in rules
        assert 'if domain == "DOMAIN_SEA" and not isWater then' in rules
        assert "if tile.district.cityCenter then return nil end" in rules
        assert "cityCenter = dInfo.CityCenter == true," in rules
        # A religious attacker is left to the engine, and so is a capture
        assert (
            'if domain == "DOMAIN_LAND" and isWater and not profile.isReligious'
            " and tile.kind ~= nil then"
        ) in rules
        assert (
            "CombatManager.CanAttackTarget(unit:GetComponentID(),"
            " tile.target.unit:GetComponentID(), sim.combatType)"
        ) in rules
        # A unit that fires goes through RANGE_ATTACK and is not affected
        assert (
            "    if not profile.firesRanged then\n"
            "        local blockCode, blockMsg = moveAttackBlock(unit, profile, tile, tx, ty, sim)\n"
            "        if blockCode ~= nil then return nil, blockCode, blockMsg end\n"
        ) in rules
        # The listing: no capture by a ship on land either
        assert "and moveAttackDomainBlock(prof, tile, tx, ty) == nil then" in (
            lq.build_units_query()
        )
        # The command refuses before it orders the attack-move
        lua = lq.build_attack_unit(7, 12, 4)
        block = lua.index("moveAttackBlock(unit, prof, tile, tx, ty, sim)")
        assert 'print("ERR:" .. blockCode .. "|" .. blockMsg)' in lua
        assert block < lua.index(
            "UnitManager.RequestOperation(unit, UnitOperationTypes.MOVE_TO, params)"
        )
        # ... and after the ranged branch, which it must not touch
        assert block > lua.index(
            "UnitManager.RequestOperation(unit, UnitOperationTypes.RANGE_ATTACK, params)"
        )
        # The estimate gives the reason in place of numbers
        est = lq.build_combat_estimate_query(7, 12, 4)
        assert "local tok, blockCode, blockMsg = attackTargetToken(unit, prof, tile, tx, ty)" in est
        assert "if tok == nil and blockCode ~= nil then" in est

    def test_hostility_rule_allows_theological_combat_without_war(self):
        lua = lq.build_attack_unit(7, 12, 4)
        # Hostility = barbarian/free-city owner, OR at war, OR religious
        # attacker vs religious target (theological combat needs no war)
        assert "otherOwner >= 62" in lua
        assert "or (aIsReligious and oClass == \"RELIGIOUS\")" in lua
        # The old unconditional war gate is gone
        assert "enemyOwner ~= 63" not in lua

    def test_target_scan_reads_every_map_layer(self):
        """Map.GetUnitsAt only returns the default map layer and misses
        religious units and traders (live-verified T53: a foreign Apostle
        next to ours was never listed and could not be attacked). The
        listing, the attack and its outcome poll read every layer."""
        scan = "Units.GetUnitsInPlotLayerID(tx, ty, MapLayers.ANY)"
        for lua in (
            lq.build_attack_unit(7, 12, 4),
            lq.build_units_query(),
            lq.build_attack_outcome_query(7, 12, 4),
        ):
            assert scan in lua
            assert ":Units() do" not in lua
        # A trader shows up on the all-layer scan but is not a capture target
        assert "ERR:TRADER_TARGET" in lq.build_attack_unit(7, 12, 4)
        assert "oInfo.MakeTradeRoute" in lq.build_units_query()

    def test_move_sees_religious_units_and_refuses_accidental_combat(self):
        """move_unit always carries the ATTACK modifier, so a religious unit
        moved onto a foreign religious unit's tile would start theological
        combat. The move scan reads every layer, refuses that case and skips
        traders, which block nobody."""
        lua = lq.build_move_unit(7, 12, 4)
        assert "Units.GetUnitsInPlotLayerID(targetX, targetY, MapLayers.ANY)" in lua
        assert ":Units() do" not in lua
        assert 'return nil, "RELIGIOUS_UNIT_ON_TILE|' in lua
        assert "if info and info.MakeTradeRoute then" in lua
        # The refusal comes before any operation is requested
        assert lua.index("RELIGIOUS_UNIT_ON_TILE|") < lua.index(
            "UnitManager.RequestOperation"
        )

    def test_tile_classification_by_occupancy_class(self):
        lua = lq.build_attack_unit(7, 12, 4)
        assert 'occupancyClass(entry) == "RELIGIOUS"' in lua
        assert '"FORMATION_CLASS_CIVILIAN"' in lua
        # Military units cannot attack religious units (and vice versa)
        assert "ERR:RELIGIOUS_TARGET" in lua
        assert "ERR:WRONG_ATTACKER_TYPE" in lua
        # Unescorted civilians are captured by moving onto the tile
        assert "isCapture" in lua
        assert "ERR:CAPTURE_NOT_POSSIBLE" in lua

    def test_operation_routing_matches_ui(self):
        lua = lq.build_attack_unit(7, 12, 4)
        assert 'entry.Domain == "DOMAIN_AIR"' in lua  # AIR_ATTACK routing
        assert "UnitOperationTypes.AIR_ATTACK" in lua
        assert "UnitOperationTypes.RANGE_ATTACK" in lua
        # MOVE_TO attack-move for melee/capture/theological (UI parity)
        assert "MOVE_IGNORE_UNEXPLORED_DESTINATION" in lua
        # Engine authority in every branch
        assert lua.count("CanStartOperation") >= 3

    def test_ranged_attacks_apply_at_any_distance(self):
        """Ranged units ranged-attack even when adjacent (the UI's
        RequestMoveOperation tries RANGE_ATTACK first with no distance
        branch) — both the executor and the units.lua listing gate on
        capability, not distance."""
        exec_lua = lq.build_attack_unit(7, 12, 4)
        assert "not isCapture and not isTheological and firesRanged then" in exec_lua
        state_lua = lq.build_units_query()
        assert "if firesRanged and hasTarget then" in state_lua
        for lua in (exec_lua, state_lua):
            assert "firesRanged and d > 1" not in lua
            assert "firesRanged and dist > 1" not in lua
        # Only MELEE kills capture an escorted civilian — a firing
        # attacker's interaction is always RANGED/BOMBARD, which never captures
        assert "profile.cs > 0 and not profile.firesRanged then" in state_lua

    def test_single_request_no_restrike(self):
        """Whether a strike landed is settled by the GameCore poll, never by
        re-requesting the operation — a two-attacks-per-turn promotion would
        double-strike. Exactly one RequestOperation per attack path."""
        lua = lq.build_attack_unit(7, 12, 4)
        assert lua.count("UnitManager.RequestOperation") == 3

    def test_no_position_check_after_attack_move(self):
        """The unit's position is stale in InGame right after the attack-move
        order (live-observed), so the attack Lua must not judge "stopped
        short" itself — the GameCore outcome query reports the attacker's
        real position and distance instead."""
        lua = lq.build_attack_unit(7, 12, 4)
        assert "ERR:STOPPED_SHORT" not in lua
        assert "newDist" not in lua
        outcome = lq.build_attack_outcome_query(7, 12, 4)
        assert "Map.GetPlotDistance(ax, ay, tx, ty)" in outcome

    def test_defensible_district_is_combat_target(self):
        """A hostile defensible district (GameInfo HitPoints > 0 - city
        center, encampment) IS the combat target: garrisoned units are not
        separately targetable and take no damage while its defenses stand.
        The outcome query reports its walls and its own HP, and whether it
        is ours after a city capture; the capture of a civilian is verified
        by a separate ownership-only query."""
        lua = lq.build_attack_unit(7, 12, 4)
        assert "(dInfo.HitPoints or 0) <= 0" in lua
        assert "DISTRICT_OUTER" in lua
        assert "DISTRICT_GARRISON" in lua
        # The rules pick the district before any unit on the tile
        assert lua.index("if t.district ~= nil then") < lua.index(
            "elseif t.def ~= nil and not aIsReligious then"
        )
        assert 'if tile.kind == "district" then' in lua
        outcome = lq.build_attack_outcome_query(7, 12, 4)
        assert "dOwner == me)" in outcome
        assert "DISTRICT_OUTER" in outcome
        assert "DISTRICT_GARRISON" in outcome
        assert "OURS|" not in outcome  # ownership check lives elsewhere
        cap = lq.build_capture_outcome_query(12, 4)
        assert 'print("OURS|"' in cap

    def test_units_listing_includes_districts_and_lone_support(self):
        """The attack listing in the game state follows attack_unit.lua: a
        hostile defensible district in scan range is a target (with or
        without units on its tile), and a support unit is a target only
        when no military defender shares its tile."""
        lua = lq.build_units_query()
        assert "~kind:district~max:" in lua
        assert "CityManager.GetDistrictAt(tx, ty)" in lua
        assert "(dInfo.HitPoints or 0) <= 0" in lua
        assert 'oClass == "FORMATION_CLASS_SUPPORT"' in lua
        assert "elseif t.sup ~= nil and not aIsReligious then" in lua

    def test_outcome_tags_for_post_combat_poll(self):
        lua = lq.build_attack_unit(7, 12, 4)
        # game_state.attack_unit polls GameCore for these outcome prefixes
        for tag in (
            "MELEE_ATTACK",
            "RANGE_ATTACK",
            "AIR_ATTACK",
            "THEOLOGICAL_ATTACK",
        ):
            assert f"OK:{tag}|" in lua
        # CAPTURE is a move, not damage — no poll, but reported
        assert "OK:CAPTURE|" in lua
        # DISPLACE: a civilian that retreats instead of being captured
        assert "OK:DISPLACE|" in lua
        assert "CanRetreatWhenCaptured" in lua
        # Every kind of attack names the target whose HP is compared
        assert lua.count(".. classNote)") == 4
        for name in ("DISTRICT", "MILITARY", "RELIGIOUS", "SUPPORT"):
            assert f'= "{name}"' in lua


class _StubConnection:
    def __init__(self, lines, read_lines=None):
        self._lines = lines
        # The GameCore poll (execute_read) often reports different state
        # than the InGame write; default to the same lines for simplicity.
        self._read_lines = read_lines if read_lines is not None else lines
        self.lua_sent = None

    async def execute_write(self, lua):
        self.lua_sent = lua
        return self._lines

    async def execute_read(self, lua):
        return self._read_lines


class _QueuedConnection:
    """One reply per execute_write and per execute_read (the last one of each
    repeats); records the Lua sent. An exception in a queue is raised."""

    def __init__(self, writes, reads):
        self._writes = list(writes)
        self._reads = list(reads)
        self.sent = []
        self.read = []

    @staticmethod
    def _reply(queue, count):
        reply = queue[min(count, len(queue)) - 1]
        if isinstance(reply, Exception):
            raise reply
        return reply

    async def execute_write(self, lua):
        self.sent.append(lua)
        return self._reply(self._writes, len(self.sent))

    async def execute_read(self, lua):
        self.read.append(lua)
        return self._reply(self._reads, len(self.read))


class TestGameStateUnitAction:
    def test_ok_passthrough(self):
        conn = _StubConnection(["OK:ACTION|UNITCOMMAND_GIFT done"])
        gs = GameState.__new__(GameState)
        gs.conn = conn
        result = asyncio.run(gs.unit_action(7, "UNITCOMMAND_GIFT"))
        assert result == "ACTION|UNITCOMMAND_GIFT done"
        assert "UNITCOMMAND_GIFT" in conn.lua_sent

    def test_err_passthrough(self):
        conn = _StubConnection(["ERR:CANNOT_START|UNITCOMMAND_GIFT cannot be started now|Not in foreign territory"])
        gs = GameState.__new__(GameState)
        gs.conn = conn
        result = asyncio.run(gs.unit_action(7, "UNITCOMMAND_GIFT"))
        assert result.startswith("Error: CANNOT_START")
        assert "Not in foreign territory" in result

    def test_lua_contains_params(self):
        conn = _StubConnection(["OK:ACTION|x"])
        gs = GameState.__new__(GameState)
        gs.conn = conn
        asyncio.run(
            gs.unit_action(
                5,
                "UNITCOMMAND_FORM_CORPS",
                target_unit_id=11,
            )
        )
        assert "UnitManager.GetUnit(me, 5)" in conn.lua_sent
        assert "UnitManager.GetUnit(me, 11)" in conn.lua_sent


class TestSkipRemainingUnits:
    def test_template_keeps_queued_moves_and_uses_ingame_ops(self):
        lua = lq.build_skip_remaining_units()
        assert "__MCP_SENTINEL_TAG__" not in lua
        assert "unit:IsReadyToMove()" in lua
        assert "UNITOPERATION_SKIP_TURN" in lua
        # The GameCore-only FinishMoves path is gone
        assert "FinishMoves" not in lua

    def test_single_ingame_call_and_warnings_logged(self, caplog):
        conn = _StubConnection(
            [
                "WARN:operation failed for unit 4: boom",
                "OK:1 fortified, 0 healing, 2 skipped; could not skip (id): 4",
                "---END---",
            ],
            read_lines=[],
        )
        gs = GameState.__new__(GameState)
        gs.conn = conn
        with caplog.at_level("WARNING"):
            result = asyncio.run(gs.skip_remaining_units())
        assert result == "1 fortified, 0 healing, 2 skipped; could not skip (id): 4"
        assert "UNITOPERATION_SKIP_TURN" in conn.lua_sent
        assert "operation failed for unit 4" in caplog.text


class TestGameStateAttackUnit:
    """The GameCore poll settles the outcomes the Lua layer cannot prove:
    damage (any attack changes at least one combatant's HP or the district
    defense HP), city capture (the district is ours), and civilian capture by
    ownership change (OURS| from the dedicated capture query).

    The first GameCore read gives the state before the attack, the ones after
    the order are compared with it."""

    @pytest.fixture(autouse=True)
    def _no_sleep(self, monkeypatch):
        import civ_mcp.game_state as game_state

        async def no_sleep(_):
            return None

        monkeypatch.setattr(game_state.asyncio, "sleep", no_sleep)

    @staticmethod
    def _state(att_hp=100, enemy_hp=88, pos=(7, 6), dist=1, enemy_id=5, extra=()):
        """A combat state reply; None as an HP leaves that side out."""
        lines = [
            "ATTACKER|none"
            if att_hp is None
            else f"ATTACKER|{att_hp}|100|{pos[0]}|{pos[1]}|{dist}"
        ]
        if enemy_hp is not None:
            lines.append(
                f"TARGET|MILITARY|UNIT_MAN_AT_ARMS|0|{enemy_id}|{enemy_hp}|100|0|0|0"
            )
        return [*lines, *extra, "---END---"]

    @staticmethod
    def _city(gar, walls, wall_max=100, mine=0, owner=0):
        """A combat state reply for a city center with a unit in it."""
        return [
            "ATTACKER|100|100|7|6|1",
            f"TARGET|DISTRICT|DISTRICT_CITY_CENTER|{owner}|-1|{gar}|200|{walls}|{wall_max}|{mine}",
            "TARGET|MILITARY|UNIT_ARCHER|0|9|100|100|0|0|0",
            "---END---",
        ]

    _MELEE_OK = [
        "OK:MELEE_ATTACK|target:UNIT_MAN_AT_ARMS at (7,7)|CS:40|target_class:MILITARY",
        "---END---",
    ]
    _RANGE_CITY_OK = [
        "OK:RANGE_ATTACK|target:DISTRICT_CITY_CENTER at (7,7)|range:2 dist:1|target_class:DISTRICT",
        "---END---",
    ]

    def _attack(self, writes, *reads):
        conn = _QueuedConnection(writes, reads)
        gs = GameState.__new__(GameState)
        gs.conn = conn
        return asyncio.run(gs.attack_unit(1638400, 7, 7)), conn

    def test_capture_verified_by_ownership(self):
        result, _ = self._attack(
            [["OK:CAPTURE|unit:UNIT_SETTLER at (7,7)", "---END---"]],
            self._state(enemy_hp=None),
            ["OURS|UNIT_WARRIOR", "OURS|UNIT_SETTLER", "---END---"],
        )
        assert result.startswith("CAPTURE|unit:UNIT_SETTLER")
        assert "captured — the unit is yours" in result

    def test_capture_failure_reported_by_ownership(self):
        # No OURS|UNIT_SETTLER at the tile — the order silently no-opped
        result, _ = self._attack(
            [["OK:CAPTURE|unit:UNIT_SETTLER at (7,7)"], ["PENDING|none"]],
            self._state(enemy_hp=None),
            ["---END---"],
        )
        assert "capture did NOT complete" in result
        assert "UNIT_SETTLER" in result

    def test_displace_verified_by_position(self):
        # A great person is not captured: no ownership change, the attacker
        # standing on the tile is the proof.
        result, _ = self._attack(
            [["OK:DISPLACE|unit:UNIT_GREAT_GENERAL at (7,7)", "---END---"]],
            self._state(enemy_hp=None),
            ["POS|7|7", "---END---"],
        )
        assert result.startswith("DISPLACE|unit:UNIT_GREAT_GENERAL")
        assert "was not captured" in result
        assert "retreated to its owner's nearest city" in result
        assert "holds (7,7)" in result
        assert "did NOT complete" not in result

    def test_displace_failure_reported_by_position(self):
        result, _ = self._attack(
            [["OK:DISPLACE|unit:UNIT_GREAT_GENERAL at (7,7)"], ["PENDING|none"]],
            self._state(enemy_hp=None),
            ["POS|7|6", "---END---"],
        )
        assert "did NOT complete" in result
        assert "is at (7,6)" in result

    def test_charge_stopped_short_reports_real_position(self):
        # No damage and the attacker is still 2 tiles out in GameCore -> the
        # charge ran out of movement; the real position is reported
        result, _ = self._attack(
            [self._MELEE_OK],
            self._state(pos=(7, 4), dist=3),
            self._state(pos=(7, 5), dist=2),
        )
        assert "attack did NOT land" in result
        assert "stopped at (7,5), 2 tiles from the target at (7,7)" in result
        assert "order stays queued" in result
        assert "could not resolve" not in result

    def test_adjacent_no_damage_is_not_stopped_short(self):
        # Adjacent (dist 1) but nothing landed -> generic unresolved message
        result, _ = self._attack(
            [self._MELEE_OK, ["PENDING|none"]], self._state()
        )
        assert "Combat could not resolve" in result
        assert "attack did NOT land" not in result
        # No guess at the cause: the unit is next to its target
        assert "insufficient movement" not in result
        assert "Your unit is at (7,6), 1 tile(s) from the target." in result

    # --- Attacks after another attack in the same batch -------------------

    def test_before_state_is_read_from_gamecore_ahead_of_the_order(self):
        """InGame shows a combat's result a moment late, so its HP must not
        be the "before": the attack Lua prints none, and tells the script
        which targets still exist."""
        _, conn = self._attack(
            [self._MELEE_OK], self._state(enemy_hp=42), self._state(enemy_hp=5)
        )
        assert len(conn.read) == 2
        assert "local attackerId = 1638400" in conn.read[0]
        assert 'targetGoneError({["0:5"]=true}, simName' in conn.sent[0]
        for lua in (conn.sent[0], lq.build_city_attack(3, 7, 7)):
            assert "pre_hp:" not in lua
            assert "your HP:" not in lua

    def test_refused_second_attack_is_not_reported_as_landed(self):
        """The target was hit by the attack before this one: 88 HP in
        GameCore, still 100 in InGame. This attack is refused for movement,
        and must be cancelled instead of passing for a hit."""
        result, conn = self._attack(
            [self._MELEE_OK, ["PENDING|7,6|1|2|2|0"], ["PENDING|none"]],
            self._state(att_hp=80, enemy_hp=88),
        )
        assert "the attack did NOT happen" in result
        assert "order was cancelled" in result
        assert "enemy HP" not in result
        assert len(conn.sent) == 3

    def test_second_attack_waits_for_its_own_damage(self):
        # The damage of this attack lands on the third poll
        result, conn = self._attack(
            [self._MELEE_OK],
            self._state(enemy_hp=60),
            self._state(enemy_hp=60),
            self._state(enemy_hp=60),
            self._state(att_hp=90, enemy_hp=25),
        )
        assert "enemy HP: 60 -> 25/100 | your HP: 100 -> 90" in result
        assert len(conn.read) == 4

    def test_target_already_gone_is_refused_by_the_lua(self):
        """A target killed a moment ago can still be seen in InGame. The
        check comes before every order."""
        for lua, order in (
            (lq.build_attack_unit(7, 12, 4, ["0:5"]), "UnitManager.RequestOperation"),
            (
                lq.build_city_attack(3, 12, 4, present_targets=["0:5"]),
                "CityManager.RequestCommand(",
            ),
        ):
            assert "ERR:TARGET_GONE|" in lua
            assert lua.index('targetGoneError({["0:5"]=true}') < lua.index(order)
        # Nothing there: every target InGame still shows is refused
        assert "targetGoneError({}, " in lq.build_attack_unit(7, 12, 4)

        result, conn = self._attack(
            [["ERR:TARGET_GONE|UNIT_WARRIOR is no longer at (7,7)"]],
            self._state(enemy_hp=None),
        )
        assert result.startswith("Error: TARGET_GONE")
        assert len(conn.sent) == 1 and len(conn.read) == 1

    @pytest.mark.parametrize(
        "bad", [RuntimeError("tuner gone"), ["ERR:DISTRICT_LOOKUP|boom"], []]
    )
    def test_nothing_is_ordered_when_the_state_before_is_unreadable(self, bad, caplog):
        result, conn = self._attack([self._MELEE_OK], bad)
        assert result.startswith("Error: COMBAT_STATE_UNREADABLE")
        assert conn.sent == []
        assert "combat state read failed" in caplog.text

    def test_unreadable_outcome_is_not_called_a_failed_attack(self, caplog):
        result, conn = self._attack(
            [self._MELEE_OK], self._state(), RuntimeError("tuner gone")
        )
        assert "outcome could not be read" in result
        assert "could not resolve" not in result
        # The order may have gone through, so it is not cancelled
        assert len(conn.sent) == 1
        assert "tuner gone" in caplog.text

    # --- Orders the unit could not carry out ------------------------------

    def test_not_enough_movement_is_named_and_cancelled(self):
        # Live case T126: 1 move left next to a unit on a forest tile
        result, conn = self._attack(
            [self._MELEE_OK, ["PENDING|7,6|1|2|2|0"], ["PENDING|none"]],
            self._state(),
        )
        assert "not enough movement" in result
        assert "at (7,6) with 1 of 2 movement points left" in result
        assert "terrain costs 2." in result
        assert "river" not in result
        assert "order was cancelled" in result
        assert "could not resolve" not in result
        # The attack, the cancel and its verification
        assert len(conn.sent) == 3

    def test_river_crossing_does_not_state_a_misleading_cost(self):
        result, _ = self._attack(
            [self._MELEE_OK, ["PENDING|7,6|2|3|1|1"], ["PENDING|none"]],
            self._state(),
        )
        assert "terrain costs 1, and crossing the river to it costs extra" in result

    def test_cost_that_explains_nothing_is_left_out(self):
        result, _ = self._attack(
            [self._MELEE_OK, ["PENDING|7,6|1.5|3|1|0"], ["PENDING|none"]],
            self._state(),
        )
        assert "with 1.5 of 3 movement points left" in result
        assert "terrain costs" not in result

    def test_pending_at_full_movement_does_not_blame_movement(self):
        result, _ = self._attack(
            [self._MELEE_OK, ["PENDING|7,6|2|2|3|0"], ["PENDING|none"]],
            self._state(),
        )
        assert "not enough movement" not in result
        assert "unknown reason" in result
        assert "order was cancelled" in result

    def test_unconfirmed_cancel_is_reported(self, caplog):
        result, _ = self._attack(
            [self._MELEE_OK, ["PENDING|7,6|1|2|2|0"]],
            self._state(),
        )
        assert "order was cancelled" not in result
        assert "could not be confirmed as cancelled" in result
        assert "not confirmed cancelled" in caplog.text

    def test_no_pending_order_keeps_the_generic_message(self):
        result, _ = self._attack(
            [self._MELEE_OK, ["PENDING|none"]], self._state()
        )
        assert "Combat could not resolve" in result
        assert "not enough movement" not in result

    def test_unreadable_pending_order_is_logged(self, caplog):
        result, _ = self._attack(
            [self._MELEE_OK, ["ERR:PENDING_ATTACK_FAILED|boom"]],
            self._state(),
        )
        assert "Combat could not resolve" in result
        assert "boom" in caplog.text

    def test_landed_attack_never_touches_the_order(self):
        _, conn = self._attack(
            [self._MELEE_OK], self._state(), self._state(att_hp=50, enemy_hp=70)
        )
        assert len(conn.sent) == 1

    def test_charge_stopped_short_keeps_its_order(self):
        result, conn = self._attack(
            [self._MELEE_OK],
            self._state(pos=(7, 4), dist=3),
            self._state(pos=(7, 5), dist=2),
        )
        assert "order stays queued" in result
        assert len(conn.sent) == 1

    @pytest.mark.parametrize("kind", ["CAPTURE", "DISPLACE"])
    def test_civilian_move_without_enough_movement(self, kind):
        result, _ = self._attack(
            [
                [f"OK:{kind}|unit:UNIT_SETTLER at (7,7)"],
                ["PENDING|7,6|1|2|2|0"],
                ["PENDING|none"],
            ],
            self._state(enemy_hp=None),
            ["POS|7|6"] if kind == "DISPLACE" else [],
        )
        assert "not enough movement" in result
        assert "did NOT complete" not in result

    def test_pending_attack_template_is_filled(self):
        lua = lq.build_pending_attack_cancel(1638400, 7, 7)
        for tag in ("__UNIT_ID__", "__TARGET_X__", "__TARGET_Y__", "__MCP_"):
            assert tag not in lua
        assert "UnitCommandTypes.CANCEL" in lua
        assert lua.rstrip().endswith('print("---END---")')

    # --- What an attack that landed reports -------------------------------

    def test_city_capture_reported(self):
        result, _ = self._attack(
            [
                [
                    "OK:MELEE_ATTACK|target:DISTRICT_CITY_CENTER at (7,7)|CS:30|target_class:DISTRICT"
                ]
            ],
            self._city(1, 0),
            self._city(100, 0, mine=1, owner=1),
        )
        assert "city CAPTURED" in result
        assert "enemy HP" not in result

    def test_wall_damage_resolves(self):
        result, _ = self._attack(
            [self._RANGE_CITY_OK], self._city(200, 100), self._city(200, 82)
        )
        assert "enemy HP: 200 -> 200/200 | enemy walls: 100 -> 82/100" in result
        assert "your HP: 100 -> 100" in result

    def test_city_damage_behind_fallen_walls_resolves(self):
        """With the walls at 0 only the city's own HP changes. Comparing the
        walls alone called this "Combat could not resolve"."""
        result, _ = self._attack(
            [self._RANGE_CITY_OK], self._city(200, 0), self._city(170, 0)
        )
        assert "enemy HP: 200 -> 170/200 | enemy walls: 0 -> 0/100" in result
        assert "could not resolve" not in result

    def test_city_without_walls_shows_no_walls(self):
        result, _ = self._attack(
            [self._RANGE_CITY_OK],
            self._city(200, 0, wall_max=0),
            self._city(170, 0, wall_max=0),
        )
        assert "enemy HP: 200 -> 170/200" in result
        assert "walls" not in result

    def test_melee_damage_resolves_normally(self):
        result, _ = self._attack(
            [self._MELEE_OK], self._state(), self._state(att_hp=86, enemy_hp=62)
        )
        assert "enemy HP: 88 -> 62/100" in result
        assert "your HP: 100 -> 86" in result
        assert "could not resolve" not in result

    def test_kill_leaves_a_civilian_behind(self):
        civilian = ["TARGET|CIVILIAN|UNIT_SETTLER|0|6|100|100|0|0|0"]
        result, _ = self._attack(
            [self._MELEE_OK],
            self._state(extra=civilian),
            self._state(enemy_hp=None, extra=civilian),
        )
        assert "enemy HP: 88 -> KILLED" in result

    def test_attacker_killed(self):
        result, _ = self._attack(
            [self._MELEE_OK],
            self._state(att_hp=10),
            self._state(att_hp=None, enemy_hp=80),
        )
        assert "enemy HP: 88 -> 80/100 | your HP: 10 -> KILLED" in result
