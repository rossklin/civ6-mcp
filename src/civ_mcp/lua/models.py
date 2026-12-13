"""All dataclasses for Lua query responses and game state."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class ScoreEntry:
    player_id: int
    civ_name: str
    score: int


@dataclass
class RivalSnapshot:
    """Per-turn stats for a rival civ, for diary power curves."""

    id: int
    name: str
    score: int
    cities: int
    pop: int
    sci: float
    cul: float
    gold: float
    mil: int
    techs: int
    civics: int
    faith: float
    sci_vp: int
    diplo_vp: int
    stockpiles: dict[str, int] = field(default_factory=dict)


@dataclass
class PlayerRow:
    """One row per player per turn for diary JSONL (long format)."""

    pid: int
    civ: str
    leader: str
    is_agent: bool
    # Score & yields
    score: int
    cities: int
    pop: int
    science: float
    culture: float
    gold: float
    gold_per_turn: float
    faith: float
    faith_per_turn: float
    favor: int
    favor_per_turn: int
    # Military
    military: int = 0
    units_total: int = 0
    units_military: int = 0
    units_civilian: int = 0
    units_support: int = 0
    unit_composition: dict[str, int] = field(default_factory=dict)
    # Progress
    techs_completed: int = 0
    civics_completed: int = 0
    techs: list[str] = field(default_factory=list)
    civics: list[str] = field(default_factory=list)
    current_research: str = "NONE"
    current_civic: str = "NONE"
    # Infrastructure
    districts: int = 0
    wonders: int = 0
    great_works: int = 0
    territory: int = 0
    improvements: int = 0
    exploration_pct: int = 0
    # Governance
    era: str = ""
    era_score: int = 0
    age: str = "NORMAL"
    government: str = "NONE"
    policies: list[str] = field(default_factory=list)
    pantheon: str = "NONE"
    religion: str = "NONE"
    religion_beliefs: list[str] = field(default_factory=list)
    # Victory
    sci_vp: int = 0
    diplo_vp: int = 0
    tourism: int = 0
    staycationers: int = 0
    # Resources
    stockpiles: dict[str, int] = field(default_factory=dict)
    luxuries: dict[str, int] = field(default_factory=dict)
    religion_cities: int = 0


@dataclass
class CityRow:
    """One row per city per turn for diary JSONL."""

    pid: int
    city_id: int
    city: str
    pop: int
    food: float
    production: float
    gold: float
    science: float
    culture: float
    faith: float
    housing: float
    amenities: int
    amenities_needed: int
    districts: str  # comma-separated short names
    producing: str
    loyalty: float
    loyalty_per_turn: float


@dataclass
class AgentExtras:
    """Agent-only data not recorded for AI players."""

    diplo_states: dict[str, dict] = field(default_factory=dict)
    suzerainties: int = 0
    envoys_available: int = 0
    envoys_sent: dict[str, int] = field(default_factory=dict)
    gp_points: dict[str, int] = field(default_factory=dict)
    governors: list[dict] = field(default_factory=list)
    trade_capacity: int = 0
    trade_active: int = 0
    trade_domestic: int = 0
    trade_international: int = 0


@dataclass
class DiarySnapshot:
    """Complete per-turn diary snapshot — players, cities, agent extras."""

    players: list[PlayerRow] = field(default_factory=list)
    cities: list[CityRow] = field(default_factory=list)
    agent: AgentExtras = field(default_factory=AgentExtras)


@dataclass
class ReligionInfo:
    """Religion founded by a civilization."""

    player_id: int
    civ_name: str
    religion_name: str  # e.g. "Eastern Orthodoxy"


@dataclass
class GameOverview:
    turn: int
    player_id: int
    civ_name: str
    leader_name: str
    gold: float
    gold_per_turn: float
    science_yield: float
    culture_yield: float
    faith: float
    current_research: str
    current_civic: str
    num_cities: int
    num_units: int
    score: int = 0
    diplomatic_favor: int = 0
    favor_per_turn: int = 0
    faith_per_turn: float | None = None  # None when the query did not report it
    explored_land: int = 0
    total_land: int = 0
    rankings: list[ScoreEntry] | None = None
    # Religion slot tracking
    religions_founded: int = 0
    religions_max: int = 0
    our_religion: str | None = None  # religion name if we founded one
    founded_religions: list[ReligionInfo] | None = None
    # Era score tracking
    total_population: int = 0
    era_name: str = ""
    era_score: int = 0
    era_dark_threshold: int = 0
    era_golden_threshold: int = 0
    max_turns: int = 0  # 0 = unlimited / not set
    difficulty: str = ""  # e.g. "King", "Emperor"
    # Gold breakdown
    gold_income: float = 0.0  # gross gold yield before maintenance
    total_maintenance: float = 0.0  # total maintenance cost
    unit_maintenance: int = 0  # maintenance from units specifically
    # Unit type breakdown
    unit_breakdown: dict[str, int] | None = None  # e.g. {"Builder": 45}
    # Game speed
    game_speed: str = ""  # e.g. "GAMESPEED_QUICK"
    game_speed_name: str = ""  # e.g. "Quick"
    speed_cost_multiplier: int = 100  # 67 for Quick, 100 for Standard, etc.
    # Victory conditions (empty = all enabled)
    enabled_victories: set[str] = field(default_factory=set)


@dataclass
class AttackTarget:
    """One attackable enemy unit, with a pre-computed combat estimate.

    Populated in the units query so estimates are visible in the game state
    *before* attacking. The legacy bare ``"x,y"`` string form (no estimate)
    is still parsed: only ``x``/``y`` are set and the estimate fields stay 0.

    ``kind`` classifies the interaction: ``attack`` (default — military
    target with a damage estimate), ``capture`` (unescorted civilian; moving
    onto the tile captures it, no damage fields), ``displace`` (unescorted
    civilian that cannot be captured, such as a great person; moving onto
    the tile sends it back to its owner's nearest city), ``theological``
    (religious combat; dd/da are theological damage), or ``district`` (a
    hostile defensible district — city center, encampment; ``unit_type`` is
    the DISTRICT_* type, ``hp``/``hp_max`` the defense layer that takes
    damage (walls first, else district HP) and ``city`` the owning city's
    name). ``captures`` names a civilian stacked with the defender — a melee
    kill of the escort captures it. ``displaces`` names one that retreats to
    its owner's nearest city instead.
    """

    unit_type: str
    x: int
    y: int
    hp: int = 0
    est_damage_to_defender: int = 0
    est_damage_to_attacker: int = 0  # 0 for ranged (no counter-damage)
    is_ranged: bool = False
    is_kill: bool = False
    # The combat preview's modifier texts: all of them, and split by side
    # (the split is empty for a token that only carries the merged list).
    modifiers: list[str] = field(default_factory=list)
    attacker_modifiers: list[str] = field(default_factory=list)
    defender_modifiers: list[str] = field(default_factory=list)
    # Each side's strength in this fight (base plus modifiers), as the combat
    # preview shows it; None when the engine gave none.
    attacker_strength: int | None = None
    defender_strength: int | None = None
    # District targets with walls: estimated damage to the walls, which the
    # preview reports next to the damage to the district itself.
    wall_damage: int | None = None
    kind: str = "attack"
    captures: str = ""
    displaces: str = ""
    hp_max: int = 0  # district targets only
    city: str = ""  # district targets only: owning city's name
    # Promotion class of a unit target without the PROMOTION_CLASS_ prefix
    # ("MELEE", "ANTI_CAVALRY"); "" for districts and classless units.
    promotion_class: str = ""


@dataclass
class AttackOutcome:
    """True post-combat state, read from GameCore after an attack resolves."""

    attacker_hp: int
    attacker_max: int
    enemy_present: bool  # False when the target was killed or its city captured
    enemy_type: str = ""  # CAPTURED_CITY marks a captured city/district target
    enemy_hp: int = 0
    enemy_max: int = 0
    # Attacker's real position and distance to the target tile (-1 = unknown
    # or attacker gone). The attack Lua cannot read these: the position is
    # stale in InGame right after an attack-move order.
    attacker_x: int = -1
    attacker_y: int = -1
    attacker_dist: int = -1

@dataclass
class GameEffect:
    """One piece of feedback the game showed, read from effect_log.lua.

    ``kind`` is ``N`` (notification), ``S`` (auto-closing popup), ``F``
    (text floating over a tile) or ``P`` (a city completed its production,
    which the log words itself).
    """

    seq: int  # monotonic sequence assigned by the listener
    turn: int
    kind: str
    x: int  # tile of a floating text, -1 otherwise
    y: int
    text: str  # markup already removed
    detail: str = ""  # N: notification type name. F: the units on the tile.
    summary: str = ""  # N: the notification's longer text


@dataclass
class UnitActionInfo:
    """A unit action (UnitCommand/UnitOperation) the unit could perform.

    Emitted by the UACTION| lines of units.lua; consumed by narrate_units
    and the generic unit_action executor. ``disabled`` mirrors the UI's
    greyed-out buttons: the action is listed because the unit could ever
    do it, and ``reasons`` carries the engine's own failure strings (the
    greyed-button tooltip) explaining what prerequisite is missing.
    """

    action_id: str  # full DB id, e.g. "UNITCOMMAND_CONDEMN_HERETIC"
    category: str  # CategoryInUI: SPECIFIC, INPLACE, MOVE, BUILD, ATTACK, ...
    needs: str  # none | plot | unit | improvement | promotion | wmd
    detail: str = ""  # extras: "partners:<ids>" or "types:<wmd types>"
    disabled: bool = False
    reasons: list[str] = field(default_factory=list)


@dataclass
class UnitInfo:
    unit_id: int  # engine per-player unit ID (u:GetID()); owner is the local player
    name: str
    unit_type: str
    x: int
    y: int
    moves_remaining: float
    max_moves: float
    health: int
    max_health: int
    combat_strength: int = 0
    ranged_strength: int = 0
    # Bombard strength when that is what the unit's ranged attack uses (it
    # is higher than the ranged strength, as for siege units), 0 otherwise.
    # Shown in place of the ranged strength.
    bombard_strength: int = 0
    # Strength in theological combat (Apostle, Inquisitor, ...), 0 otherwise
    religious_strength: int = 0
    # Attack range of a ranged unit, with the unit's range bonuses
    attack_range: int = 0
    # Promotion class without the PROMOTION_CLASS_ prefix ("MELEE",
    # "RANGED"), "" when the unit has none.
    promotion_class: str = ""
    # Standing state. activity is the engine's activity name from InGame
    # (AWAKE, HOLD, SLEEP, HEAL, SENTRY, INTERCEPT, OPERATION; "" when not
    # reported): SENTRY covers both fortify and alert, OPERATION both heal
    # and auto-explore. operation is the operation the unit is carrying out,
    # from GameCore (UNITOPERATION_HEAL, UNITOPERATION_AUTOMATE_EXPLORE,
    # UNITOPERATION_ALERT, ...): "" for none, None when it was not read.
    # fortify_turns counts the turns the unit has not moved; it stays > 0
    # on a unit that was woken, so it is not a standing order.
    activity: str = ""
    operation: str | None = None
    fortify_turns: int = 0
    build_charges: int = 0
    available_promotions: list[PromotionOption] = field(default_factory=list)
    # Promotions the unit already has
    promotions: list[PromotionOption] = field(default_factory=list)
    # Experience level (1 = no level gained), XP and the XP at which the next
    # promotion becomes available. None when the game did not report them.
    level: int | None = None
    experience: int | None = None
    experience_for_next_level: int | None = None
    # Upgrade: upgrade_target is set whenever the game lists the upgrade for
    # the unit ("" for none), can_upgrade says whether it can be done right
    # now. Costs are after modifiers; upgrade_resource is a RESOURCE_ type
    # ("" when the upgrade takes no strategic resource).
    can_upgrade: bool = False
    upgrade_target: str = ""
    upgrade_cost: int = 0
    upgrade_resource: str = ""
    upgrade_resource_cost: int = 0
    valid_improvements: list[str] = field(default_factory=list)
    available_actions: list[UnitActionInfo] = field(default_factory=list)
    religion: str = ""
    # Destination of a queued multi-turn move (the unit keeps walking there
    # at end of turn), None when nothing is queued.
    queued_destination: tuple[int, int] | None = None
    # Name of the city-state this unit is levied from ("" when it is our own)
    # and the turns left until the levy ends and the unit goes back.
    levied_from: str = ""
    levy_turns_left: int | None = None
    formation_linked_to: int | None = (
        None  # unit_id of the other unit in the formation, if any
    )
    formation_linked_type: str = ""  # unit type name of linked unit
    targets: list[AttackTarget] = field(default_factory=list)


@dataclass
class SpyInfo:
    unit_id: int  # engine per-player unit ID (u:GetID())
    name: str  # e.g. "Artimpasa"
    x: int
    y: int
    rank: int  # 1=Recruit, 2=Agent, 3=Special Agent, 4=Senior Agent
    xp: int
    moves: int
    city_name: str  # city at current position, or "none"
    city_owner: int  # player ID of city owner, or -1
    available_ops: list[str]  # e.g. ["TRAVEL", "COUNTERSPY"]
    current_mission: str = "none"  # active mission e.g. "COUNTERSPY", or "none"
    is_escaping: bool = False  # True if spy is caught and needs escape route
    status: str = "idle"  # "idle", "in_transit", "on_mission", "escaping"

@dataclass
class TraitInfo:
    """A civilization or leader unique ability."""

    kind: str  # "CIVILIZATION" or "LEADER"
    name: str  # localized ability name
    description: str  # localized ability description


@dataclass
class UniqueInfo:
    """A unique unit/building/district/improvement granted by a trait."""

    category: str  # "UNIT", "BUILDING", "DISTRICT", "IMPROVEMENT"
    name: str  # localized name
    description: str = ""  # localized effect/behavior summary


@dataclass
class OwnAbilities:
    """The local player's own civilization/leader abilities and uniques."""

    civ_name: str = ""
    leader_name: str = ""
    traits: list[TraitInfo] = field(default_factory=list)
    uniques: list[UniqueInfo] = field(default_factory=list)


