"""Server-side narration — human-readable text formatting for LLM consumption.

All functions are pure: data in, string out. No side effects, no I/O.
"""

from __future__ import annotations
import logging

from civ_mcp import lua as lq
log = logging.getLogger(__name__)

def narrate_overview(ov: lq.GameOverview) -> str:
    diff_str = f" | {ov.difficulty}" if ov.difficulty else ""
    speed_str = ""
    if ov.game_speed_name:
        if ov.speed_cost_multiplier != 100:
            speed_str = (
                f" | {ov.game_speed_name} speed ({ov.speed_cost_multiplier}% costs)"
            )
        else:
            speed_str = f" | {ov.game_speed_name} speed"
    lines = []
    lines.extend(
        [
            f"Turn {ov.turn}{f'/{ov.max_turns}' if ov.max_turns else ''} | {ov.civ_name} ({ov.leader_name}) | Score: {ov.score}{diff_str}{speed_str}",
            f"Gold: {ov.gold:.0f} ({ov.gold_per_turn:+.0f}/turn)"
            + (
                f" | Income: {ov.gold_income:.0f} | Maintenance: -{ov.total_maintenance:.0f} (units: {ov.unit_maintenance})"
                if ov.gold_income > 0 or ov.total_maintenance > 0
                else ""
            )
            + f" | Science: {ov.science_yield:.1f}/turn | Culture: {ov.culture_yield:.1f}/turn | Faith: {ov.faith:.0f}"
            + (
                f" ({ov.faith_per_turn:+.1f}/turn)"
                if ov.faith_per_turn is not None
                else ""
            )
            + f" | Favor: {ov.diplomatic_favor} ({ov.favor_per_turn:+d}/turn)",
            f"Research: {ov.current_research} | Civic: {ov.current_civic}",
            f"Cities: {ov.num_cities} | Population: {ov.total_population} | Units: {ov.num_units}"
            + (
                " — "
                + ", ".join(
                    f"{count} {name}"
                    for name, count in sorted(
                        ov.unit_breakdown.items(), key=lambda x: x[1], reverse=True
                    )
                )
                if ov.unit_breakdown
                else ""
            ),
        ]
    )
    if ov.total_land > 0:
        pct = ov.explored_land * 100 // ov.total_land
        lines.append(
            f"Explored: {pct}% of land ({ov.explored_land}/{ov.total_land} tiles)"
        )
    if ov.religions_max > 0:
        if ov.our_religion:
            lines.append(
                f"Religion: {ov.our_religion} ({ov.religions_founded}/{ov.religions_max} slots)"
            )
        elif ov.religions_founded >= ov.religions_max:
            others = ", ".join(
                f"{r.civ_name}: {r.religion_name}" for r in (ov.founded_religions or [])
            )
            lines.append(
                f"Religion: NONE — all {ov.religions_max} slots filled ({others})"
            )
        else:
            remaining = ov.religions_max - ov.religions_founded
            lines.append(
                f"Religion: none yet ({remaining}/{ov.religions_max} slots remaining — Great Prophet needed)"
            )
    if ov.enabled_victories:
        vname_map = {
            "VICTORY_TECHNOLOGY": "Science",
            "VICTORY_CONQUEST": "Domination",
            "VICTORY_CULTURE": "Culture",
            "VICTORY_RELIGIOUS": "Religious",
            "VICTORY_DIPLOMATIC": "Diplomatic",
        }
        all_types = [
            "VICTORY_TECHNOLOGY",
            "VICTORY_CONQUEST",
            "VICTORY_CULTURE",
            "VICTORY_RELIGIOUS",
            "VICTORY_DIPLOMATIC",
        ]
        enabled = [vname_map[v] for v in all_types if v in ov.enabled_victories]
        disabled = [vname_map[v] for v in all_types if v not in ov.enabled_victories]
        lines.append(
            f"Victory: {', '.join(enabled)} only"
            + (f" (disabled: {', '.join(disabled)})" if disabled else "")
        )
    if ov.era_name:
        # Same comparisons as the game's EraProgressPanel.lua: a score equal
        # to the golden threshold is a Golden Age, and a score equal to the
        # dark threshold is a Normal Age (only below it is a Dark Age).
        score_status = ""
        if ov.era_score >= ov.era_golden_threshold:
            score_status = " -> GOLDEN AGE"
        elif ov.era_score < ov.era_dark_threshold:
            deficit = ov.era_dark_threshold - ov.era_score
            score_status = f" !! {deficit} short of avoiding Dark Age"
        lines.append(
            f"Era: {ov.era_name} | Score: {ov.era_score} (Dark Age: below {ov.era_dark_threshold}, Golden Age: {ov.era_golden_threshold} or more){score_status}"
        )
    if ov.rankings:
        all_scores = [(ov.civ_name, ov.score)] + [
            (r.civ_name, r.score) for r in ov.rankings
        ]
        all_scores.sort(key=lambda x: x[1], reverse=True)
        rank_strs = [f"{name} {score}" for name, score in all_scores]
        lines.append(f"Rankings: {' > '.join(rank_strs)}")
    return "\n".join(lines)


_RANK_NAMES = {1: "Recruit", 2: "Agent", 3: "Special Agent", 4: "Senior Agent"}


def _format_attack_target(t: lq.AttackTarget, label: str | None = None) -> str:
    """Format one attackable target with its combat estimate.

    Full detail: damage to defender, kill flag, counter-damage (melee only),
    wall damage for a walled district, both sides' strength in the fight and
    the modifiers, split by side when the token carries the split. Capture
    targets (unescorted civilians) render as a move-onto instruction;
    theological targets are labelled as religious combat. Legacy bare
    ``x,y`` targets (no estimate) render plain.

    ``label`` replaces the default CAN ATTACK / THEOLOGICAL lead-in;
    get_combat_estimate uses it for a target that may not be attackable now.
    """
    # Legacy bare target (only x,y populated, no unit_type/estimate)
    if not t.unit_type and t.est_damage_to_defender == 0 and t.hp == 0:
        return f"    >> CAN ATTACK: {t.x},{t.y}"
    if t.kind == "capture":
        parts = [f"    >> CAN CAPTURE: {t.unit_type} at ({t.x},{t.y})"]
        if t.hp > 0:
            parts.append(f" HP:{t.hp}")
        parts.append(" (move onto the tile)")
        return "".join(parts)
    if label is None:
        label = "THEOLOGICAL" if t.kind == "theological" else "CAN ATTACK"
    is_district = t.kind == "district"
    name = t.unit_type
    if is_district and t.city:
        # e.g. "DISTRICT_CITY_CENTER of Maskotew"
        name = f"{t.unit_type} of {t.city}"
    parts = [f"    >> {label}: {name} at ({t.x},{t.y})"]
    if is_district and t.hp_max > 0:
        # Defense layer that takes the damage (walls first, else district HP)
        parts.append(f" HP:{t.hp}/{t.hp_max}")
    elif t.hp > 0:
        parts.append(f" HP:{t.hp}")
    if t.promotion_class:
        parts.append(f" class:{t.promotion_class}")
    if t.est_damage_to_defender > 0:
        parts.append(f" — est ~{t.est_damage_to_defender} dmg")
        if t.is_kill and not is_district:
            # A district is not "killed": at 0 HP a melee attack takes the
            # city, a ranged one cannot — so no kill tag for districts.
            parts.append(" [KILL]")
        if t.is_ranged:
            parts.append(" (ranged)")
        elif t.est_damage_to_attacker > 0:
            parts.append(f", take ~{t.est_damage_to_attacker}")
    if is_district and t.wall_damage is not None:
        # The preview gives the wall damage next to the district damage
        parts.append(f", ~{t.wall_damage} to walls")
    if t.attacker_strength is not None and t.defender_strength is not None:
        parts.append(f", strength {t.attacker_strength} vs {t.defender_strength}")
    if t.captures:
        parts.append(f" [kill escort to capture {t.captures}]")
    if t.attacker_modifiers or t.defender_modifiers:
        sides = []
        if t.attacker_modifiers:
            sides.append(f"yours: {', '.join(t.attacker_modifiers)}")
        if t.defender_modifiers:
            sides.append(f"target's: {', '.join(t.defender_modifiers)}")
        parts.append(f" ({'; '.join(sides)})")
    elif t.modifiers:
        parts.append(f" ({', '.join(t.modifiers)})")
    return "".join(parts)


