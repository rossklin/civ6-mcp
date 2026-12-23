"""Parsers and narration for the game-state info improvements:
faith per turn, religion beliefs, pantheon name, nearby resources,
own-unit id snapshots, the foreign units section and the tool hints."""

from __future__ import annotations

from civ_mcp import narrate as nr
from civ_mcp.lua.models import FullGameState
from civ_mcp.lua.notifications import BLOCKING_TOOL_MAP, NOTIFICATION_TOOL_MAP
from civ_mcp.lua.religion import (
    parse_religion_beliefs_response,
    parse_religion_status_response,
)
from civ_mcp.lua.units import build_foreign_units_query
from civ_mcp.narrate_unified import narrate_full_state


class TestReligionBeliefs:
    def test_pantheon_name_replaces_index(self):
        status = parse_religion_beliefs_response(
            [
                "STATUS|relCreated=-1|pantheon=7|faith=40",
                "PANTHEON|BELIEF_GOD_OF_THE_FORGE|God of the Forge",
            ]
        )
        text = nr.narrate_religion_founding_status(status)
        assert "Pantheon: God of the Forge (BELIEF_GOD_OF_THE_FORGE)" in text
        assert "index" not in text

    def test_own_beliefs_listed_when_founded(self):
        status = parse_religion_beliefs_response(
            [
                "MYRELIGION|RELIGION_HINDUISM|Hinduism",
                "STATUS|relCreated=3|pantheon=7|faith=40",
                "PANTHEON|BELIEF_GOD_OF_THE_FORGE|God of the Forge",
                "MYBELIEF|BELIEF_CLASS_FOLLOWER|BELIEF_WORK_ETHIC|Work Ethic|Production from adjacency",
            ]
        )
        text = nr.narrate_religion_founding_status(status)
        assert "[Follower] Work Ethic (BELIEF_WORK_ETHIC): Production from adjacency" in text

    def test_status_lists_founded_religions_ours_first(self):
        rs = parse_religion_status_response(
            [
                "RFOUNDED|3|Rome|Catholicism|0",
                "RBELIEF|3|BELIEF_CLASS_FOUNDER|BELIEF_TITHE|Tithe|Gold per follower",
                "RFOUNDED|1|Maya|Hinduism|1",
                "RBELIEF|1|BELIEF_CLASS_FOLLOWER|BELIEF_WORK_ETHIC|Work Ethic|Production",
            ]
        )
        assert [r.religion_name for r in rs.religions] == ["Hinduism", "Catholicism"]
        text = nr.narrate_religion_status(rs)
        assert "Hinduism (OURS)" in text
        assert "[Follower] Work Ethic: Production" in text
        assert "Catholicism (founded by Rome)" in text
        assert "[Founder] Tithe: Gold per follower" in text

    def test_tracker_lists_religion_with_no_majority(self):
        rs = parse_religion_status_response(
            [
                "RSUMMARY|Zoroastrianism|0|3",
                "RSUMMARY|Eastern Orthodoxy|1|3",
                "RFOUNDED|1|Sumeria|Zoroastrianism|1",
            ]
        )
        text = nr.narrate_religion_status(rs)
        assert "\n\nReligious Victory Tracker:" in text
        assert "Zoroastrianism: majority in 0/3 civilizations" in text
        assert text.index("Eastern Orthodoxy: majority") < text.index(
            "Zoroastrianism: majority"
        )

    def test_status_warning_is_shown(self):
        rs = parse_religion_status_response(["RWARN|founded religions lookup failed: x"])
        assert "WARNING: founded religions lookup failed: x" in nr.narrate_religion_status(rs)

class TestForeignUnitsQuery:
    def test_template_has_no_unreplaced_tags(self):
        lua = build_foreign_units_query()
        assert "__MCP_" not in lua
        assert '"---END---"' in lua