@dataclass
class DiplomacySession:
    """An open engine diplomacy session targeting the local player.

    Minimal by design: the only consumer is end_turn's auto-resolve
    (_auto_clear_diplomacy), which closes sessions silently.  No
    relationship/war flag — war and denounce *events* come from the
    diplomatic-state watch instead (see build_diplo_state_watch_query).
    """

    other_player_id: int
    other_civ_name: str
    other_leader_name: str


@dataclass
class CitySnapshot:
    """Minimal city state for diffing between turns."""

    city_id: int
    name: str
    population: int
    currently_building: str
    food_surplus: float = 0.0
    # -1 when the city is not growing; turns_to_starve is -1 when it is not
    # starving. Both are -1 for a stagnant city.
    turns_to_grow: int = 0
    loyalty: float = 100.0
    loyalty_per_turn: float = 0.0
    turns_to_starve: int = -1
    # Multiplier housing applies to the food surplus: 1.0 with room to grow,
    # lower near the cap (x0.25 seen live at population equal to housing).
    housing_multiplier: float = 1.0
    occupied: bool = False


@dataclass
class TurnSnapshot:
    """Full game state snapshot taken before/after end_turn."""

    turn: int
    units: dict[int, UnitInfo]  # keyed by unit_id
    cities: dict[int, CitySnapshot]  # keyed by city_id
    current_research: str
    current_civic: str
    stockpiles: list[ResourceStockpile] = field(default_factory=list)