def narrate_district_strikes(strikes: list[lq.DistrictStrike]) -> str:
    """The "City and District Strikes" section of the game state.

    One block per city center or encampment that can fire now: where it is,
    the ``city_attack`` params that fire it, and its targets in the format
    of the Units section (``_format_attack_target``).
    """
    lines = [
        "City centers and encampments that can fire their ranged strike this"
        " turn (one strike each per turn, only at military units). Fire with"
        " city_attack."
    ]
    for s in strikes:
        if s.is_city_center:
            name = f"{s.city_name} city center"
            params = f"city_id {s.city_id}"
        else:
            name = f"{s.city_name} {s.district_type}"
            params = f"city_id {s.city_id}, district_x {s.x}, district_y {s.y}"
        lines.append(
            f"  {name} at ({s.x},{s.y}), ranged strength {s.strength}"
            f" — city_attack with {params} and the target's target_x, target_y"
        )
        for t in s.targets:
            lines.append(_format_attack_target(t, label="CAN STRIKE"))
    return "\n".join(lines)


def narrate_spies(spies: list[lq.SpyInfo]) -> str:
    if not spies:
        return "No spies available yet."
    lines = [f"Spies ({len(spies)}):"]
    for s in spies:
        rank_name = _RANK_NAMES.get(s.rank, f"Rank {s.rank}")
        loc = f"({s.x},{s.y})"
        if s.city_name != "none":
            owner_tag = " [own]" if s.city_owner == 0 else ""
            loc = f"{s.city_name}{owner_tag} ({s.x},{s.y})"
        ops = ", ".join(s.available_ops) if s.available_ops else "none"
        mission_tag = (
            f" | mission: {s.current_mission}" if s.current_mission != "none" else ""
        )
        escape_tag = " ** [ESCAPING — needs escape route] **" if s.is_escaping else ""
        lines.append(
            f"  id:{s.unit_id} [{rank_name}] {s.name} — at {loc} | moves:{s.moves}"
            f" | xp:{s.xp}{mission_tag} | ops: {ops}{escape_tag}"
        )
    lines.append("")
    lines.append("Actions (via unit_action):")
    lines.append(
        "  Travel: unit_action(unit_id, UNITOPERATION_SPY_TRAVEL_NEW_CITY,"
        " target_x, target_y) — send spy to own city or city-state"
    )
    lines.append(
        "  Mission: unit_action(unit_id, UNITOPERATION_SPY_<OP>, target_x,"
        " target_y) — spy must already be in the target city; <OP> is one of"
        " the ops listed above (COUNTERSPY, GAIN_SOURCES, SIPHON_FUNDS,"
        " STEAL_TECH_BOOST, SABOTAGE_PRODUCTION, GREAT_WORK_HEIST,"
        " RECRUIT_PARTISANS, NEUTRALIZE_GOVERNOR, FABRICATE_SCANDAL)"
    )
    return "\n".join(lines)


# needs -> the params unit_action expects for that action (see units.lua)
_NEEDS_HINT = {
    "plot": "(x,y)",
    "unit": "(target_unit_id)",
    "improvement": "(improvement)",
    "promotion": "(promotion_type)",
    "wmd": "(wmd_type,x,y)",
}


def _format_unit_actions(actions: list[lq.UnitActionInfo]) -> str:
    """Render available actions as one compact list for the state output.

    Action ids are shown in full (UNITOPERATION_FORTIFY, UNITCOMMAND_DELETE):
    that is exactly what the unit_action command takes, and the prefix cannot
    be guessed — UPGRADE exists as both a command and an operation.
    """
    parts = []
    for a in actions:
        s = a.action_id + _NEEDS_HINT.get(a.needs, "")
        if a.detail:
            s += f"[{a.detail}]"
        parts.append(s)
    return ", ".join(parts)


# UnitInfo.operation -> tag on the unit's line. Other operations get none:
# a queued move has its own [MOVING TO] tag, and a spy's mission is shown
# in the Spies section.
_OPERATION_TAGS = {
    "UNITOPERATION_AUTOMATE_EXPLORE": " [AUTO-EXPLORING]",
    "UNITOPERATION_HEAL": " [HEALING]",
    "UNITOPERATION_ALERT": " [ON ALERT]",
    "UNITOPERATION_SLEEP": " [SLEEPING]",
    # Still building up: the fortify operation ends once the unit is fully
    # fortified, and the unit is then in the SENTRY activity without one.
    "UNITOPERATION_FORTIFY": " [FORTIFYING]",
}
# UnitInfo.activity -> tag, for the states that are not operations (AWAKE
# and HOLD get none: a skipped turn is not a standing order)
_ACTIVITY_TAGS = {
    "SLEEP": " [SLEEPING]",
    "HEAL": " [HEALING]",
    "INTERCEPT": " [INTERCEPTING]",
}


def _standing_order_tag(u: lq.UnitInfo) -> str:
    """The tag for the standing order a unit already has, "" for none.

    The operation (GameCore) names heal, alert, auto-explore and a fortify
    that is still building up. A fully fortified unit has no operation: it
    is the SENTRY activity without one. When the operation was not read,
    SENTRY cannot be told apart.
    """
    tag = _OPERATION_TAGS.get(u.operation or "", "")
    if tag:
        return tag
    if u.activity == "SENTRY":
        return " [FORTIFIED]" if u.operation is not None else " [FORTIFIED OR ON ALERT]"
    return _ACTIVITY_TAGS.get(u.activity, "")