class TestUnitIdCheck:
    """Unit lookups must compare the id that came back: the engine resolves
    an id by its low bits, so a wrong id can return a different unit."""

    def test_helpers_check_the_returned_id(self):
        from civ_mcp.lua._helpers import _lua_get_unit, _lua_get_unit_gamecore

        for lua in (_lua_get_unit(7), _lua_get_unit_gamecore(7)):
            assert "unit:GetID() ~= 7" in lua
            assert "ERR:UNIT_NOT_FOUND|You have no unit with id 7" in lua

    def test_templates_check_the_returned_id(self):
        from civ_mcp.lua.units import (
            build_attack_unit,
            build_combat_estimate_query,
            build_move_unit,
            build_pathing_estimate_query,
            build_unit_action,
        )

        for lua in (
            build_move_unit(7, 1, 2),
            build_attack_unit(7, 1, 2),
            build_unit_action(7, "UNITOPERATION_FORTIFY"),
            build_pathing_estimate_query(7, 1, 2),
            build_combat_estimate_query(7, 1, 2),
        ):
            assert "unit:GetID() ~= 7" in lua
            assert "You have no unit with id 7" in lua
            assert "__" not in lua.replace("__civmcp", "")

    def test_pathing_estimate_ends_with_sentinel(self):
        from civ_mcp.lua.units import build_pathing_estimate_query

        assert build_pathing_estimate_query(7, 1, 2).rstrip().endswith('print("---END---")')


class TestCombatEstimate:
    """get_combat_estimate: the engine's combat preview for any visible tile.
    The numbers themselves are only checkable live."""

    EST = (
        "EST|UNIT_CATAPULT|12,11|100/100|3|Russia|{relation}|"
        "UNIT_SCOUT@15,11~hp:72~dd:46~da:0~r:1~class:RECON~as:21~ds:13"
        "~ma:-17 Less effective vs land units~md:+3 Ideal Terrain,-3 Damaged unit"
    )

    def test_query_simulates_the_given_tile_without_ordering_anything(self):
        from civ_mcp.lua.units import build_combat_estimate_query

        lua = build_combat_estimate_query(7, 12, 34)
        assert "local tx, ty = 12, 34" in lua
        assert "attackTargetToken(unit, prof, tile, tx, ty)" in lua
        # Nothing is ordered, and no "can it attack now" check is made
        assert "RequestOperation" not in lua
        assert "UnitManager.CanStartOperation(" not in lua
        assert lua.rstrip().endswith('print("---END---")')

    def test_query_only_answers_for_tiles_in_view_but_also_at_peace(self):
        from civ_mcp.lua.units import build_combat_estimate_query

        lua = build_combat_estimate_query(7, 12, 34)
        assert "if not tile.visible then" in lua
        assert "ERR:NOT_VISIBLE" in lua
        # includePeaceful: a target we are at peace with is estimated too
        assert "classifyAttackTile(me, tx, ty, prof.isReligious, true)" in lua
        assert "if isHostile or includePeaceful then" in lua
        assert "if not (dHostile or includePeaceful) then return end" in lua
        # ... while the listing and the attack command keep the war gate
        for other in (
            "classifyAttackTile(id, tx, ty, aIsReligious)",
            "classifyAttackTile(me, tx, ty, aIsReligious)",
        ):
            assert other + ", true" not in lua

    def test_reply_shows_the_units_section_line_for_the_target(self, caplog):
        from civ_mcp import narrate as nr
        from civ_mcp.lua.units import parse_combat_estimate

        with caplog.at_level("WARNING"):
            est = parse_combat_estimate(
                [
                    "MCP_TRACE|attack_rules|GetRange failed for unit 7: boom",
                    self.EST.format(relation="war"),
                ],
                7,
            )
        assert "GetRange failed for unit 7" in caplog.text
        assert (est.attacker_type, est.distance, est.relation) == ("UNIT_CATAPULT", 3, "war")
        assert (est.target.attacker_strength, est.target.defender_strength) == (21, 13)
        text = nr.narrate_combat_estimate(est)
        assert text.splitlines()[0] == (
            "Combat estimate for your UNIT_CATAPULT [id:7] at (12,11), HP 100/100, "
            "against (15,11) at distance 3:"
        )
        assert (
            "    >> ESTIMATE: UNIT_SCOUT at (15,11) HP:72 class:RECON — est ~46 dmg (ranged), "
            "strength 21 vs 13 (yours: -17 Less effective vs land units; "
            "target's: +3 Ideal Terrain, -3 Damaged unit)"
        ) in text
        assert "belongs to Russia." in text
        assert "declaration of war" not in text
        assert "CAN ATTACK" not in text

    def test_reply_says_when_the_attack_needs_a_war(self):
        from civ_mcp import narrate as nr
        from civ_mcp.lua.units import parse_combat_estimate

        est = parse_combat_estimate([self.EST.format(relation="at_peace")], 7)
        text = nr.narrate_combat_estimate(est)
        assert "belongs to Russia, which you are at peace with" in text
        assert "needs a declaration of war first" in text

    def test_reply_warns_when_the_attacker_would_die(self):
        from civ_mcp import narrate as nr
        from civ_mcp.lua.units import parse_combat_estimate

        line = "EST|UNIT_WARRIOR|5,3|17/100|1|Barbarians|war|UNIT_SWORDSMAN@4,3~hp:66~dd:13~da:70~r:0"
        text = nr.narrate_combat_estimate(parse_combat_estimate([line], 3))
        assert "est ~13 dmg, take ~70" in text
        assert "WARNING: the estimated damage would kill your unit." in text

    def test_refusals_and_bad_replies_are_reported(self):
        from civ_mcp import narrate as nr
        from civ_mcp.lua.units import parse_combat_estimate

        est = parse_combat_estimate(["ERR:NOT_VISIBLE|(1,2) is not in view."], 7)
        assert nr.narrate_combat_estimate(est) == "Error: NOT_VISIBLE|(1,2) is not in view."
        assert parse_combat_estimate([], 7).error.startswith("NO_REPLY")
        assert parse_combat_estimate(["EST|UNIT_X|oops"], 7).error.startswith("BAD_REPLY")