@dataclass
class TurnEvent:
    """An event detected by diffing two snapshots."""

    priority: int  # 1=critical, 2=important, 3=info
    category: str  # "unit", "city", "research", "civic"
    message: str


@dataclass
class GameNotification:
    """An active notification from NotificationManager."""

    type_name: str
    message: str
    turn: int
    x: int
    y: int
    is_action_required: bool = False
    resolution_hint: str | None = None
    summary: str = ""  # the longer text under the title, markup removed
    # ENDTURN_BLOCKING_... name when the notification blocks the end of the
    # turn (is_action_required is then True), else None.
    blocking_type: str | None = None


@dataclass
class CombatEstimate:
    """Reply of get_combat_estimate: one unit of ours against a chosen tile.

    ``error`` holds the refusal (``CODE|text``) when there is no estimate;
    the other fields are then unset. ``target`` is the same
    :class:`AttackTarget` the Units section lists for a target in reach.
    ``relation`` is ``war``, ``at_peace`` (the attack would need a
    declaration of war first) or ``theological`` (which needs none).
    """

    unit_id: int = 0
    error: str = ""
    attacker_type: str = ""
    attacker_x: int = 0
    attacker_y: int = 0
    attacker_hp: int = 0
    attacker_max_hp: int = 0
    distance: int = 0
    target_owner: str = ""
    relation: str = "war"
    target: AttackTarget | None = None