def narrate_units(
    units: list[lq.UnitInfo],
    threats: list[lq.ThreatInfo] | None = None,
    trade_status: lq.TradeRouteStatus | None = None,
    heading: str | None = None,
) -> str:
    """Render units as the Units section of the game state.

    ``heading`` replaces the default "N units:" first line, for callers
    that show a subset (the units an action just created).
    """
    if not units:
        return "No units."
    # Build trader route lookup: unit_id -> TraderInfo
    trader_routes: dict[int, lq.TraderInfo] = {}
    if trade_status:
        for t in trade_status.traders:
            if t.on_route:
                trader_routes[t.unit_id] = t
    lines = [heading if heading is not None else f"{len(units)} units:"]
    for u in units:
        strength = ""
        if u.combat_strength > 0:
            strength = f" CS:{u.combat_strength}"
            # A ranged attack uses the bombard strength when the unit has a
            # higher one (siege units), so that is shown in place of RS.
            if u.bombard_strength > 0:
                strength += f" bombard:{u.bombard_strength}"
            elif u.ranged_strength > 0:
                strength += f" RS:{u.ranged_strength}"
            if (u.bombard_strength > 0 or u.ranged_strength > 0) and u.attack_range > 0:
                strength += f" range:{u.attack_range}"
        if u.religious_strength > 0:
            strength += f" religious:{u.religious_strength}"
        # Promotion class only for units that fight: it decides which
        # "vs <class> units" bonuses apply.
        if u.promotion_class and (u.combat_strength > 0 or u.ranged_strength > 0):
            strength += f" class:{u.promotion_class}"
        standing_flag = _standing_order_tag(u)
        status = ""
        if u.health < u.max_health:
            status = f" [HP: {u.health}/{u.max_health}]"
        if u.moves_remaining < 0.01:
            status += " (no moves)"
        # Annotate traders on active routes
        route_flag = ""
        if u.unit_id in trader_routes:
            tr = trader_routes[u.unit_id]
            route_type = "Domestic" if tr.is_domestic else "International"
            route_flag = (
                f" [ON ROUTE: {tr.route_origin} -> {tr.route_dest} ({route_type})]"
            )
        # A queued multi-turn move: the unit resumes it by itself at end of
        # turn (UNITCOMMAND_CANCEL drops it; a new order replaces it).
        queued_flag = ""
        if u.queued_destination is not None:
            qx, qy = u.queued_destination
            queued_flag = f" [MOVING TO ({qx},{qy})]"
        charges = f" charges:{u.build_charges}" if u.build_charges > 0 else ""
        # A unit levied from a city-state goes back when the levy ends.
        levy_flag = ""
        if u.levied_from:
            left = (
                f", {u.levy_turns_left} turns left"
                if u.levy_turns_left is not None
                else ""
            )
            levy_flag = f" [LEVIED from {u.levied_from}{left}]"
        religion_flag = ""
        if u.religion:
            short = u.religion.replace("RELIGION_", "")
            religion_flag = f" [{short}]"
        # Level and XP only for units that fight (the game reports a level
        # for every unit, but only these earn experience).
        xp_flag = ""
        if u.level is not None and (u.combat_strength > 0 or u.ranged_strength > 0):
            xp_flag = (
                f" level:{u.level} xp:{u.experience}/{u.experience_for_next_level}"
            )
        promo_flag = " **CAN PROMOTE**" if u.available_promotions else ""
        upgrade_flag = ""
        if u.can_upgrade:
            upgrade_flag = f" **CAN UPGRADE to {u.upgrade_target} ({u.upgrade_cost}g)**"
        moves_disp = (
            f"{int(u.moves_remaining)}/{int(u.max_moves)}"
            if u.moves_remaining == int(u.moves_remaining)
            else f"{u.moves_remaining:.1f}/{int(u.max_moves)}"
        )
        lines.append(
            f"  {u.name} ({u.unit_type}) at ({u.x},{u.y}) —{strength} "
            f"moves {moves_disp}{charges}{xp_flag}{religion_flag}{status}{route_flag}{queued_flag}{standing_flag}{levy_flag}{promo_flag}{upgrade_flag} "
            f"[id:{u.unit_id}]"
        )
        if u.formation_linked_to is not None:
            lines.append(
                f"    >> FORMATION with {u.formation_linked_type} (id:{u.formation_linked_to}) — "
                f"moving either unit moves both. Use unit_action(unit_id, "
                f"UNITCOMMAND_EXIT_FORMATION) to unlink."
            )
        if u.targets:
            for t in u.targets:
                lines.append(_format_attack_target(t))
        for p in u.promotions:
            lines.append(
                f"    >> HAS PROMOTION: {p.name} ({p.promotion_type}) — {p.description}"
            )
        if u.available_promotions:
            for p in u.available_promotions:
                lines.append(
                    f"    >> CAN PROMOTE: {p.name} ({p.promotion_type}) — {p.description}"
                )
            lines.append(
                f"    >> Use unit_action(unit_id={u.unit_id},"
                f" UNITCOMMAND_PROMOTE, promotion_type=<PROMOTION_TYPE>)"
            )
        if u.valid_improvements:
            lines.append(f"    >> Can build: {', '.join(u.valid_improvements)}")
        if u.available_actions:
            avail = [a for a in u.available_actions if not a.disabled]
            blocked = [a for a in u.available_actions if a.disabled]
            if avail:
                lines.append(
                    f"    >> unit_action: {_format_unit_actions(avail)}"
                )
            if blocked:
                shown = []
                for a in blocked[:6]:
                    reason = f" — {a.reasons[0][:70]}" if a.reasons else ""
                    shown.append(a.action_id + reason)
                lines.append(
                    f"    >> not yet possible: {'; '.join(shown)}"
                )
    if threats:
        lines.append("")
        lines.append(f"Nearby threats ({len(threats)}):")
        # Group threats by owner
        from collections import defaultdict

        by_owner: dict[int, list[lq.ThreatInfo]] = defaultdict(list)
        for t in threats:
            by_owner[t.owner_id].append(t)
        # Sort: at-war/barbarian owners first, then by unit count
        for owner_id in sorted(
            by_owner.keys(),
            key=lambda oid: (0 if oid == 63 else 1, -len(by_owner[oid])),
        ):
            owner_threats = by_owner[owner_id]
            owner_name = owner_threats[0].owner_name
            if owner_id == 63:
                label = f"Barbarian ({len(owner_threats)} unit{'s' if len(owner_threats) != 1 else ''}):"
            else:
                cs_tag = " (city-state)" if owner_threats[0].is_city_state else ""
                label = f"{owner_name}{cs_tag} ({len(owner_threats)} unit{'s' if len(owner_threats) != 1 else ''}):"
            lines.append(f"  {label}")
            for t in sorted(owner_threats, key=lambda t: t.distance):
                rs_str = f" RS:{t.ranged_strength}" if t.ranged_strength > 0 else ""
                lines.append(
                    f"    {t.unit_type} at ({t.x},{t.y}) — CS:{t.combat_strength}{rs_str} "
                    f"HP:{t.hp}/{t.max_hp} ({t.distance} tiles away)"
                )
    return "\n".join(lines)


def narrate_builder_tasks(
    tasks: list[lq.BuilderTask], builders: list[lq.BuilderInfo]
) -> str:
    def task_line(t: lq.BuilderTask, action: str) -> str:
        builder_str = ""
        if t.nearest_builder_id >= 0:
            builder_str = f" — nearest builder id:{t.nearest_builder_id}, {t.distance} tile{'s' if t.distance != 1 else ''}"
        return f"  ({t.x},{t.y}): {action} [city: {t.city_name}]{builder_str}"

    # Nearest tasks first.
    repairs = sorted((t for t in tasks if t.pillaged), key=lambda t: t.distance)
    recommended = sorted(
        (t for t in tasks if not t.pillaged), key=lambda t: t.distance
    )
    lines: list[str] = []
    if repairs:
        # The game does not recommend repairs, so these come from the tiles.
        lines.append(
            f"PILLAGED IMPROVEMENTS ({len(repairs)}) — repair with a builder on the"
            " tile: unit_action UNITOPERATION_REPAIR"
        )
        for t in repairs:
            lines.append(task_line(t, f"Pillaged {t.message} ({t.improvement})"))
        lines.append("")
    if not builders:
        lines.append("No builders with charges available.")
        return "\n".join(lines)

    idle = [b for b in builders if b.moves > 0]
    lines.append(f"({len(recommended)} recommendations, {len(idle)} idle builders)")
    lines.append("")
    lines.append(
        "These are the game's own recommendations, the ones it marks on the map "
        "when a builder is selected: up to three per city."
    )
    if not recommended:
        lines.append("")
        lines.append("The game recommends no improvements right now.")
    for t in recommended:
        lines.append(task_line(t, f"{t.message} ({t.improvement})"))

    lines.append("")
    _append_builder_list(lines, builders)
    return "\n".join(lines)


def _append_builder_list(lines: list[str], builders: list[lq.BuilderInfo]) -> None:
    idle = [b for b in builders if b.moves > 0]
    busy = [b for b in builders if b.moves <= 0]
    lines.append(f"IDLE BUILDERS ({len(idle)}):")
    for b in idle:
        lines.append(
            f"  id:{b.unit_id} at ({b.x},{b.y}) — {b.charges} charges, {b.moves:.0f} moves"
        )
    if busy:
        lines.append(f"BUSY BUILDERS ({len(busy)}):")
        for b in busy:
            lines.append(
                f"  id:{b.unit_id} at ({b.x},{b.y}) — {b.charges} charges (no moves)"
            )

