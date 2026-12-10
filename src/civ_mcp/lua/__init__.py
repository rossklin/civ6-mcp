"""Lua code builders and response parsers for Civ 6 game state.

Each domain has:
- build_*_query() -> str: returns Lua code to execute via FireTuner
- parse_*_response() -> dataclass: parses pipe-delimited output lines

All queries use print() for output (not return) and terminate with ---END---.
Output format: pipe-delimited fields, one entity per line.

This package re-exports all public symbols so that::

    from civ_mcp import lua as lq
    lq.build_units_query()
    lq.UnitInfo(...)

works identically to the old monolithic ``lua_queries`` module.
"""

# Re-export helpers & sentinel
from civ_mcp.lua._helpers import SENTINEL  # noqa: F401
from civ_mcp.lua.espionage import (  # noqa: F401
    build_spies_query,
    build_spy_escape_route,
    parse_spies_response,
)
from civ_mcp.lua.cities import (  # noqa: F401
    build_city_attack,
    build_city_yield_focus_query,
    build_produce_item,
    build_cities_query,
    build_purchase_item,
    build_resolve_city_capture,
    build_set_yield_focus,
    build_verify_production,
    parse_city_snapshot_response,
)
from civ_mcp.lua.district_strikes import (  # noqa: F401
    build_district_strikes_query,
    parse_district_strikes_response,
)
from civ_mcp.lua.diplomacy import (  # noqa: F401
    build_check_diplo_action_validity,
    build_check_proposal_eligibility,
    build_check_war_state,
    build_deal_options_query,
    build_diplomacy_choices_query,
    build_diplomacy_respond,
    build_diplomacy_session_query,
    build_diplo_state_watch_query,
    build_form_alliance,
    build_own_abilities_query,
    build_pending_deals_query,
    build_propose_peace,
    build_propose_trade,
    log_deal_duration_warnings,
    build_respond_to_deal,
    build_send_diplo_action,
    build_war_close_session,
    parse_deal_options_response,
    parse_diplomacy_sessions,
    parse_own_abilities_response,
    parse_pending_deals_response,
)
from civ_mcp.lua.congress import (  # noqa: F401
    build_congress_session_check,
    build_congress_submit,
    build_congress_vote,
    build_seat_turn_active,
    build_world_congress_query,
    parse_congress_session_check,
    parse_seat_turn_active,
    parse_world_congress_response,
)
from civ_mcp.lua.economy import (  # noqa: F401
    build_make_trade_route,
    build_trade_capacity_check,
    build_trade_destinations_query,
    build_trade_routes_query,
    parse_trade_destinations_response,
    parse_trade_routes_response,
)
from civ_mcp.lua.great_people import (  # noqa: F401
    build_gp_advisor_query,
    build_great_people_query,
    build_patronize_great_person,
    build_recruit_great_person,
    build_reject_great_person,
    parse_gp_advisor_response,
    parse_great_people_response,
)
from civ_mcp.lua.governance import (  # noqa: F401
    build_appoint_governor,
    build_assign_governor,
    build_change_government,
    build_choose_dedication,
    build_city_state_op,
    build_city_state_status,
    build_city_states_query,
    parse_city_state_status,
    build_dedications_query,
    build_governors_query,
    build_policies_query,
    build_promote_governor,
    build_send_envoy,
    build_set_policies,
    parse_city_states_response,
    parse_dedications_response,
)
from civ_mcp.lua.map import (  # noqa: F401
    build_describe_tiles_query,
    build_district_advisor_query,
    build_map_query,
    build_empire_resources_query,
    build_found_city,
    build_global_settle_scan,
    build_ownership_delta,
    build_purchasable_tiles_query,
    build_purchase_tile,
    build_settle_advisor_query,
    build_static_map_dump,
    build_stockpile_query,
    build_strategic_map_query,
    build_verify_city_at,
    build_wonder_advisor_query,
    parse_described_tiles,
    parse_district_advisor_response,
    parse_empire_resources_response,
    parse_ownership_delta,
    parse_purchasable_tiles_response,
    parse_settle_advisor_response,
    parse_static_map_dump,
    parse_stockpile_response,
    parse_strategic_map_response,
    parse_verify_city_at,
    parse_wonder_advisor_response,
)