@dataclass
class DistrictStrike:
    """A city center or encampment of ours that can fire its ranged strike now.

    ``targets`` are the hostile military units it can hit, each the same
    :class:`AttackTarget` the Units section lists, with the engine's
    estimate for the strike. ``x``/``y`` is the district's tile, which the
    ``city_attack`` command takes as ``district_x``/``district_y`` for a
    district that is not the city center.
    """

    city_id: int
    city_name: str
    district_type: str
    is_city_center: bool
    x: int
    y: int
    strength: int = 0
    targets: list[AttackTarget] = field(default_factory=list)


@dataclass
class SettleCandidate:
    """A candidate location for founding a city."""

    x: int
    y: int
    score: float
    total_food: int
    total_prod: int
    water_type: str  # "fresh", "coast", "none"
    resources: list[str]  # classified: ["S:IRON", "L:DIAMONDS", "B:WHEAT"]
    defense_score: int = 0
    luxury_count: int = 0
    strategic_count: int = 0
    loyalty_pressure: float = (
        0.0  # approx loyalty/turn from population pressure, negative = bad
    )


@dataclass
class FogBoundary:
    """Fog-of-war boundary distances from a city in 6 hex directions."""

    city_name: str
    city_x: int
    city_y: int
    fog_distances: list[int]  # NE,E,SE,SW,W,NW — -1 means all explored


@dataclass
class UnclaimedResource:
    """A luxury or strategic resource on revealed, unowned land."""

    resource_type: str
    x: int
    y: int
    resource_class: str  # "RESOURCECLASS_LUXURY" or "RESOURCECLASS_STRATEGIC"


@dataclass
class StrategicMapData:
    """Strategic map overview: fog boundaries and unclaimed resources."""

    fog_boundaries: list[FogBoundary]
    unclaimed_resources: list[UnclaimedResource]


@dataclass
class ResourceStockpile:
    """Strategic resource stockpile info."""

    name: str
    amount: int
    cap: int
    per_turn: int  # accumulation per turn
    demand: int  # unit upkeep demand per turn
    imported: int  # from trade deals


@dataclass
class OwnedResource:
    """A resource on a tile owned by the player."""

    name: str
    resource_class: str  # "strategic", "luxury", "bonus"
    improved: bool
    x: int
    y: int