def narrate_combat_estimate(est: lq.CombatEstimate) -> str:
    """The reply of get_combat_estimate.

    The target line is the one the Units section shows for a target in
    reach (``_format_attack_target``), led by ESTIMATE since this target may
    be out of reach.
    """
    if est.error or est.target is None:
        return f"Error: {est.error or 'NO_REPLY|no estimate'}"
    t = est.target
    lines = [
        f"Combat estimate for your {est.attacker_type} [id:{est.unit_id}] at "
        f"({est.attacker_x},{est.attacker_y}), HP {est.attacker_hp}/{est.attacker_max_hp}, "
        f"against ({t.x},{t.y}) at distance {est.distance}:",
        _format_attack_target(t, label="ESTIMATE"),
    ]
    if (
        not t.is_ranged
        and est.attacker_hp > 0
        and t.est_damage_to_attacker >= est.attacker_hp
    ):
        lines.append("  WARNING: the estimated damage would kill your unit.")
    if est.relation == "at_peace":
        lines.append(
            f"  The target belongs to {est.target_owner}, which you are at peace "
            "with: this attack needs a declaration of war first."
        )
    elif est.relation == "theological":
        lines.append(
            f"  The target belongs to {est.target_owner}. Theological combat needs no war."
        )
    else:
        lines.append(f"  The target belongs to {est.target_owner}.")
    lines.append(
        f"  The estimate is for an attack from ({est.attacker_x},{est.attacker_y}), "
        "with both units as they are now. Whether the unit can reach or see the "
        "target is not checked, and modifiers that depend on position or on the "
        "turn (terrain, river, flanking and support, fortification, HP) can "
        "differ when the attack is made."
    )
    return "\n".join(lines)

def narrate_strategic_map(data: lq.StrategicMapData) -> str:
    dir_names = ["N", "NE", "SE", "S", "SW", "NW"]
    lines = ["=== STRATEGIC MAP ===", ""]

    # Fog boundaries
    lines.append("FOG BOUNDARIES (distance to unexplored, -1 = fully explored):")
    for fb in data.fog_boundaries:
        dir_strs = []
        explore_dirs = []
        for i, d in enumerate(fb.fog_distances):
            label = dir_names[i] if i < len(dir_names) else f"D{i}"
            if d == -1:
                dir_strs.append(f"{label}:clear")
            else:
                dir_strs.append(f"{label}:{d}")
                if d <= 5:
                    explore_dirs.append(label)
        suffix = ""
        if explore_dirs:
            suffix = f" <- EXPLORE {'/'.join(explore_dirs)}!"
        lines.append(
            f"  {fb.city_name} ({fb.city_x},{fb.city_y}): {' '.join(dir_strs)}{suffix}"
        )

    # Unclaimed resources
    luxuries = [r for r in data.unclaimed_resources if "LUXURY" in r.resource_class]
    strategics = [
        r for r in data.unclaimed_resources if "STRATEGIC" in r.resource_class
    ]
    if luxuries or strategics:
        lines.append("")
        lines.append("UNCLAIMED RESOURCES (revealed, unowned):")
        for r in luxuries:
            name = r.resource_type.replace("RESOURCE_", "")
            lines.append(f"  {name}+ at ({r.x},{r.y}) — luxury")
        for r in strategics:
            name = r.resource_type.replace("RESOURCE_", "")
            lines.append(f"  {name}* at ({r.x},{r.y}) — strategic")
    elif not data.fog_boundaries:
        lines.append("\nNo data available.")

    return "\n".join(lines)


def narrate_settle_candidates(candidates: list[lq.SettleCandidate]) -> str:
    if not candidates:
        return "No valid settle locations found within 5 tiles."
    lines = [f"Top {len(candidates)} settle locations:"]
    _WATER = {"fresh": "fresh water", "coast": "coast", "none": "no water"}
    for i, c in enumerate(candidates, 1):
        water = _WATER.get(c.water_type, c.water_type)
        loy_warn = ""
        if c.loyalty_pressure < -1:
            loy_warn = (
                f" | !! Loyalty: ~{c.loyalty_pressure:+.0f}/turn (enemy pressure)"
            )
        header = f"  #{i} ({c.x},{c.y}): Score {c.score:.0f} — F:{c.total_food} P:{c.total_prod} — {water}, defense:{c.defense_score}{loy_warn}"
        lines.append(header)
        if c.resources:
            # Format: [S] IRON, [L] DIAMONDS, [B] WHEAT
            res_parts = []
            for r in c.resources:
                if ":" in r:
                    prefix, name = r.split(":", 1)
                    res_parts.append(f"[{prefix}] {name}")
                else:
                    res_parts.append(r)
            lines.append(f"     {', '.join(res_parts)}")
    return "\n".join(lines)


def narrate_empire_resources(
    stockpiles: list[lq.ResourceStockpile],
    owned: list[lq.OwnedResource],
    luxuries: dict[str, int],
) -> str:
    if not stockpiles and not owned and not luxuries:
        return "No resources found in or near your empire."
    lines = ["Empire Resources:"]
    # Strategic stockpiles
    visible_strats = [s for s in stockpiles]
    if visible_strats:
        lines.append("\nStrategic Stockpiles:")
        for s in visible_strats:
            net = s.per_turn - s.demand
            net_str = f"+{net}" if net >= 0 else str(net)
            parts = [f"  {s.name}: {s.amount}/{s.cap} ({net_str}/turn)"]
            details = []
            if s.per_turn > 0:
                details.append(f"income {s.per_turn}")
            if s.imported > 0:
                details.append(f"import {s.imported}")
            if s.demand > 0:
                details.append(f"demand {s.demand}")
            if details:
                parts.append(f" [{', '.join(details)}]")
            lines.append("".join(parts))
    # Luxury summary
    if luxuries:
        lines.append("\nLuxury Resources:")
        for name, count in sorted(luxuries.items()):
            extra = f" ({count - 1} tradeable)" if count > 1 else ""
            lines.append(f"  {name}: {count}{extra}")
    # Owned tile resources grouped by class
    for cls, label in [
        ("strategic", "Strategic Tiles"),
        ("luxury", "Luxury Tiles"),
        ("bonus", "Bonus Tiles"),
    ]:
        items = [r for r in owned if r.resource_class == cls]
        if not items:
            continue
        lines.append(f"\n{label}:")
        for r in items:
            if r.improved:
                lines.append(f"  {r.name} — improved at ({r.x},{r.y})")
            elif cls in ("luxury", "strategic"):
                lines.append(
                    f"  !! {r.name} — UNIMPROVED at ({r.x},{r.y}) — needs builder!"
                )
            else:
                lines.append(f"  {r.name} — UNIMPROVED at ({r.x},{r.y})")
    return "\n".join(lines)


def narrate_own_abilities(own: lq.OwnAbilities) -> str:
    lines: list[str] = []
    if own.civ_name or own.leader_name:
        lines.append(f"{own.civ_name} ({own.leader_name})")
    for t in own.traits:
        kind = "Civ" if t.kind == "CIVILIZATION" else "Leader"
        lines.append(f"  Ability [{kind}]: {t.name} — {t.description}")
    for u in own.uniques:
        desc = f" — {u.description}" if u.description else ""
        lines.append(f"  Unique [{u.category.title()}]: {u.name}{desc}")
    if not lines:
        return "No civilization abilities found."
    return "\n".join(lines)