class TestAttackTargetLine:
    """The extra detail of a target's estimate, shared by the Units section
    and get_combat_estimate."""

    def test_walled_district_shows_wall_damage(self):
        from civ_mcp.lua.units import _parse_attack_target
        from civ_mcp.narrate import _format_attack_target

        t = _parse_attack_target(
            "DISTRICT_CITY_CENTER@15,16~hp:80~dd:12~da:30~r:0~kind:district~max:100"
            "~city:Tula~wd:25~as:20~ds:28~md:+2 from Districts"
        )
        assert t.wall_damage == 25
        assert _format_attack_target(t) == (
            "    >> CAN ATTACK: DISTRICT_CITY_CENTER of Tula at (15,16) HP:80/100 — est ~12 dmg, "
            "take ~30, ~25 to walls, strength 20 vs 28 (target's: +2 from Districts)"
        )

    def test_older_token_with_merged_modifiers_still_reads(self):
        from civ_mcp.lua.units import _parse_attack_target
        from civ_mcp.narrate import _format_attack_target

        t = _parse_attack_target("UNIT_WARRIOR@4,5~hp:80~dd:30~da:20~r:0~m:hills +3,fortified +6")
        assert t.modifiers == ["hills +3", "fortified +6"]
        assert (t.attacker_strength, t.wall_damage) == (None, None)
        assert _format_attack_target(t).endswith("take ~20 (hills +3, fortified +6)")


class TestSharedBeliefHelpers:
    def test_both_religion_queries_include_the_helpers(self):
        from civ_mcp.lua.religion import (
            build_religion_beliefs_query,
            build_religion_status_query,
        )

        for lua in (build_religion_beliefs_query(), build_religion_status_query()):
            assert "{BELIEF_HELPERS}" not in lua
            assert lua.count("local function mcpBeliefLines") == 1
            assert "mcpBeliefLines(rel)" in lua
        assert "mcpTakenBeliefs()" in build_religion_beliefs_query()