@dataclass
class ThreatInfo:
    """A hostile military unit spotted near our empire."""

    unit_type: str
    x: int
    y: int
    hp: int
    max_hp: int
    combat_strength: int
    ranged_strength: int
    distance: int
    owner_id: int = 63
    owner_name: str = "Barbarian"
    is_city_state: bool = False
    unit_id: int = 0  # engine per-player unit ID; unique only with owner_id


@dataclass
class VictoryPlayerProgress:
    """Victory progress for a single civilization."""

    player_id: int
    name: str  # "Unmet" if not met
    score: int
    science_vp: int  # space race VP (0-50)
    science_vp_needed: int
    diplomatic_vp: int  # need 20 to win
    tourism: int
    military_strength: int
    techs_researched: int
    civics_completed: int
    religion_cities: int  # cities following their religion
    # Culture dominance (only for our civ)
    staycationers: int = 0  # domestic tourists
    # Religion details (only meaningful if they founded one)
    has_religion: bool = False
    # Rival intel
    num_cities: int = 0
    science_yield: float = 0.0
    culture_yield: float = 0.0
    gold_yield: float = 0.0
    # Space race
    spaceports: int = 0
    space_progress: str = ""  # e.g. "3/20"


@dataclass
class DemographicEntry:
    """A single demographics metric (mirrors in-game Demographics panel)."""

    rank: int  # 1-based (1 = best)
    value: float  # our value
    best: float
    average: float
    worst: float


@dataclass
class VictoryProgress:
    """Full victory progress snapshot."""

    players: list[VictoryPlayerProgress]
    # Player id this snapshot was taken for (-1 = unknown). In a shared game
    # the agent's civ is not player 0, so "us" must come from the query.
    our_player_id: int = -1
    # Culture victory details (our perspective)
    our_tourists_from: dict[str, int] = field(
        default_factory=dict
    )  # civ_name -> tourists
    their_staycationers: dict[str, int] = field(
        default_factory=dict
    )  # civ_name -> domestic tourists
    # Domination: who holds their original capital?
    capitals_held: dict[str, bool | None] = field(
        default_factory=dict
    )  # civ_name -> still_holds_own_capital; None = no city founded yet
    # Religion majority per civ
    religion_majority: dict[str, str] = field(
        default_factory=dict
    )  # civ_name -> religion name
    # Religion slot tracking
    religion_founded_names: dict[str, str] = field(
        default_factory=dict
    )  # civ_name -> religion display name
    religions_founded: int = 0
    religions_max: int = 0
    # Demographics (anonymized aggregates for all civs, mirrors in-game panel)
    demographics: dict[str, DemographicEntry] = field(default_factory=dict)
    # Space race project detail (our player only)
    space_projects: list[SpaceProject] = field(default_factory=list)
    # Which victory types are enabled (empty = all enabled / unknown)
    enabled_victories: set[str] = field(default_factory=set)


@dataclass
class SpaceProject:
    """Status of a single space race project."""

    project_type: str  # e.g. "PROJECT_LAUNCH_EARTH_SATELLITE"
    name: str  # localized name
    status: str  # "completed" / "building" / "available" / "locked"
    progress_pct: int = 0  # 0-100, only if building
    turns_remaining: int = 0  # only if building
    cost: int = 0  # speed-adjusted production cost
    tech_prereq: str = ""  # e.g. "TECH_ROCKETRY"
    has_tech: bool = False
    city_name: str = ""  # city building it (if status=building)


@dataclass
class DealItem:
    """A single item in a trade deal."""

    from_player_id: int
    from_player_name: str
    item_type: str  # "GOLD", "RESOURCE", "AGREEMENT", "FAVOR", "CITY", "GREAT_WORK"
    name: str  # human-readable: "Gold", "Tobacco", "Open Borders"
    amount: int
    duration: int  # 0 = lump sum, >0 = per-turn
    is_from_us: bool


@dataclass
class PendingDeal:
    """A trade deal offered by another civilization."""

    other_player_id: int
    other_player_name: str
    other_leader_name: str
    items_from_them: list[DealItem] = field(default_factory=list)
    items_from_us: list[DealItem] = field(default_factory=list)


@dataclass
class TradeableCity:
    city_id: int
    name: str
    population: int
    is_capital: bool


@dataclass
class DealOptions:
    """What's available to trade with a civilization."""

    other_player_id: int
    other_civ_name: str
    our_gold: int = 0
    our_gpt: int = 0
    our_favor: int = 0
    their_gold: int = 0
    their_gpt: int = 0
    their_favor: int = 0
    our_luxuries: list[str] = field(default_factory=list)
    our_strategics: list[str] = field(default_factory=list)
    their_luxuries: list[str] = field(default_factory=list)
    their_strategics: list[str] = field(default_factory=list)
    our_cities: list[TradeableCity] = field(default_factory=list)
    their_cities: list[TradeableCity] = field(default_factory=list)
    has_open_borders: bool = False
    alliance_eligible: bool = False
    current_alliance: str | None = None