def narrate_deal_options(opts: lq.DealOptions) -> str:
    lines = [
        f"Trade options with {opts.other_civ_name} (player {opts.other_player_id}):"
    ]
    lines.append("\nEconomy:")
    lines.append(
        f"  Our gold: {opts.our_gold} ({opts.our_gpt:+d}/turn) | Favor: {opts.our_favor}"
    )
    lines.append(
        f"  Their gold: {opts.their_gold} ({opts.their_gpt:+d}/turn) | Favor: {opts.their_favor}"
    )
    if opts.our_luxuries or opts.our_strategics:
        lines.append("\nOur tradeable resources:")
        if opts.our_luxuries:
            lines.append(f"  Luxuries: {', '.join(opts.our_luxuries)}")
        if opts.our_strategics:
            lines.append(f"  Strategics: {', '.join(opts.our_strategics)}")
    if opts.their_luxuries or opts.their_strategics:
        lines.append("\nTheir tradeable resources:")
        if opts.their_luxuries:
            lines.append(f"  Luxuries: {', '.join(opts.their_luxuries)}")
        if opts.their_strategics:
            lines.append(f"  Strategics: {', '.join(opts.their_strategics)}")
    if opts.our_cities:
        lines.append(f"\nOur cities ({len(opts.our_cities)}):")
        for c in opts.our_cities:
            cap = " (CAPITAL)" if c.is_capital else ""
            lines.append(f"  {c.name} (id={c.city_id}, pop {c.population}){cap}")
    if opts.their_cities:
        lines.append(f"\nTheir cities ({len(opts.their_cities)}):")
        for c in opts.their_cities:
            cap = " (CAPITAL)" if c.is_capital else ""
            lines.append(f"  {c.name} (id={c.city_id}, pop {c.population}){cap}")
    lines.append("\nAgreements:")
    ob_status = "active" if opts.has_open_borders else "not active (available)"
    lines.append(f"  Open borders: {ob_status}")
    if opts.current_alliance:
        lines.append(f"  Alliance: {opts.current_alliance} (active)")
    elif opts.alliance_eligible:
        lines.append(
            "  Alliance: eligible (MILITARY, RESEARCH, CULTURAL, ECONOMIC, RELIGIOUS)"
        )
    else:
        lines.append(
            "  Alliance: not eligible (requires declared friendship + Diplomatic Service civic)"
        )
    return "\n".join(lines)

def narrate_city_states(status: lq.EnvoyStatus) -> str:
    lines = [f"Envoy tokens available: {status.tokens_available}"]
    if not status.city_states:
        lines.append("No known city-states.")
    else:
        lines.append(f"\n{len(status.city_states)} known city-states:")
        for cs in status.city_states:
            suz = f" (Suzerain: {cs.suzerain_name})" if cs.suzerain_id >= 0 else ""
            can = (
                " [can send]"
                if cs.can_send_envoy and status.tokens_available > 0
                else ""
            )
            war = " [AT WAR with us]" if cs.at_war else ""
            levy = ""
            if cs.levy_turns_left >= 0:
                levy = f" [military levied, {cs.levy_turns_left} turns left]"
            elif cs.can_levy:
                levy = f" [can levy military: {cs.levy_cost} gold]"
            lines.append(
                f"  {cs.name} ({cs.city_state_type}) — {cs.envoys_sent} envoys{suz}{can}{war}{levy} [player {cs.player_id}]"
            )
            if cs.other_envoys is not None:
                others = (
                    ", ".join(f"{name} {n}" for name, n in cs.other_envoys)
                    or "none"
                )
                lines.append(f"    Other civs' envoys: {others}")
            if cs.suzerain_bonus:
                lines.append(f"    Suzerain bonus: {cs.suzerain_bonus}")
    if status.tokens_available > 0:
        lines.append("\nUse send_envoy to send an envoy.")
    if any(cs.can_levy for cs in status.city_states):
        lines.append(
            "Use levy_military(city_state_player_id) to take control of a"
            " city-state's military units for a number of turns."
        )
    return "\n".join(lines)


def narrate_pantheon_status(status: lq.PantheonStatus) -> str:
    lines = []
    if status.has_pantheon:
        lines.append(
            f"Pantheon: {status.current_belief_name} ({status.current_belief})"
        )
        lines.append(f"Faith: {status.faith_balance:.0f}")
    else:
        lines.append(f"No pantheon selected. Faith: {status.faith_balance:.0f}")
        if status.available_beliefs:
            lines.append(f"\n{len(status.available_beliefs)} available beliefs:")
            for b in status.available_beliefs:
                lines.append(f"  {b.name} ({b.belief_type}): {b.description}")
            lines.append("\nUse choose_pantheon(belief_type) to found a pantheon.")
        else:
            lines.append("No beliefs available (all taken or insufficient faith).")
    return "\n".join(lines)


def narrate_religion_founding_status(status: lq.ReligionFoundingStatus) -> str:
    lines = []
    if status.pantheon_name:
        pantheon_line = f"Pantheon: {status.pantheon_name} ({status.pantheon_type})"
    elif status.pantheon_index >= 0:
        # The query did not resolve the belief row; keep the raw index.
        pantheon_line = f"Pantheon: index {status.pantheon_index} (name lookup failed)"
    else:
        pantheon_line = "No pantheon selected."
    for w in status.warnings:
        lines.append(f"WARNING: {w}")
    if status.has_religion:
        lines.append(f"Religion: {status.religion_name} ({status.religion_type})")
        lines.append(f"Faith: {status.faith_balance:.0f}")
        lines.append(pantheon_line)
        lines.append("You have already founded a religion.")
        if status.own_beliefs:
            lines.append("Its beliefs:")
            for b in status.own_beliefs:
                cls = b.belief_class.replace("BELIEF_CLASS_", "").title()
                lines.append(f"  [{cls}] {b.name} ({b.belief_type}): {b.description}")
    else:
        lines.append(f"No religion founded. Faith: {status.faith_balance:.0f}")
        lines.append(pantheon_line)

        if status.available_religions:
            lines.append(f"\nAvailable religions ({len(status.available_religions)}):")
            for rtype, rname in status.available_religions:
                lines.append(f"  {rname} ({rtype})")

        for cls_name, beliefs in status.beliefs_by_class.items():
            short = cls_name.replace("BELIEF_CLASS_", "").title()
            lines.append(f"\n{short} beliefs ({len(beliefs)}):")
            for b in beliefs:
                lines.append(f"  {b.name} ({b.belief_type}): {b.description}")

        if status.available_religions and status.beliefs_by_class:
            lines.append(
                "\nUse found_religion(religion_type, follower_belief, founder_belief) "
                "after your Great Prophet has activated on a Holy Site."
            )
    return "\n".join(lines)


def narrate_dedications(status: lq.DedicationStatus) -> str:
    era_names = {
        0: "Ancient",
        1: "Classical",
        2: "Medieval",
        3: "Renaissance",
        4: "Industrial",
        5: "Modern",
        6: "Atomic",
        7: "Information",
    }
    era_name = era_names.get(status.era, f"Era {status.era}")
    lines = [
        f"{status.age_type} Age — {era_name} Era",
        f"Era Score: {status.era_score} (Dark Age: below {status.dark_threshold}, Golden Age: {status.golden_threshold} or more)",
    ]
    if status.active:
        lines.append(f"\nActive dedications: {', '.join(status.active)}")
    if status.selections_allowed > 0:
        lines.append(f"\n{status.selections_allowed} dedication(s) to choose:")
        for c in status.choices:
            desc = (
                c.golden_desc
                if status.age_type in ("Golden", "Heroic")
                else (c.dark_desc if status.age_type == "Dark" else c.normal_desc)
            )
            lines.append(f"  [{c.index}] {c.name}: {desc}")
        lines.append("\nUse choose_dedication(dedication_index=N) to select.")
    elif not status.active:
        lines.append("\nNo dedications available or required.")
    return "\n".join(lines)