# Re-export all models
from civ_mcp.lua.models import (  # noqa: F401
    AgentExtras,
    AttackOutcome,
    AttackTarget,
    BuilderInfo,
    BuilderTask,
    CityRow,
    DiarySnapshot,
    BeliefInfo,
    CityReligionInfo,
    CitySnapshot,
    CityStateInfo,
    CombatEstimate,
    DistrictStrike,
    CongressProposal,
    CongressResolution,
    CongressVote,
    DealItem,
    DealOptions,
    DedicationChoice,
    DedicationStatus,
    DemographicEntry,
    DistrictPlacement,
    EnvoyStatus,
    FogBoundary,
    GameNotification,
    GameOverStatus,
    GameOverview,
    GPAdvisorCity,
    GPAdvisorResult,
    GreatPersonInfo,
    GameEffect,
    OwnershipDelta,
    OwnedResource,
    OwnAbilities,
    PantheonStatus,
    PendingDeal,
    PlayerRow,
    PromotionOption,
    PurchasableTile,
    ReligionBeliefOption,
    ReligionFoundingStatus,
    ReligionInfo,
    ReligionStatus,
    ReligionSummary,
    ResourceStockpile,
    RivalSnapshot,
    ScoreEntry,
    SettleCandidate,
    SpyInfo,
    StaticMapDump,
    StaticMapTile,
    StrategicMapData,
    ThreatInfo,
    TradeableCity,
    TradeDestination,
    TraderInfo,
    TradeRouteStatus,
    TraitInfo,
    TurnEvent,
    TurnSnapshot,
    UnclaimedResource,
    UnitActionInfo,
    UnitInfo,
    UnitUpgradeInfo,
    UniqueInfo,
    SpaceProject,
    VictoryPlayerProgress,
    VictoryProgress,
    WorldCongressStatus,
    WonderPlacement,
)
from civ_mcp.lua.notifications import (  # noqa: F401
    BLOCKING_TOOL_MAP,
    NOTIFICATION_TOOL_MAP,
    build_end_turn,
    build_end_turn_blocking_query,
    build_end_turn_probe,
    build_notifications_query,
    parse_end_turn_blocking,
    parse_end_turn_probe,
    parse_notifications_response,
)

# --- Domain module re-exports ---
from civ_mcp.lua.overview import (  # noqa: F401
    build_diary_full_query,
    build_gameover_check,
    build_overview_query,
    build_rival_snapshot_query,
    parse_diary_full_response,
    parse_gameover_response,
    parse_overview_response,
    parse_rival_snapshot_response,
)
from civ_mcp.lua.religion import (  # noqa: F401
    build_choose_pantheon,
    build_found_religion,
    build_pantheon_status_query,
    build_religion_beliefs_query,
    build_religion_status_query,
    parse_pantheon_status_response,
    parse_religion_beliefs_response,
    parse_religion_status_response,
)
from civ_mcp.lua.tech import (  # noqa: F401
    build_set_civic,
    build_set_civic_gamecore,
    build_set_research,
    build_set_research_gamecore,
)
from civ_mcp.lua.units import (  # noqa: F401
    build_attack_followup_query,
    build_attack_outcome_query,
    build_attack_unit,
    build_builder_tasks_query,
    build_capture_outcome_query,
    build_combat_estimate_query,
    parse_combat_estimate,
    build_fortify_remaining_units,
    build_pathing_estimate_query,
    WorldChanges,
    build_world_watch_query,
    parse_world_watch,
    build_move_unit,
    build_skip_remaining_units,
    build_skip_unit,
    build_fog_neighbor_query,
    build_foreign_units_query,
    build_threat_scan_query,
    build_unit_action,
    build_unit_position_query,
    build_units_query,
    diff_threats,
    parse_attack_outcome,
    parse_blocked_diagnostic,
    parse_builder_tasks,
    parse_capture_outcome,
    parse_fog_neighbor_response,
    parse_threat_scan_response,
    parse_units_response,
)
from civ_mcp.lua.effects import (  # noqa: F401
    MARK_ONLY as EFFECT_MARK_ONLY,
    build_effect_log_query,
    clean_game_text,
    format_effect,
    format_effects,
    parse_effect_log,
)
from civ_mcp.lua.victory import (  # noqa: F401
    build_victory_progress_query,
    build_victory_proximity_query,
    parse_victory_progress_response,
)