@dataclass
class PromotionOption:
    """A promotion available for a unit."""

    promotion_type: str
    name: str
    description: str


@dataclass
class CityStateInfo:
    """A known city-state with envoy info."""

    player_id: int
    name: str
    city_state_type: str  # "Scientific", "Industrial", "Trade", etc.
    envoys_sent: int  # envoys we've sent
    suzerain_id: int  # player ID of suzerain (-1 = none)
    suzerain_name: str  # "None" or civ name
    can_send_envoy: bool
    at_war: bool = False  # we are at war with it
    can_levy: bool = False  # levy_military is possible right now
    levy_cost: int = -1  # gold cost of levying its military, -1 = unknown
    levy_turns_left: int = -1  # turns left on a running levy, -1 = none
    suzerain_bonus: str = ""  # the unique bonus its suzerain gets
    # Envoys of the other major civs as (civ name, count), most first. An
    # unmet civ has the name "an unmet civ". None = not reported.
    other_envoys: list[tuple[str, int]] | None = None


@dataclass
class EnvoyStatus:
    """Full envoy status for the player."""

    tokens_available: int
    city_states: list[CityStateInfo] = field(default_factory=list)


@dataclass
class BeliefInfo:
    """A pantheon belief available for selection."""

    belief_type: str  # e.g. "BELIEF_DANCE_OF_THE_AURORA"
    name: str
    description: str


@dataclass
class PantheonStatus:
    """Current pantheon status and available beliefs."""

    has_pantheon: bool
    current_belief: str | None  # belief type if has pantheon
    current_belief_name: str | None
    faith_balance: float
    available_beliefs: list[BeliefInfo] = field(default_factory=list)


@dataclass
class UnitUpgradeInfo:
    """Info about a unit's upgrade path."""

    unit_id: int
    current_type: str
    upgrade_type: str  # e.g. "UNIT_ARCHER"
    upgrade_name: str
    gold_cost: int
    can_upgrade: bool
    reason: str = ""  # failure reason if can't upgrade


@dataclass
class DedicationChoice:
    """A dedication/commemoration available for selection."""

    index: int
    name: str  # e.g. "COMMEMORATION_SCIENTIFIC"
    normal_desc: str  # bonus in Normal age
    golden_desc: str  # bonus in Golden/Heroic age
    dark_desc: str  # bonus in Dark age


@dataclass
class DedicationStatus:
    """Current dedication/commemoration state."""

    age_type: str  # "Normal", "Golden", "Dark", "Heroic"
    era: int
    era_score: int
    dark_threshold: int
    golden_threshold: int
    selections_allowed: int
    active: list[str] = field(default_factory=list)
    choices: list[DedicationChoice] = field(default_factory=list)


@dataclass
class DistrictPlacement:
    """A valid tile for placing a district, with adjacency bonuses."""

    x: int
    y: int
    adjacency: dict[str, int]  # yield_type -> bonus (e.g. {"science": 3})
    total_adjacency: int
    terrain_desc: str  # e.g. "Plains Hills"


@dataclass
class WonderPlacement:
    """A valid tile for placing a wonder, ranked by displacement cost."""

    x: int
    y: int
    terrain: str  # e.g. "TERRAIN_GRASS_HILLS"
    feature: str  # e.g. "FEATURE_JUNGLE" or "none"
    has_river: bool
    is_coastal: bool
    resource: str  # e.g. "RESOURCE_IRON" or "none"
    improvement: str  # e.g. "IMPROVEMENT_FARM" or "none"
    displacement_score: (
        int  # 0 = empty bare tile (best), higher = more valuable yields lost
    )


@dataclass
class PurchasableTile:
    """A tile that can be purchased with gold."""

    x: int
    y: int
    cost: int
    terrain: str
    resource: str | None
    resource_class: str | None  # "strategic", "luxury", "bonus"


@dataclass
class StaticMapTile:
    """Per-tile static terrain data from full map dump."""

    terrain: int  # TerrainType index
    feature: int  # FeatureType index (-1 = none)
    hills: bool
    river: bool
    coastal: bool
    resource: int  # ResourceType index (-1 = none)


@dataclass
class StaticMapDump:
    """Full static terrain dump of the game map."""

    grid_w: int
    grid_h: int
    tiles: list[StaticMapTile]  # row-major: index = y * grid_w + x
    initial_owners: list[int]  # one per tile, -1 = unowned
    initial_routes: list[int]  # one per tile, -1 = none
    initial_cities: list[tuple[int, int, int, int, str]]  # (x, y, pid, pop, name)
    players: list[tuple[int, str, str | None]]  # (pid, civ_type, cs_type)


@dataclass
class OwnershipDelta:
    """Per-turn ownership/road changes + city snapshot."""

    owner_changes: list[tuple[int, int]]  # (tile_idx, new_owner)
    road_changes: list[tuple[int, int]]  # (tile_idx, route_type)
    cities: list[tuple[int, int, int, int, str]]  # (x, y, pid, pop, name)