def narrate_district_advisor(
    placements: list[lq.DistrictPlacement], district_type: str
) -> str:
    if not placements:
        return f"No valid placement tiles for {district_type}."
    lines = [f"{district_type} placement options ({len(placements)} tiles):"]
    for i, p in enumerate(placements, 1):
        adj_parts = [f"{v} {k}" for k, v in p.adjacency.items()]
        adj_str = ", ".join(adj_parts) if adj_parts else "no adjacency"
        lines.append(
            f"  #{i} ({p.x},{p.y}) Adj: +{p.total_adjacency} ({adj_str}) — {p.terrain_desc}"
        )
    return "\n".join(lines)


def narrate_wonder_advisor(
    placements: list[lq.WonderPlacement], wonder_name: str
) -> str:
    if not placements:
        return f"No valid placement tiles for {wonder_name} in this city."
    short_name = wonder_name.replace("BUILDING_", "").replace("_", " ").title()
    lines = [f"{wonder_name} placement options ({len(placements)} tiles):"]
    for i, p in enumerate(placements, 1):
        # Build terrain description
        terrain = p.terrain.replace("TERRAIN_", "").replace("_", " ").lower()
        feat = ""
        if p.feature != "none":
            feat = " " + p.feature.replace("FEATURE_", "").replace("_", " ").lower()
        tags = []
        if p.has_river:
            tags.append("river")
        if p.is_coastal:
            tags.append("coastal")
        tag_str = f" [{', '.join(tags)}]" if tags else ""
        warn_parts = []
        if p.improvement != "none":
            imp = p.improvement.replace("IMPROVEMENT_", "").replace("_", " ").lower()
            warn_parts.append(f"⚠ REMOVES {imp}")
        if p.resource != "none":
            res = p.resource.replace("RESOURCE_", "").replace("_", " ").lower()
            warn_parts.append(f"⚠ DISPLACES {res}")
        warn_str = f" — {', '.join(warn_parts)}" if warn_parts else ""
        prefix = "!!" if warn_parts else "  "
        lines.append(
            f"{prefix} #{i} ({p.x},{p.y}) {terrain}{feat}{tag_str}"
            f" — score:{p.displacement_score}{warn_str}"
        )
    best = placements[0]
    lines.append(f"\nRecommended: ({best.x},{best.y}) — lowest displacement")
    lines.append(
        f'Use: set_city_production(city_id=<id>, item_type="BUILDING",'
        f' item_name="{wonder_name}", target_x={best.x}, target_y={best.y})'
    )
    return "\n".join(lines)


def narrate_purchasable_tiles(tiles: list[lq.PurchasableTile]) -> str:
    if not tiles:
        return "No purchasable tiles."
    lines = [f"{len(tiles)} purchasable tiles:"]
    for t in tiles:
        res_str = ""
        if t.resource:
            cls_tag = {"strategic": "*", "luxury": "+", "bonus": ""}.get(
                t.resource_class or "", ""
            )
            res_str = f" [{t.resource}{cls_tag}]"
        lines.append(f"  ({t.x},{t.y}): {t.cost}g — {t.terrain}{res_str}")
    return "\n".join(lines)


def narrate_great_people(gp: list[lq.GreatPersonInfo]) -> str:
    if not gp:
        return "No Great People in timeline."
    lines = [f"{len(gp)} Great People:"]
    for g in gp:
        progress = f"{g.player_points}/{g.cost}"
        recruit_tag = " [CAN RECRUIT]" if g.can_recruit else ""
        entry = f"  {g.class_name}: {g.individual_name} ({g.era_name}) — {g.claimant} — your points: {progress}{recruit_tag}"
        if g.ability:
            entry += f"\n    Ability: {g.ability}"
        # Show patronize costs (skip INT_MAX values which mean unavailable)
        costs = []
        if 0 < g.gold_cost < 2_000_000_000:
            costs.append(f"{g.gold_cost}g")
        if 0 < g.faith_cost < 2_000_000_000:
            costs.append(f"{g.faith_cost}f")
        if costs:
            entry += f"\n    Patronize: {' / '.join(costs)}"
        entry += f"\n    (individual_id: {g.individual_id})"
        lines.append(entry)
    return "\n".join(lines)


def narrate_gp_advisor(result: lq.GPAdvisorResult) -> str:
    district_short = (
        result.target_district.replace("DISTRICT_", "").replace("_", " ").title()
    )
    class_short = (
        result.gp_class.replace("GREAT_PERSON_CLASS_", "").replace("_", " ").title()
    )
    lines = [
        f"Best activation cities for {result.gp_name} ({class_short} -> {district_short}):"
    ]
    if result.charges > 0:
        lines[0] += f" [{result.charges} charge(s)]"
    if not result.cities:
        lines.append("  No cities with a completed matching district found.")
        return "\n".join(lines)
    # Sort: can_activate first, then by city_yield descending
    ranked = sorted(result.cities, key=lambda c: (not c.can_activate, -c.city_yield))
    for i, c in enumerate(ranked, 1):
        status = "CAN ACTIVATE" if c.can_activate else f"needs move (dist {c.distance})"
        yield_str = f", yield {c.city_yield}" if c.city_yield > 0 else ""
        slots_str = ""
        if c.slots_free >= 0:
            slots_str = f", {c.slots_free}/{c.slots_total} great work slots free"
        lines.append(
            f"  {i}. {c.city_name} ({c.district_x},{c.district_y}) — {status}{yield_str}{slots_str}"
        )
    return "\n".join(lines)


def narrate_religion_status(rs: lq.ReligionStatus) -> str:
    if not rs.cities and not rs.summary and not rs.religions and not rs.warnings:
        return "No religion data available."
    lines: list[str] = []
    # Founded religions and their beliefs (ours first)
    if rs.religions:
        lines.append("Founded Religions:")
        for rel in rs.religions:
            who = "OURS" if rel.is_ours else f"founded by {rel.founder_name}"
            lines.append(f"  {rel.religion_name} ({who})")
            if not rel.beliefs:
                lines.append("    (no beliefs chosen yet)")
            for b in rel.beliefs:
                cls = b.belief_class.replace("BELIEF_CLASS_", "").title()
                lines.append(f"    [{cls}] {b.name}: {b.description}")
    for w in rs.warnings:
        lines.append(f"WARNING: {w}")
    # Summary — religious victory proximity
    if rs.summary:
        if lines:
            lines.append("")
        lines.append("Religious Victory Tracker:")
        for s in sorted(rs.summary, key=lambda s: -s.civs_with_majority):
            warning = ""
            if s.civs_with_majority >= s.total_majors:
                warning = " !! VICTORY ACHIEVED"
            elif s.civs_with_majority >= s.total_majors - 1:
                warning = " !! IMMINENT"
            lines.append(
                f"  {s.religion_name}: majority in {s.civs_with_majority}/{s.total_majors} civilizations{warning}"
            )
    # Per-civ city breakdown
    if rs.cities:
        by_civ: dict[str, list[lq.CityReligionInfo]] = {}
        for c in rs.cities:
            by_civ.setdefault(c.civ_name, []).append(c)
        lines.append("")
        for civ_name, cities in by_civ.items():
            lines.append(f"{civ_name}:")
            for c in cities:
                follower_str = ""
                if c.followers:
                    parts = [f"{name}:{count}" for name, count in c.followers.items()]
                    follower_str = f" ({', '.join(parts)})"
                lines.append(
                    f"  {c.city_name} (pop {c.population}) — {c.majority_religion}{follower_str}"
                )
    return "\n".join(lines)