class TestCityStateOps:
    def test_op_template_is_filled(self):
        import pytest

        from civ_mcp.lua.governance import (
            build_city_state_op,
            build_city_state_status,
        )

        for op in ("KIND", "LEVY", "WAR", "PEACE"):
            lua = build_city_state_op(4, op)
            assert "local target = 4" in lua
            assert f'local op = "{op}"' in lua
            assert "__MCP_" not in lua
        assert "__MCP_" not in build_city_state_status(4)
        with pytest.raises(ValueError):
            build_city_state_op(4, "RAZE")

    def test_status_parse(self):
        from civ_mcp.lua.governance import parse_city_state_status

        state = parse_city_state_status(
            [
                "CSSTATE|0|0|15|124",
                "LEVIED|2293782|UNIT_ARCHER|16|10",
                "LEVIED|bad|UNIT_WARRIOR|1|2",
            ]
        )
        assert state.seen and not state.at_war
        assert (state.levy_counter, state.levy_limit, state.gold) == (0, 15, 124)
        assert state.levied_units == [(2293782, "UNIT_ARCHER", 16, 10)]

    def test_city_states_section_shows_levy_and_war(self):
        from civ_mcp.lua.governance import parse_city_states_response

        status = parse_city_states_response(
            [
                "TOKENS|0",
                "CS|3|Cardiff|Industrial|3|-1|None|0|1|0|76|-1",
                "CS|4|Nalanda|Scientific|4|1|Sumeria|0|0|1|45|-1",
                "CS|5|Geneva|Scientific|6|1|Sumeria|0|0|0|45|12|Your cities earn +15% Science while at peace.|Russia:3;an unmet civ:1",
                "CS|7|Lonely|Trade|1|-1|None|0|0|0|45|-1||",
                "CS|6|Old|Trade|1|-1|None|0",
            ]
        )
        text = nr.narrate_city_states(status)
        assert "Cardiff (Industrial) — 3 envoys [AT WAR with us] [player 3]" in text
        assert "[can levy military: 45 gold] [player 4]" in text
        assert "[military levied, 12 turns left] [player 5]" in text
        assert "Old (Trade) — 1 envoys [player 6]" in text
        assert (
            "    Suzerain bonus: Your cities earn +15% Science while at peace."
            in text
        )
        assert text.count("Suzerain bonus:") == 1
        assert "    Other civs' envoys: Russia 3, an unmet civ 1" in text
        assert "    Other civs' envoys: none" in text
        # Lines from an older query without the field say nothing about it.
        assert text.count("Other civs' envoys:") == 2
        assert "levy_military(city_state_player_id)" in text

    def test_city_states_section_shows_quests(self, caplog):
        from civ_mcp.lua.governance import parse_city_states_response

        status = parse_city_states_response(
            [
                "TOKENS|0",
                "CS|3|Cardiff|Industrial|3|-1|None|0|0|0|76|-1||",
                "QUEST|3|Train a Slinger military unit.|1 Envoy",
                "QUEST|3|Send a Trade Route to the city-state.|",
                "CS|4|Nalanda|Scientific|4|-1|None|0|0|0|45|-1||",
                "QUEST|3|Belongs to another city-state.|1 Envoy",
            ]
        )
        cardiff, nalanda = status.city_states
        assert nr.city_state_lines(cardiff, 0)[-2:] == [
            "    Quest: Train a Slinger military unit. Reward: 1 Envoy",
            "    Quest: Send a Trade Route to the city-state.",
        ]
        assert nalanda.quests == []
        assert "malformed quest line" in caplog.text

    class _Conn:
        """Answers execute_write from a queue of line lists."""

        def __init__(self, *scripts):
            self.scripts = [list(s) for s in scripts]
            self.calls: list[str] = []

        async def execute_write(self, lua, *args, **kwargs):
            self.calls.append(lua)
            return self.scripts.pop(0) if self.scripts else []

    def _gs(self, conn, monkeypatch):
        import asyncio

        from civ_mcp import game_state

        async def _no_sleep(_seconds):
            return None

        monkeypatch.setattr(asyncio, "sleep", _no_sleep)
        return game_state.GameState(conn)

    def test_levy_reports_the_unit_count_and_leaves_the_list_to_the_world_watch(
        self, monkeypatch
    ):
        import asyncio

        conn = self._Conn(
            ["OK:LEVY_REQUESTED|Nalanda|45|15"],
            ["CSSTATE|0|-1|15|169"],  # not landed yet
            ["CSSTATE|0|0|15|124", "LEVIED|2293782|UNIT_ARCHER|16|10"],
        )
        run = asyncio.new_event_loop().run_until_complete
        result = run(self._gs(conn, monkeypatch).levy_military(4))
        assert result.startswith("LEVIED|Nalanda's military is yours for 15 turns, for 45 gold")
        assert result.endswith("The 1 unit(s) cannot move this turn.")
        assert "2293782" not in result

    def test_levy_error_is_passed_on(self, monkeypatch):
        import asyncio

        conn = self._Conn(["ERR:NOT_SUZERAIN|Only the suzerain can levy Cardiff's military, and you are not its suzerain."])
        run = asyncio.new_event_loop().run_until_complete
        result = run(self._gs(conn, monkeypatch).levy_military(3))
        assert result.startswith("Error: NOT_SUZERAIN|")
        assert len(conn.calls) == 1

    def test_war_on_city_state_uses_operation_and_confirms(self, monkeypatch):
        import asyncio

        conn = self._Conn(
            ["KIND|CITY_STATE|Cardiff"],
            ["OK:WAR_REQUESTED|Cardiff"],
            ["CSSTATE|1|-1|15|124"],
        )
        run = asyncio.new_event_loop().run_until_complete
        result = run(
            self._gs(conn, monkeypatch).send_diplomatic_action(3, "DECLARE_SURPRISE_WAR")
        )
        assert result.startswith("WAR_DECLARED|Surprise war on the city-state Cardiff")
        assert "RequestSession" not in "".join(conn.calls)

    def test_other_actions_are_refused_for_city_states(self, monkeypatch):
        import asyncio

        run = asyncio.new_event_loop().run_until_complete
        for action in ("DECLARE_FORMAL_WAR", "DENOUNCE", "DIPLOMATIC_DELEGATION"):
            conn = self._Conn(["KIND|CITY_STATE|Cardiff"])
            result = run(self._gs(conn, monkeypatch).send_diplomatic_action(3, action))
            assert result.startswith("Error: NOT_FOR_CITY_STATES|"), action
            assert len(conn.calls) == 1

    def test_unconfirmed_war_is_an_error(self, monkeypatch):
        import asyncio

        conn = self._Conn(["KIND|CITY_STATE|Cardiff"], ["OK:WAR_REQUESTED|Cardiff"])
        run = asyncio.new_event_loop().run_until_complete
        result = run(
            self._gs(conn, monkeypatch).send_diplomatic_action(3, "DECLARE_SURPRISE_WAR")
        )
        assert result.startswith("Error: WAR_NOT_DECLARED|")

    def test_peace_with_city_state(self, monkeypatch):
        import asyncio

        conn = self._Conn(
            ["KIND|CITY_STATE|Cardiff"],
            ["OK:PEACE_REQUESTED|Cardiff"],
            ["CSSTATE|0|-1|15|124"],
        )
        run = asyncio.new_event_loop().run_until_complete
        result = run(self._gs(conn, monkeypatch).propose_peace(3))
        assert result == "ACCEPTED|Peace established with the city-state Cardiff"

    def test_levied_unit_is_marked(self):
        from civ_mcp.lua.units import parse_units_response

        line = (
            "2293782|Archer|UNIT_ARCHER|16,10|0/2|100/100|15|25|0||0|0||0|||"
            "|Nalanda~15"
        )
        own = "131073|Warrior|UNIT_WARRIOR|8,8|2/2|100/100|20|0|0||0|0||0||||"
        units = parse_units_response([line, own])
        assert units[0].levied_from == "Nalanda" and units[0].levy_turns_left == 15
        assert units[1].levied_from == ""
        text = nr.narrate_units(units)
        assert "[LEVIED from Nalanda, 15 turns left]" in text
        assert text.count("LEVIED") == 1

    def test_religious_strength_is_shown(self):
        from civ_mcp.lua.units import parse_units_response

        apostle = (
            "2228243|Apostle|UNIT_APOSTLE|12,10|4/4|100/100|0|0|5||0|0||0||"
            "RELIGION_ZOROASTRIANISM|||110"
        )
        warrior = "131073|Warrior|UNIT_WARRIOR|8,8|2/2|100/100|20|0|0||0|0||0|||||0"
        units = parse_units_response([apostle, warrior])
        assert units[0].religious_strength == 110
        assert units[1].religious_strength == 0
        text = nr.narrate_units(units)
        assert "at (12,10) — religious:110 moves 4/4" in text
        assert text.count("religious:") == 1

    def test_standing_state_range_and_promotion_class_are_shown(self):
        from civ_mcp.lua.units import parse_units_response

        # columns 21-24: activity~fortifyTurns | range | class | operation
        tail = "||0||0|||||0|1~0~15|"
        tgt = "UNIT_WARRIOR@4,5~hp:80~dd:30~da:0~r:1~class:MELEE~m:hills +3"
        # A reply without the new columns (older Lua)
        old = "7|Warrior|UNIT_WARRIOR|1,1|2/2|100/100|20|0|0||0|0||0|||||0"

        def reply(ops):
            # Activities as seen live: fortify and alert are both SENTRY,
            # heal and auto-explore both OPERATION; a woken unit keeps its
            # fortify turns
            return [
                f"1|Archer|UNIT_ARCHER|3,5|2/2|100/100|15|25|0|{tgt}{tail}"
                f"|AWAKE~2|3|RANGED|{ops[0]}",
                f"2|Scout|UNIT_SCOUT|9,9|0/3|100/100|10|0|0|{tail}"
                f"|OPERATION~0|0|RECON|{ops[1]}",
                f"3|Warrior|UNIT_WARRIOR|8,8|2/2|60/100|20|0|0|{tail}"
                f"|OPERATION~2|0|MELEE|{ops[2]}",
                f"4|Spearman|UNIT_SPEARMAN|7,7|2/2|100/100|25|0|0|{tail}"
                f"|SENTRY~2|0|ANTI_CAVALRY|{ops[3]}",
                f"5|Builder|UNIT_BUILDER|6,6|2/2|100/100|0|0|3|{tail}"
                f"|OPERATION~1|0||{ops[4]}",
                f"6|Warrior|UNIT_WARRIOR|5,5|2/2|100/100|20|0|0|{tail}"
                f"|SENTRY~2|0|MELEE|{ops[5]}",
                old,
            ]

        def line_of(unit_id):
            lines = nr.narrate_units(units).split("\n")
            return next(ln for ln in lines if f"[id:{unit_id}]" in ln)

        def tags(unit_id):
            return line_of(unit_id).replace(f"[id:{unit_id}]", "")

        # The bridge is not installed: units.lua says so and reports "?"
        units = parse_units_response(
            ["MCP_TRACE|units|unit operation bridge is not installed"]
            + reply(["?"] * 6)
        )
        assert len(units) == 7
        assert all(u.operation is None for u in units)
        assert (units[0].activity, units[0].fortify_turns) == ("AWAKE", 2)
        assert units[0].attack_range == 3
        assert units[0].promotion_class == "RANGED"
        assert units[0].targets[0].promotion_class == "MELEE"
        assert (units[6].activity, units[6].fortify_turns) == ("", 0)
        assert units[6].promotion_class == ""
        # Without the operation fortify and alert look the same
        assert "[FORTIFIED OR ON ALERT]" in line_of(4)
        assert "[FORTIFIED OR ON ALERT]" in line_of(6)
        assert "[" not in tags(2) and "[HP: 60/100]" in tags(3)

        units = parse_units_response(
            reply(
                [
                    "NONE",
                    "UNITOPERATION_AUTOMATE_EXPLORE",
                    "UNITOPERATION_HEAL",
                    "UNITOPERATION_ALERT",
                    "UNITOPERATION_FORTIFY",
                    "NONE",
                ]
            )
        )
        assert units[0].operation == ""
        assert units[2].operation == "UNITOPERATION_HEAL"
        assert units[6].operation is None

        assert "— CS:15 RS:25 range:3 class:RANGED moves 2/2" in line_of(1)
        # A woken unit still has fortify turns but no standing order
        assert "[" not in tags(1)
        assert "CAN ATTACK: UNIT_WARRIOR at (4,5) HP:80 class:MELEE — est" in (
            nr.narrate_units(units)
        )
        assert "[AUTO-EXPLORING]" in line_of(2) and "class:RECON" in line_of(2)
        assert "[HEALING]" in line_of(3) and "FORTIFIED" not in line_of(3)
        assert "[ON ALERT]" in line_of(4) and "class:ANTI_CAVALRY" in line_of(4)
        assert "FORTIFIED" not in line_of(4)
        # No class or range on a unit that does not fight
        assert "class:" not in line_of(5) and "range:" not in line_of(5)
        # The fortify operation is still running: not fortified yet
        assert "[FORTIFYING]" in line_of(5) and "FORTIFIED" not in line_of(5)
        # Fully fortified: SENTRY without an operation
        assert "[FORTIFIED]" in line_of(6)
        assert "[" not in tags(7)

    def test_promotions_level_and_xp_are_shown(self):
        from civ_mcp.lua.units import parse_units_response

        archer = (
            "2359302|Archer|UNIT_ARCHER|3,5|2/2|100/100|15|25|0||"
            "PROMOTION_ARROW_STORM~Arrow Storm~+7 Ranged Strength vs. land units."
            "|0||0||||||2~47~45|"
            "PROMOTION_VOLLEY~Volley~+5 Ranged Strength vs. land units."
            ";PROMOTION_GARRISON~Garrison~+10 Strength when in a district."
        )
        # An Apostle has a promotion but earns no experience
        apostle = (
            "2228243|Apostle|UNIT_APOSTLE|12,10|4/4|100/100|0|0|5||0|0||0||"
            "RELIGION_ZOROASTRIANISM|||110|1~0~15|"
            "PROMOTION_ORATOR~Orator~+2 spread charges."
        )
        # A reply without the two new columns (older Lua)
        warrior = "131073|Warrior|UNIT_WARRIOR|8,8|2/2|100/100|20|0|0||0|0||0|||||0"
        units = parse_units_response([archer, apostle, warrior])
        assert [p.promotion_type for p in units[0].promotions] == [
            "PROMOTION_VOLLEY",
            "PROMOTION_GARRISON",
        ]
        assert (units[0].level, units[0].experience) == (2, 47)
        assert units[0].experience_for_next_level == 45
        assert len(units[0].available_promotions) == 1
        assert units[1].promotions[0].name == "Orator"
        assert units[2].promotions == [] and units[2].level is None
        text = nr.narrate_units(units)
        assert "moves 2/2 level:2 xp:47/45 **CAN PROMOTE**" in text
        assert (
            "    >> HAS PROMOTION: Volley (PROMOTION_VOLLEY) — "
            "+5 Ranged Strength vs. land units."
        ) in text
        assert "HAS PROMOTION: Orator (PROMOTION_ORATOR) — +2 spread charges." in text
        assert text.count("HAS PROMOTION") == 3
        # Level and XP only on the unit that fights
        assert text.count("level:") == 1
        # Owned promotions come before the ones on offer
        assert text.index("HAS PROMOTION: Garrison") < text.index("CAN PROMOTE: Arrow")


class TestForeignUnitsSection:
    def test_section_follows_units(self):
        text = narrate_full_state(
            FullGameState(), foreign_units="Rome (P3) - AT WAR\n  UNIT_WARRIOR at (1,2)"
        )
        assert "## Foreign Units" in text
        assert "Rome (P3) - AT WAR" in text

    def test_section_omitted_without_data(self):
        assert "## Foreign Units" not in narrate_full_state(FullGameState())


class TestToolHints:
    def test_hints_name_existing_commands(self):
        hints = " ".join(BLOCKING_TOOL_MAP.values()) + " ".join(
            NOTIFICATION_TOOL_MAP.values()
        )
        for stale in (
            "category='civic'",
            "get_city_states",
            "send_envoy(player_id",
            "city_action",
            "respond_to_diplomacy",
            "get_world_congress",
            "choose_dedication",
        ):
            assert stale not in hints
        assert "set_civic" in BLOCKING_TOOL_MAP["ENDTURN_BLOCKING_CIVIC"]
        assert (
            "city_state_player_id"
            in BLOCKING_TOOL_MAP["ENDTURN_BLOCKING_GIVE_INFLUENCE_TOKEN"]
        )