@dataclass
class GreatPersonInfo:
    """Info about an available or claimed Great Person."""

    class_name: str  # e.g. "Great Scientist"
    individual_name: str  # e.g. "Hypatia"
    era_name: str
    cost: int  # great person points needed to recruit
    claimant: str  # civ name or "Unclaimed"
    player_points: int  # our points toward this class
    ability: str = ""  # activation/passive ability description
    gold_cost: int = 0  # gold patronize cost
    faith_cost: int = 0  # faith patronize cost
    can_recruit: bool = False  # have enough GP points
    individual_id: int = 0  # GameInfo index for recruit/patronize actions


@dataclass
class GPAdvisorCity:
    """A candidate city for Great Person activation."""

    city_name: str
    city_id: int
    district_x: int
    district_y: int
    can_activate: bool  # GP can activate here right now
    distance: int  # hex distance from GP's current position
    city_yield: int = 0  # city's total yield for the relevant type
    slots_free: int = -1  # empty great work slots (-1 = N/A)
    slots_total: int = -1  # total great work slots (-1 = N/A)


@dataclass
class GPAdvisorResult:
    """Result of GP placement advisor query."""

    gp_name: str
    gp_class: str
    target_district: str
    gp_x: int
    gp_y: int
    charges: int
    cities: list[GPAdvisorCity]


@dataclass
class TradeDestination:
    """A valid trade route destination city."""

    city_name: str
    owner_name: str  # civ/city-state name, or "Domestic"
    x: int
    y: int
    is_domestic: bool
    is_city_state: bool = False
    has_quest: bool = False  # city-state wants a trade route
    has_trading_post: bool = False  # established trading post (bonus yields)
    origin_yields: str = ""  # e.g. "Food:3 Prod:2 Gold:4"
    dest_yields: str = ""  # food+prod for domestic routes
    pressure_out: float = 0.0  # our religion → destination
    religion_out: str = ""  # our majority religion name
    pressure_in: float = 0.0  # their religion → our city
    religion_in: str = ""  # destination's majority religion name


@dataclass
class TraderInfo:
    """A trader unit with its route status."""

    unit_id: int  # engine per-player unit ID (u:GetID())
    x: int
    y: int
    has_moves: bool
    on_route: bool = False
    route_origin: str = ""  # origin city name
    route_dest: str = ""  # destination city name
    route_owner: str = ""  # civ/city-state name
    is_domestic: bool = False
    origin_yields: str = ""  # e.g. "Food:3 Prod:2 Gold:4"
    dest_yields: str = ""
    pressure_out: float = 0.0  # our religion → destination
    religion_out: str = ""
    pressure_in: float = 0.0  # their religion → our city
    religion_in: str = ""
    has_quest: bool = False
    is_city_state: bool = False


@dataclass
class TradeRouteStatus:
    """Trade route capacity and trader status."""

    capacity: int
    active_count: int
    traders: list[TraderInfo] = field(default_factory=list)
    ghost_count: int = 0  # ghost route records inflating engine count


@dataclass
class CongressVote:
    """One player's votes on a resolution in the last session."""

    player_id: int
    player_name: str
    option_label: str  # "A" or "B"
    votes: int
    target: str  # name of the target the player chose


@dataclass
class CongressResolution:
    """A resolution to vote on or that has been passed."""

    resolution_type: str  # e.g. "WC_RES_MERCENARY_COMPANIES"
    resolution_hash: int  # e.g. -1027166762
    name: str  # e.g. "Mercenary Companies"
    target_kind: str  # e.g. "YIELD", "RELIGION", "PLAYER"
    effect_a: str  # description of option A
    effect_b: str  # description of option B
    # "index:name" per target; the index is what vote_world_congress takes.
    possible_targets: list[str]
    is_passed: bool = False
    winner: int = -1  # 0=A won, 1=B won
    chosen_thing: str = ""  # target that was chosen
    votes: list[CongressVote] = field(default_factory=list)  # last session


@dataclass
class CongressProposal:
    """A discussion proposal to vote on."""

    sender_id: int
    sender_name: str
    target_id: int
    target_name: str
    proposal_type: int
    description: str


@dataclass
class WorldCongressStatus:
    """Full World Congress state."""

    is_in_session: bool
    # The engine's TurnsLeft: one lower than the number the game's button
    # shows. 0 = the session opens when this turn ends, -1 = no meeting data.
    turns_until_next: int
    favor: int
    max_votes: int
    # favor_costs[v - 1] is the total favor for v votes on one resolution.
    favor_costs: list[int]
    resolutions: list[CongressResolution]
    proposals: list[CongressProposal]
    # Set while the game is in an era before the congress exists: the name of
    # the era of the first session. turns_until_next means nothing then (the
    # engine's counter reads 0 once it has run out).
    first_session_era: str = ""

    @property
    def session_due_this_turn(self) -> bool:
        """A session opens when this turn ends."""
        return (
            not self.is_in_session
            and not self.first_session_era
            and self.turns_until_next == 0
        )