def narrate_trade_routes(status: lq.TradeRouteStatus) -> str:
    lines = [f"Trade Routes: {status.active_count}/{status.capacity} active"]
    on_route = [t for t in status.traders if t.on_route]
    idle = [t for t in status.traders if not t.on_route]
    if on_route:
        lines.append(f"\nOn route ({len(on_route)}):")
        for t in on_route:
            origin = t.route_origin or "?"
            dest = t.route_dest or "?"
            # Owner label
            if t.is_domestic:
                label = "Domestic"
            elif t.is_city_state:
                label = "City-State"
            else:
                label = t.route_owner or "?"
            parts = [f"  Trader (id:{t.unit_id}) {origin} -> {dest} ({label})"]
            # Yields
            yields = []
            if t.origin_yields:
                yields.append(t.origin_yields)
            if t.dest_yields:
                yields.append(f"-> dest: {t.dest_yields}")
            if yields:
                parts.append(" | " + " ".join(yields))
            # Flags
            flags = []
            if t.has_quest:
                flags.append("[QUEST]")
            if t.pressure_out > 0 and t.religion_out:
                flags.append(f"{t.religion_out} -> {t.pressure_out}")
            if t.pressure_in > 0 and t.religion_in:
                flags.append(f"{t.religion_in} <- {t.pressure_in}")
            if flags:
                parts.append(" | " + " ".join(flags))
            lines.append("".join(parts))
    if idle:
        lines.append(f"\nIdle ({len(idle)}):")
        for t in idle:
            lines.append(
                f"  Trader (id:{t.unit_id}) at ({t.x},{t.y}) — idle, can make_trade_route"
                f" or unit_action(unit_id, UNITOPERATION_TELEPORT_TO_CITY, x, y)"
            )
    if not status.traders:
        lines.append("\nNo trader units.")
    free_slots = status.capacity - status.active_count
    if free_slots > 0:
        lines.append(f"\n{free_slots} free route slot(s) — build/buy a Trader to fill.")
    if status.ghost_count > 0:
        engine_total = status.active_count + status.ghost_count
        lines.append(
            f"\nWARNING: {status.ghost_count} ghost route record(s) in engine "
            f"(engine reports {engine_total}, only {status.active_count} have living traders)."
        )
    return "\n".join(lines)


def narrate_trade_destinations(dests: list[lq.TradeDestination]) -> str:
    if not dests:
        return "No valid trade route destinations. Check that your trader is in a city and has moves."
    domestic = [d for d in dests if d.is_domestic]
    foreign = [d for d in dests if not d.is_domestic]
    lines = [f"{len(dests)} trade route destinations:"]

    def _fmt_dest(d: lq.TradeDestination, show_owner: bool = False) -> str:
        owner = f" ({d.owner_name})" if show_owner and d.owner_name else ""
        parts = [f"  {d.city_name}{owner} at ({d.x},{d.y})"]
        # Yields
        yields = []
        if d.origin_yields:
            yields.append(d.origin_yields)
        if d.dest_yields:
            yields.append(f"-> dest: {d.dest_yields}")
        if yields:
            parts.append(" | " + " ".join(yields))
        # Flags
        flags = []
        if d.has_quest:
            flags.append("[QUEST]")
        if d.has_trading_post:
            flags.append("Trading Post")
        if d.pressure_out > 0 and d.religion_out:
            flags.append(f"{d.religion_out} -> {d.pressure_out}")
        if d.pressure_in > 0 and d.religion_in:
            flags.append(f"{d.religion_in} <- {d.pressure_in}")
        if flags:
            parts.append(" | " + " ".join(flags))
        return "".join(parts)

    if domestic:
        lines.append("\nDomestic (food + production to destination):")
        for d in domestic:
            lines.append(_fmt_dest(d))
    if foreign:
        lines.append("\nInternational (gold to origin):")
        for d in foreign:
            lines.append(_fmt_dest(d, show_owner=True))
    # Summarize city-state quests
    quest_cs = [d.city_name for d in dests if d.has_quest]
    if quest_cs:
        lines.append(
            f"\nCity-state quests (send trade route for envoy): {', '.join(quest_cs)}"
        )
    lines.append("\nUse unit_action with action='trade_route', target_x=X, target_y=Y")
    return "\n".join(lines)


def narrate_world_congress(status: lq.WorldCongressStatus) -> str:
    lines = []

    # Agents cannot vote (see the World Congress notes in end_turn.py): the
    # section says when the session is and what it decided.
    if status.is_in_session:
        lines.append(
            "World Congress: in session. You cannot vote; the session is "
            "closed automatically when you call end_turn()."
        )
    # Before the congress exists the engine's counter is meaningless.
    elif status.first_session_era:
        lines.append(
            "World Congress: not convened yet. The first session is held in "
            f"the {status.first_session_era}."
        )
    # The engine's counter is one lower than the number the game's own
    # button shows; 0 means the session opens when this turn ends.
    elif status.turns_until_next > 0:
        lines.append(
            f"World Congress: next session in {status.turns_until_next + 1} turns"
        )
    elif status.turns_until_next == 0:
        lines.append(
            "World Congress: the session is held at the end of this turn, "
            "after all players have moved. You cannot vote: the game's "
            "built-in AI casts your civ's votes and may spend your favor on "
            "them (favor spent on a vote that loses is refunded). The "
            "resolutions are not known in advance; the outcome is listed "
            "here next turn."
        )
    else:
        lines.append("World Congress: no session scheduled")
    lines.append(f"Favor: {status.favor}")

    if status.resolutions and status.is_in_session:
        lines.append("")
        lines.append("Resolutions being voted on:")
        for r in status.resolutions:
            lines.append(f"  {r.name}")
            if r.effect_a:
                lines.append(f"    Option A: {r.effect_a}")
            if r.effect_b:
                lines.append(f"    Option B: {r.effect_b}")
    elif status.resolutions:
        lines.append("")
        lines.append("Resolutions in effect:")
        for r in status.resolutions:
            outcome = "A" if r.winner == 0 else "B" if r.winner == 1 else "?"
            effect = (
                r.effect_a if r.winner == 0 else r.effect_b if r.winner == 1 else ""
            )
            chosen = f" ({r.chosen_thing})" if r.chosen_thing else ""
            lines.append(f"  {r.name}: option {outcome}{chosen}: {effect}")
            for v in r.votes:
                target = f", {v.target}" if v.target else ""
                lines.append(
                    f"    {v.player_name}: {v.votes} vote(s) for "
                    f"{v.option_label}{target}"
                )

    if status.proposals:
        lines.append("\nProposals:")
        for p in status.proposals:
            lines.append(f"  {p.sender_name} -> {p.target_name}: {p.description}")

    return "\n".join(lines)