# --- Scattered dataclasses (originally defined mid-file near their builders) ---


@dataclass
class GameOverStatus:
    is_game_over: bool
    is_defeat: bool  # True = we lost, False = we won
    winner_name: str
    winner_leader: str
    victory_type: str  # e.g. "VICTORY_RELIGIOUS", "VICTORY_SCIENCE"
    player_alive: bool


@dataclass
class ReligionBeliefOption:
    """A belief available for selection when founding/enhancing a religion."""

    belief_class: str  # BELIEF_CLASS_FOLLOWER, BELIEF_CLASS_FOUNDER, etc.
    belief_type: str  # e.g. BELIEF_WORK_ETHIC
    name: str
    description: str


@dataclass
class ReligionFoundingStatus:
    """Religion founding status and available options."""

    has_religion: bool
    religion_type: str | None  # e.g. RELIGION_HINDUISM
    religion_name: str | None
    pantheon_index: int
    faith_balance: float
    available_religions: list[tuple[str, str]] = field(
        default_factory=list
    )  # (type, name) pairs
    beliefs_by_class: dict[str, list[ReligionBeliefOption]] = field(
        default_factory=dict
    )
    pantheon_type: str | None = None  # e.g. BELIEF_GOD_OF_THE_FORGE
    pantheon_name: str | None = None
    # Beliefs of the religion we founded (empty when none founded)
    own_beliefs: list[ReligionBeliefOption] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


@dataclass
class CityReligionInfo:
    player_id: int
    civ_name: str
    city_name: str
    majority_religion: str  # display name or "none"
    population: int
    followers: dict[str, int]  # religion_name -> follower count


@dataclass
class ReligionSummary:
    religion_name: str
    civs_with_majority: int
    total_majors: int


@dataclass
class FoundedReligion:
    """A founded religion with its beliefs (public: the game's Religion
    screen shows every founded religion's beliefs)."""

    religion_name: str
    founder_id: int
    founder_name: str
    is_ours: bool
    beliefs: list[ReligionBeliefOption] = field(default_factory=list)


@dataclass
class ReligionStatus:
    cities: list[CityReligionInfo]
    summary: list[ReligionSummary]
    religions: list[FoundedReligion] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


@dataclass
class BuilderTask:
    """A builder task (builder_tasks.lua): one of the game's own improvement
    recommendations, or a pillaged improvement of ours to repair."""

    x: int
    y: int
    # Recommendation: the UI's tooltip text, "Recommended Improvement: Quarry".
    # Pillaged improvement: its name, "Quarry".
    message: str
    improvement: str  # e.g. "IMPROVEMENT_MINE"
    pillaged: bool  # True for a pillaged improvement to repair
    city_name: str
    nearest_builder_id: int = -1
    distance: int = 999


@dataclass
class BuilderInfo:
    unit_id: int  # engine per-player unit ID (u:GetID())
    x: int
    y: int
    charges: int
    moves: float


# ---------------------------------------------------------------------------
# Unified game state — all read queries in one dataclass
# ---------------------------------------------------------------------------


@dataclass
class FullGameState:
    """All game state the agent needs for a turn, from a single query.

    Fields may be None if the corresponding Lua query failed or returned
    no data. The agent should handle missing sections gracefully.
    """

    overview: GameOverview | None = None
    units: list[UnitInfo] = field(default_factory=list)
    # Our city centers and encampments that can strike now, with targets
    district_strikes: list[DistrictStrike] = field(default_factory=list)
    city_distances: list[str] = field(default_factory=list)
    spies: list[SpyInfo] = field(default_factory=list)

    # Diplomacy — the narrated overview lives in lua/diplomacy.lua, run
    # directly by GameState.get_full_game_state (no parsed model).
    pending_deals: list[PendingDeal] = field(default_factory=list)

    # Our own civilization's abilities & uniques
    own_abilities: OwnAbilities | None = None

    # Economy
    trade_routes: TradeRouteStatus | None = None
    empire_resources: Any = None  # tuple from get_empire_resources
    strategic_map: StrategicMapData | None = None

    # Victory & Religion
    victory_progress: VictoryProgress | None = None
    religion_status: ReligionStatus | None = None
    pantheon_status: PantheonStatus | None = None

    # Governance
    city_states: EnvoyStatus | None = None

    # Planning
    builder_tasks: Any = None  # tuple[list[BuilderTask], list[BuilderInfo]]
    great_people: list[GreatPersonInfo] = field(default_factory=list)

    # World Congress & Notifications
    world_congress: WorldCongressStatus | None = None
    notifications: list[GameNotification] = field(default_factory=list)