def narrate_victory_progress(vp: lq.VictoryProgress) -> str:
    if not vp.players:
        return "No victory data available."

    lines = ["=== VICTORY PROGRESS ==="]

    # Which victory types are enabled? Empty set = all (backwards compat).
    ev = vp.enabled_victories
    all_enabled = not ev  # empty = legacy / all enabled

    if not all_enabled:
        enabled_names = []
        vname_map = {
            "VICTORY_TECHNOLOGY": "Science",
            "VICTORY_CONQUEST": "Domination",
            "VICTORY_CULTURE": "Culture",
            "VICTORY_RELIGIOUS": "Religious",
            "VICTORY_DIPLOMATIC": "Diplomatic",
        }
        for vt in [
            "VICTORY_TECHNOLOGY",
            "VICTORY_CONQUEST",
            "VICTORY_CULTURE",
            "VICTORY_RELIGIOUS",
            "VICTORY_DIPLOMATIC",
        ]:
            if vt in ev:
                enabled_names.append(vname_map[vt])
        disabled = [v for k, v in vname_map.items() if k not in ev]
        lines.append(f"\nEnabled: {', '.join(enabled_names)}")
        if disabled:
            lines.append(f"Disabled: {', '.join(disabled)}")
    lines.append("")

    # Our player is the one the query ran for. Never guess from list order:
    # in a shared game the first listed civ is the human, not the agent.
    us = next((p for p in vp.players if p.player_id == vp.our_player_id), None)

    # --- Science Victory ---
    if all_enabled or "VICTORY_TECHNOLOGY" in ev:
        lines.append("SCIENCE VICTORY (launch 4 space projects = 50 VP)")
        sci_sorted = sorted(
            vp.players, key=lambda p: (p.science_vp, p.techs_researched), reverse=True
        )
        for p in sci_sorted:
            marker = " <--" if us and p.player_id == us.player_id else ""
            sp_info = ""
            if p.spaceports > 0 or p.space_progress:
                sp_info = f" | {p.spaceports} spaceport(s) [{p.space_progress}]"
            lines.append(
                f"  {p.name}: {p.science_vp}/{p.science_vp_needed} VP | {p.techs_researched} techs{sp_info}{marker}"
            )

        if vp.space_projects:
            lines.append("")
            lines.append("  YOUR SPACE PROJECT CHAIN:")
            for sp in vp.space_projects:
                icons = {
                    "completed": "[DONE]",
                    "building": "[>>>]",
                    "ready": "[READY]",
                    "unlocked": "[UNLOCKED]",
                    "available": "[READY]",  # legacy compat
                    "locked": "[LOCKED]",
                }
                icon = icons.get(sp.status, sp.status.upper())
                detail = f"    {icon} {sp.name}"
                if sp.status == "building":
                    detail += f" -- {sp.progress_pct}% ({sp.turns_remaining} turns) in {sp.city_name}"
                if sp.status == "unlocked":
                    detail += " -- tech done, but need to complete prior projects first or build a Spaceport"
                if sp.status == "locked":
                    tech_status = "HAVE" if sp.has_tech else "NEED"
                    tech_name = (
                        sp.tech_prereq.replace("TECH_", "").replace("_", " ").title()
                    )
                    detail += f" -- requires {tech_name} ({tech_status})"
                if sp.cost > 0 and sp.status != "completed":
                    detail += f" [cost: {sp.cost}]"
                lines.append(detail)

    # --- Domination Victory ---
    if all_enabled or "VICTORY_CONQUEST" in ev:
        lines.append("")
        lines.append("DOMINATION (own all original capitals)")
        for p in vp.players:
            holds = vp.capitals_held.get(p.name, True)
            if holds is None:
                status = "no capital founded yet"
            else:
                status = "holds own capital" if holds else "CAPITAL LOST"
            marker = " <--" if us and p.player_id == us.player_id else ""
            lines.append(
                f"  {p.name}: {status} | military {p.military_strength}{marker}"
            )

    # --- Culture Victory ---
    if all_enabled or "VICTORY_CULTURE" in ev:
        lines.append("")
        lines.append("CULTURE (your tourists > every civ's domestic tourists)")
        if us:
            lines.append(f"  Our domestic tourists: {us.staycationers}")
            for name, our_tourists in vp.our_tourists_from.items():
                their_dom = vp.their_staycationers.get(name, 0)
                gap = their_dom - our_tourists
                status = "DOMINANT" if gap <= 0 else f"need {gap} more"
                lines.append(
                    f"  vs {name}: {our_tourists}/{their_dom} tourists ({status})"
                )

    # --- Religious Victory ---
    if all_enabled or "VICTORY_RELIGIOUS" in ev:
        lines.append("")
        slots_str = (
            f" — slots: {vp.religions_founded}/{vp.religions_max}"
            if vp.religions_max > 0
            else ""
        )
        lines.append(f"RELIGION (your religion majority in all civs{slots_str})")
        for p in vp.players:
            rel = vp.religion_majority.get(p.name, "none")
            rel_short = (
                rel.replace("RELIGION_", "").title() if rel != "none" else "none"
            )
            founded_name = vp.religion_founded_names.get(p.name)
            founded = f" (FOUNDED: {founded_name})" if founded_name else ""
            marker = " <--" if us and p.player_id == us.player_id else ""
            lines.append(
                f"  {p.name}: majority={rel_short}{founded} | {p.religion_cities} cities converted{marker}"
            )
        if vp.religions_max > 0 and vp.religions_founded >= vp.religions_max:
            lines.append(
                f"  !! All {vp.religions_max} religion slots filled — no more Great Prophets available"
            )

    # --- Diplomatic Victory ---
    if all_enabled or "VICTORY_DIPLOMATIC" in ev:
        lines.append("")
        lines.append("DIPLOMATIC (20 VP from World Congress)")
        diplo_sorted = sorted(vp.players, key=lambda p: p.diplomatic_vp, reverse=True)
        for p in diplo_sorted:
            marker = " <--" if us and p.player_id == us.player_id else ""
            lines.append(f"  {p.name}: {p.diplomatic_vp}/20 VP{marker}")

    # --- Score Victory (always shown as fallback context) ---
    lines.append("")
    lines.append("SCORE (highest at turn 500)")
    score_sorted = sorted(vp.players, key=lambda p: p.score, reverse=True)
    for p in score_sorted:
        marker = " <--" if us and p.player_id == us.player_id else ""
        lines.append(f"  {p.name}: {p.score}{marker}")

    # --- Rival Intelligence (met civs only) ---
    lines.append("")
    lines.append("RIVAL INTELLIGENCE (met civilizations)")
    for p in sorted(vp.players, key=lambda p: p.score, reverse=True):
        if us and p.player_id == us.player_id:
            continue  # we are not our own rival
        lines.append(
            f"  {p.name}: {p.num_cities} cities | "
            f"Sci {p.science_yield:.0f} Cul {p.culture_yield:.0f} Gold {p.gold_yield:+.0f} | "
            f"Mil {p.military_strength}"
        )

    # --- Demographics (all civilizations, anonymized) ---
    if vp.demographics:
        lines.append("")
        lines.append("DEMOGRAPHICS (all civilizations)")
        label_map = {
            "Population": "Population",
            "Soldiers": "Soldiers",
            "CropYield": "Crop Yield",
            "GNP": "GNP",
            "Land": "Land",
            "Goods": "Goods",
        }
        for key in ["Population", "Soldiers", "CropYield", "GNP", "Land", "Goods"]:
            d = vp.demographics.get(key)
            if d:
                label = label_map.get(key, key)
                lines.append(
                    f"  {label:12s} Rank {d.rank} | "
                    f"Ours: {d.value:.0f} | Best: {d.best:.0f} | "
                    f"Avg: {d.average:.1f} | Worst: {d.worst:.0f}"
                )

    return "\n".join(lines)
def narrate_notifications(notifs: list[lq.GameNotification]) -> str:
    if not notifs:
        return "No active notifications."

    action_required = [n for n in notifs if n.is_action_required]
    info_notifs = [n for n in notifs if not n.is_action_required]

    lines = []
    if action_required:
        lines.append(f"== Action Required ({len(action_required)}) ==")
        for n in action_required:
            hint = f"  -> Use: {n.resolution_hint}" if n.resolution_hint else ""
            loc = f" at ({n.x},{n.y})" if n.x >= 0 else ""
            lines.append(f"  * {n.message}{loc}{hint}")

    if info_notifs:
        if lines:
            lines.append("")
        lines.append(f"== Notifications ({len(info_notifs)}) ==")
        for n in info_notifs:
            hint = f"  -> {n.resolution_hint}" if n.resolution_hint else ""
            loc = f" at ({n.x},{n.y})" if n.x >= 0 else ""
            # The title alone often says too little ("Wonder Completed");
            # the summary says what happened. A notification with a hint is
            # a to-do item whose summary only repeats the title.
            detail = ""
            if n.summary and n.summary != n.message and not n.resolution_hint:
                detail = f": {n.summary}"
            lines.append(f"  - {n.message}{detail}{loc}{hint}")

    return "\n".join(lines)
