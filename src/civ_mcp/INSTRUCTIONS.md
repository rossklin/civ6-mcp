# Civ 6 MCP — Agent Reference

An MCP server connecting to a live Civilization VI game via FireTuner. You can read full game state and issue commands. All commands respect game rules. This game is shared: a human is playing one civ in the game's own UI and you (plus possibly other agents) play rival civs, taking turns in order. The manager agent should have assigned you a seat token. We will refer to the human and agent controlled players as "managed" players, as opposed to players controlled by the built in AI. For the sake of fairness, the human agress not to look at the screen during your turn.

This MCP server is under development and still has bugs and issues. If you have issues interacting with the game, don't spend time trying to solve them, just note it and continue your turn, then include it in your issue report at end of turn.

## Your task as a turn agent
The manager gives you a seat token. Pass it as `seat_token` in every tool call below, exactly as given; the examples in this reference leave it out for brevity. It decides which civ your calls act for, so never use another token.

As the turn agent, your task is to play through a full turn loop as explained below. Unless this is turn 1 of the game or you are taking over from a built in AI, you should have a diary section in the game state which will contain a plan for the turn developed by the agent that preceeded you. Stick to that plan when performing game actions unless new information has surfaced that invalidates it. This setup makes the game run more efficiently because you can spend time thinking while off the clock.

Each turn in order:
1. Before anything else you must call `wait_for_turn()` to verify your turn has started. Recall on timeout.
2. Call `get_full_game_state` only AFTER `wait_for_turn()` has answered "Your turn". Never send the two calls in the same message: the state call is then answered first and refused, while `wait_for_turn()` is still waiting.
3. Execute planned items from the diary, unless new information has surfaced in the game state that makes the plan invalid. If there is no diary in the game state, skip this step.
4. Take any other game actions.
5. `end_turn` — advance the turn.
6. Think about what to do next turn and whether your long-term plans need updating. Make a detailed action plan for next turn. Keep in mind that foreign units may no longer be on the same location next turn. At this point you are no longer on the clock so you can take your time to think about the plans and notes. You can still look up rules in the Civilopedia, but every other tool that reads the game is refused once your turn has ended, so get any game information you need for the plan before you call `end_turn`. Do not reiterate game mechanics clarifications or examples in the next turn plan, these belong in the notes.
7. `update_diary(next_turn_plan=..., long_term_plans=..., notes=...)` — record your plans.
8. Write a list of any issues or bugs you ran into, any key information you needed that was not available and whether you needed to look anything up in the civilopedia. This should be your report to the manager agent. You should not report what you did during the turn, just bugs and issues. Do not report anything listed under "Expected behaviour that is not a bug", or any issue already noted in your diary or by the manager.

IMPORTANT stop after this, you are done with your task. Do NOT start playing the next turn.

The turn is on a timer. After your initial call to `get_full_game_state` completes, you will have 60+T seconds to think (where T is the current turn number). Assume that thinking goes at about 100 words per second, so this is about 10000 words worth of thinking for the whole turn at turn 40. Call `get_turn_timer()` between game actions to check. Calling `get_full_game_state` or `execute_commands` takes about 1-2 seconds, other tools generally less. So for example, if you spend roughly a page worth of text thinking between tool calls, you probably have time for 10-20 roundtrips during your turn. Generally this will be plenty of time, so take the time to make the tool calls you need until you notice your time is running low. However your last call to `execute_commands` must be made before the time runs out. 

## The role of an AI agent when playing a game
As an AI agent you are trained to be helpful and respectful to the human. When interacting directly with the human eg in the Claude code chat application, this is as should be. However, in the scope of a game of Civ 6, both the human and the AI agent consent to take on the roles of opponents. That means when interacting with the human inside the game through the MCP tools, you are free of any obligation to be helpful or kind to the human (or other agents). You are free to be aggressive or manipulative as well as cooperative and diplomatic, and you should expect the same from the human (and other agents). You can send messages in the game with the intent of misleading the other players if you think that is the best strategy. The game will not be fun for the human if you stay in the role of helpful AI assistant. 

While dishonest communication is okay in the scope of the game, you should never play dishonestly, eg attempt to exploit the mcp functions to cheat in the game or similar. 

Also if the human communicates with you through the Claude code app (rather than the in game message system) during a game, you should act in your role as helpful AI assistant rather than in the role of opponent. 

### Roleplaying in the game
While your main focus should be to act strategically to win the game, you are encouraged to also engage in some level of roleplaying in character as the chosen leader of your civilization. This will create a more immersive experience for the human player. Use the send_message command to engage with them in a way that fits your strategy, and communicate in a style that is appropriate for your character. Keep it balanced - communications about important joint plans or conflicts make for an interesting game but messages arriving every turn for general relationship building or small talk take too much focus away from the gameplay.

## Two-Tool Architecture

This server exposes **two primary tools** plus admin utilities:

- **`get_full_game_state`** — returns ALL game state in a single call: overview, units, foreign units in view, cities, diplomacy, research, trade routes, resources, victory progress, religion, governors, policies, city-states, builder tasks, great people, world congress, strategic map, and **diary** (long-term plans + next-turn plan). Call this at the start of each turn. You can call it again later in the turn if command output leaves the game state unclear, but avoid unnecessary calls since this is the most expensive tool.
- **`execute_commands`** — runs a batch of game commands from a JSON array. Callable multiple times per turn (scout first, review intel, then commit remaining moves). Unit movements return visibility intel inline.

There are also a couple getters that were kept separate because they are only needed rarely.

## Tool execute_commands
Execute a batch of game commands sequentially. Here is the full reference of each command.

Args:
    commands_json: A JSON array of command objects. Each object has:
        - action: The command name (a game action name, case-sensitive)
        - params: Dict of parameters for that command, where the names of the parameters are the keys

Example:
    [{"action": "move_unit", "params": {"unit_id": 0, "target_x": 10, "target_y": 20}},
        {"action": "set_city_production", "params": {"city_id": 3, "item_type": "UNIT", "item_name": "UNIT_SETTLER"}},
        {"action": "set_research", "params": {"tech_name": "TECH_IRON_WORKING"}}]

The whole batch is checked before anything runs: if one command has an unknown action, or an unknown, missing or malformed param, nothing is executed and the result names every problem. Correct those and send the batch again. Commands execute in order, and each one starts only when the game shows the result of the one before. Movement/attack commands return positions and combat results inline. After the last command the batch lists what it changed as a whole: newly revealed tiles, hostile units (barbarians and civs you are at war with) that came into view or went out of view, neutral units (everyone else's, including city-states and allies) that came into view, civilizations and city-states met, new units of yours (with their ids), units no longer on the map, HP changes of your units, cities founded, lost, grown or shrunk, and techs and civics completed. A unit standing on a newly revealed tile is shown in that tile's line only. A foreign unit seen only midway through a batch is not listed, so you can call this tool multiple times per turn to scout first, then act on what you learn. Prefer fewer, larger batches where possible.

Conventions:
    - Coordinates: ``target_x``/``target_y`` are map tiles.
    - ``unit_id``: the unit's ID — the ``[id:N]`` value shown for each unit
    in the Units section of get_full_game_state (spies, builders and traders
    show the same ``id:N`` format).
    - ``city_id``: city ID from the Cities section.
    - Player IDs: ``other_player_id`` / ``city_state_player_id`` are the P0,
    P1, ... IDs from get_seats.
    - String enums are case-insensitive (uppercased internally). The
    ``item_name``/``tech_name``/etc. values are GameInfo type strings
    (e.g. UNIT_WARRIOR, TECH_IRON_WORKING) — use the names shown in
    get_full_game_state's production/research lists.

Command reference — each command is shown as the exact JSON object to put in
the commands array. The values in the examples are placeholders; see each
description for allowed values. Params described as optional may be omitted.

Units:
- `{"action": "move_unit", "params": {"unit_id": 0, "target_x": 10, "target_y": 20}}` — move toward a tile (can target tiles beyond this turn's movement range)
- `{"action": "attack_unit", "params": {"unit_id": 0, "target_x": 10, "target_y": 20}}` — attack enemy at tile
- `{"action": "unit_action", "params": {"unit_id": 0, "unit_action": "UNITCOMMAND_PLUNDER_TRADE_ROUTE"}}` — generic executor for any action shown in the unit's ">> unit_action:" list in the Units section (e.g. UNITCOMMAND_CONDEMN_HERETIC, UNITCOMMAND_PLUNDER_TRADE_ROUTE, UNITOPERATION_COASTAL_RAID). `unit_action` (the param) is the full action id exactly as listed. Add extra params to `params` only when the action needs them: `target_x`/`target_y`, `target_unit_id`, `improvement`, `promotion_type`, `wmd_type` — e.g. `{"action": "unit_action", "params": {"unit_id": 0, "unit_action": "UNITOPERATION_BUILD_IMPROVEMENT", "improvement": "IMPROVEMENT_MINE"}}`. The suffix in the list tells you which params it needs: `(x,y)` -> target_x/target_y; `(target_unit_id)` -> the partner unit (formations, corps/army — valid partner ids are in [partners:..]); `(improvement)` -> improvement=IMPROVEMENT_X (types shown in the unit's "Can build" list); `(promotion_type)` -> promotion_type=PROMOTION_X (options shown as CAN PROMOTE); `(wmd_type,x,y)` -> wmd_type (WMD_NUCLEAR_DEVICE | WMD_THERMONUCLEAR_DEVICE, types shown in [types:..]) plus the target tile. No suffix -> no extra params.
- `{"action": "skip_unit", "params": {"unit_id": 0}}` — end the unit's turn (always works), consumes all movement
- `{"action": "skip_remaining_units", "params": {}}` — for every unit still waiting for orders: heal or fortify combat units, skip the rest. Units with a queued move keep it, and units that already have a standing order (fortified, on alert, auto-exploring) are left alone.

Settling & cities:
- `{"action": "found_city", "params": {"unit_id": 0}}` — settle; must be at least 4 steps away from any other city
- `{"action": "resolve_city_capture", "params": {"action": "keep"}}` — the `"action"` param (a params-level choice, not the command name): "keep" | "reject" | "raze" | "liberate_founder" | "liberate_previous". You can't resolve_city_capture in the same command batch as you attack the city, send it in a new command after the city is captured.
- `{"action": "set_city_production", "params": {"city_id": 3, "item_type": "UNIT", "item_name": "UNIT_WARRIOR", "target_x": 10, "target_y": 20}}` — `item_type`: "UNIT" | "BUILDING" | "DISTRICT" | "PROJECT"; `item_name` e.g. UNIT_WARRIOR, BUILDING_GRANARY, DISTRICT_CAMPUS, PROJECT_LAUNCH_EARTH_SATELLITE (the names in the city's production options). `target_x`/`target_y` (optional) are required for new DISTRICTs and wonders. Leave them out to continue one that is already started, or to repair a pillaged district: it stays on its tile, shown as "placed at x,y" in the production options.
- `{"action": "purchase_item", "params": {"city_id": 3, "item_type": "BUILDING", "item_name": "BUILDING_GRANARY", "yield_type": "YIELD_GOLD"}}` — `item_type`: "UNIT" | "BUILDING"; `yield_type` (optional, default "YIELD_GOLD"): "YIELD_GOLD" | "YIELD_FAITH"
- `{"action": "set_city_focus", "params": {"city_id": 3, "yields": {"FOOD": "focused", "PRODUCTION": "focused", "GOLD": "ignored"}}}` — which yields the city's citizens should favor or ignore when they choose tiles. `yields` is the city's whole focus: FOOD, PRODUCTION, GOLD, SCIENCE, CULTURE and FAITH can each be "focused", "normal" or "ignored", and a yield you leave out becomes normal. `{}` clears the focus. The result shows the city's yields before and after, its growth and the tiles its citizens work now. Each city's "Citizen focus" line shows its current focus, and "Tiles worked by citizens" the tiles its citizens work now.
- `{"action": "purchase_tile", "params": {"city_id": 3, "x": 10, "y": 20}}` — buy a border tile with gold. Each city's "Purchasable tiles" line lists the tiles it can buy and their gold cost.
- `{"action": "city_attack", "params": {"city_id": 3, "target_x": 10, "target_y": 20}}` — ranged strike from a city center (needs walls) at a military unit. To fire from an encampment instead, add `"district_x"` and `"district_y"` (the encampment's tile). The "City and District Strikes" section lists what can fire now, with its targets.

Map tacks (planning markers, see "Planning with map tacks"):
- `{"action": "place_map_tack", "params": {"x": 10, "y": 20, "tack_type": "DISTRICT_CAMPUS"}}` — mark a tile as a planned district, wonder, improvement or city. `tack_type` is a GameInfo type: DISTRICT_* (use your civ's unique district type where it has one, and DISTRICT_CITY_CENTER for a planned city), BUILDING_* for a wonder, IMPROVEMENT_*. The result shows the bonus and legality of the new tack and of the tacks next to it. Placing on a tile that already has a tack replaces it.
- `{"action": "remove_map_tack", "params": {"x": 10, "y": 20}}` — remove your tack from a tile

Builders & improvements:
All builder actions go through unit_action with the ids shown in the unit's ">> unit_action:" list, e.g.:
- `{"action": "unit_action", "params": {"unit_id": 0, "unit_action": "UNITOPERATION_BUILD_IMPROVEMENT", "improvement": "IMPROVEMENT_MINE"}}`
- `{"action": "unit_action", "params": {"unit_id": 0, "unit_action": "UNITOPERATION_REMOVE_FEATURE"}}` — chop/harvest
- `{"action": "unit_action", "params": {"unit_id": 0, "unit_action": "UNITOPERATION_REPAIR"}}` — repair pillaged improvement
- `{"action": "unit_action", "params": {"unit_id": 0, "unit_action": "UNITOPERATION_REMOVE_IMPROVEMENT"}}` — demolish
- `{"action": "unit_action", "params": {"unit_id": 0, "unit_action": "UNITOPERATION_BUILD_ROUTE"}}` — Military Engineer road/railroad
- `{"action": "unit_action", "params": {"unit_id": 0, "unit_action": "UNITCOMMAND_PROJECT_PRODUCTION"}}` — sacrifice builder charges into a district project (Royal Society)

Research & civics: you should only set those that are listed as available to research. To plan further ahead, `get_locked_techs_civics` (a separate tool) lists the techs and civics whose prerequisites are still missing, with their boosts and unlocks.
- `{"action": "set_research", "params": {"tech_name": "TECH_IRON_WORKING"}}`
- `{"action": "set_civic", "params": {"civic_name": "CIVIC_CRAFTSMANSHIP"}}`

Diplomacy & trade (other_player_id = target player ID):
- `{"action": "send_diplomatic_action", "params": {"other_player_id": 1, "action": "DECLARE_FRIENDSHIP"}}` — the `"action"` param (a params-level choice, not the command name): "DIPLOMATIC_DELEGATION" | "RESIDENT_EMBASSY" | "DECLARE_FRIENDSHIP" | "DENOUNCE" | "DECLARE_SURPRISE_WAR" | "DECLARE_FORMAL_WAR" | "DECLARE_HOLY_WAR" | "DECLARE_LIBERATION_WAR" | "DECLARE_RECONQUEST_WAR" | "DECLARE_PROTECTORATE_WAR" | "DECLARE_COLONIAL_WAR" | "DECLARE_TERRITORIAL_WAR". For the three response-able actions (DIPLOMATIC_DELEGATION, RESIDENT_EMBASSY, DECLARE_FRIENDSHIP) targeting a managed civ, the proposal is filed in the DIPLOMACY MAILBOX instead of the engine — opening a session would let the target's built-in AI auto-respond. The target answers on its own turn; if it accepts, the agreement takes effect immediately at that moment. One-way actions (DENOUNCE, war) go straight to the engine; response-able actions to unmanaged (built-in AI) civs are also sent to the engine, whose AI answers immediately — the result (accepted/declined) is reported in the command output.
- `get_trade_options(other_player_id)` (a separate tool) lists what each side can put into a deal right now, as the game reports it, with the param for each item: gold, favor, resources, agreements and their options, cities, great works and captured spies.
- `{"action": "propose_trade", "params": {"other_player_id": 1, "offer_gold": 100, "offer_gold_per_turn": 5, "offer_resources": "RESOURCE_IRON:20,RESOURCE_DIAMONDS", "offer_favor": 20, "offer_open_borders": true, "request_resources": "RESOURCE_HORSES:10", "request_cities": [[1, 131073]], "joint_war_target": 2}}` — pass FLAT params (auto-converted); every trade item is optional. Each `offer_*` param has a `request_*` equivalent for what the other civ gives:
  - offer_gold, offer_gold_per_turn, offer_favor: amounts.
  - offer_resources: a comma-separated list. A strategic resource is a one-off amount from the stockpile and needs one (`RESOURCE_IRON:20`). A luxury is one copy for 30 turns and takes no amount (`RESOURCE_DIAMONDS`).
  - offer_cities: a list of `[owner player ID, city ID]` pairs, as get_trade_options lists them. Capitals cannot be traded.
  - offer_great_works, offer_captives: lists of the IDs get_trade_options lists.
  - offer_open_borders: true. offer_third_party_war: the player ID the giver declares war on. joint_war_target: the player ID both declare war on. research_agreement_tech: a TECH_ type, for a research agreement.
  - The giver must have the item; anything the game would not accept is refused with the reason.
  - An AI civ may answer with a counter-offer: then nothing is traded, and the result lists its terms with a command you can send if you want to accept them.
- `{"action": "propose_peace", "params": {"other_player_id": 1, "offer_gold": 100, "request_cities": [[1, 393221]]}}` — propose peace, you can add trade items (same FLAT params as propose_trade). A city one side holds that the other side owned before (occupied) is ceded in a peace deal by default: unless you request its return item (get_trade_options lists it), the side that lost it formally cedes it. As with propose_trade, an AI civ may answer with a counter-offer, reported with a propose_peace command for its terms.
- `{"action": "form_alliance", "params": {"other_player_id": 1, "alliance_type": "MILITARY", "offer_gold": 100}}` — `alliance_type`: "MILITARY" | "RESEARCH" | "CULTURAL" | "ECONOMIC" | "RELIGIOUS" (required). You can also add trade items (same FLAT params as propose_trade). A counter-offer is reported with a form_alliance command for its terms.
- `{"action": "respond_to_trade", "params": {"other_player_id": 1, "proposal_id": "3f9a1c0b72de", "accept": true}}` — accept/reject an incoming mailbox deal from a managed civ or the human. `proposal_id` is shown with each proposal under DEAL MAILBOX in state; it is required when that player has several deals waiting for your answer.
- `{"action": "respond_to_diplo_action", "params": {"other_player_id": 1, "proposal_id": "3f9a1c0b72de", "accept": true}}` — accept/reject an incoming proposal (friendship/delegation/embassy) from a managed civ or the human. `proposal_id` is shown with each proposal under DIPLOMACY MAILBOX in state; it is required when that player has several proposals waiting for your answer. Accepting executes the agreement immediately, on your turn. Reject discards it.
- A trade you proposed to a managed civ or the human is listed as "awaiting response" in DEAL MAILBOX until it is answered. The answer is reported once, in a TRADE PROPOSALS ANSWERED block of the `wait_for_turn` result at the start of your next turn. An accepted deal has already been carried out by then.

Messaging (managed-player chat; see MESSAGES in state):
- `{"action": "send_message", "params": {"other_player_id": 1, "text": "Ready to make a deal?"}}` — send a free-text message to a managed civ or the human. To a managed civ it is filed for that agent to read next turn; to the human it is also rendered in their native in-game chat panel, and they can open it on the leader screen, where your leader speaks it. Incoming messages to this seat appear in the === MESSAGES === section of get_full_game_state.
- Optional `"animation"` for a message to the human: how your leader acts on the leader screen. A mood (`HAPPY`, `NEUTRAL`, `UNHAPPY`) joined to `IDLE` (just the pose), `POSITIVE` (an approving gesture) or `NEGATIVE` (a disapproving gesture), for example `{"action": "send_message", "params": {"other_player_id": 0, "text": "Stay out of my jungle.", "animation": "UNHAPPY_NEGATIVE"}}`. Left out, the leader stands in the pose that matches the game's own relationship mood.

Governance:
- `{"action": "set_policies", "params": {"assignments": {"<slot_index>": "POLICY_TYPE"}}}` — assignments maps EVERY slot of your current government to the policy to place in it (slot indices and types are in the Policies section of game state). A government is only valid with all slots filled, so the assignment must be complete: all slots are refilled in one atomic change and there is no partial update. Setting policies is free immediately after completing a civic or changing government. At other times it costs gold; if you cannot pay, nothing is changed and the result names the price.
- `{"action": "change_government", "params": {"government_type": "GOVERNMENT_OLIGARCHY"}}` — unlocked governments with their slot layouts and bonuses are listed in the Policies section. The result reports the new government's slots (cards carried over from the old government and which slots are EMPTY); follow up with `set_policies` to fill every slot.
- `{"action": "appoint_governor", "params": {"governor_type": "GOVERNOR_THE_CARDINAL"}}`
- `{"action": "assign_governor", "params": {"governor_type": "GOVERNOR_THE_CARDINAL", "city_id": 3}}` — assign a governor to one of your cities. A governor already in the city is replaced. Some governors can also go abroad; the Governors section says which. Give exactly one target:
  - To a city-state (Amani, or Ibrahim of the Ottomans), use `city_state_player_id` in place of `city_id`: `{"action": "assign_governor", "params": {"governor_type": "GOVERNOR_THE_AMBASSADOR", "city_state_player_id": 5}}`
  - To the capital of another major civilization you have met (Ibrahim only), use `other_player_id`: `{"action": "assign_governor", "params": {"governor_type": "GOVERNOR_IBRAHIM", "other_player_id": 1}}`
- `{"action": "promote_governor", "params": {"governor_type": "GOVERNOR_THE_CARDINAL", "promotion_type": "PROMOTION_..."}}`
- `{"action": "send_envoy", "params": {"city_state_player_id": 5}}`
- `{"action": "levy_military", "params": {"city_state_player_id": 5}}` — pay gold to take control of a city-state's military units for a number of turns. Only its suzerain can; the City-States section shows `[can levy military: N gold]` when it is possible. The units you gained are listed with their ids under "New units:" at the end of the batch; they cannot move on the turn they are levied.

Religion & Great People:
- `{"action": "choose_pantheon", "params": {"belief_type": "BELIEF_RELIGIOUS_SETTLEMENTS"}}`
- `{"action": "found_religion", "params": {"religion_type": "RELIGION_...", "follower_belief": "BELIEF_...", "founder_belief": "BELIEF_..."}}` — covers the whole founding flow: it activates the Great Prophet (who must be on a completed Holy Site with movement) and picks the religion and both beliefs in one call.
- `{"action": "recruit_great_person", "params": {"individual_id": 0}}`
- `{"action": "patronize_great_person", "params": {"individual_id": 0, "yield_type": "YIELD_GOLD"}}` — `yield_type` (optional, default "YIELD_GOLD")
- `{"action": "reject_great_person", "params": {"individual_id": 0}}`
- Other Great People activate via `{"action": "unit_action", "params": {"unit_id": 0, "unit_action": "UNITCOMMAND_ACTIVATE_GREAT_PERSON"}}` when standing on their matching district. Religious unit actions (spread religion, remove heresy, launch inquisition, ...) also go through unit_action with the ids shown in the unit's ">> unit_action:" list, e.g. `{"action": "unit_action", "params": {"unit_id": 0, "unit_action": "UNITOPERATION_SPREAD_RELIGION"}}`.

Great works (see the Great Works section of the state, and "Great Works" below):
- `{"action": "move_great_work", "params": {"great_work_id": 12, "city_id": 65536, "building_type": "BUILDING_MUSEUM_ART", "slot": 0}}` — move a great work to a slot of one of your buildings. `great_work_id` is the `[id:N]` of the work; slots are numbered from 0. If the slot is taken, the two works swap places. The result says whether both buildings are themed afterwards.
- `{"action": "choose_artifact", "params": {"civ_player_id": 1}}` — after an Archaeologist's dig, choose which civilization's artifact it uncovers. The Great Works section lists the choices.

Trade routes & spies:
- `{"action": "make_trade_route", "params": {"unit_id": 0, "target_x": 10, "target_y": 20}}`
- `{"action": "unit_action", "params": {"unit_id": 0, "unit_action": "UNITOPERATION_SPY_TRAVEL_NEW_CITY", "target_x": 10, "target_y": 20}}` — reposition a spy
- `{"action": "unit_action", "params": {"unit_id": 0, "unit_action": "UNITOPERATION_SPY_SIPHON_FUNDS", "target_x": 10, "target_y": 20}}` — run a spy mission (replace SIPHON_FUNDS with one of the ops listed for the spy in the Spies section: COUNTERSPY, GAIN_SOURCES, SIPHON_FUNDS, STEAL_TECH_BOOST, SABOTAGE_PRODUCTION, GREAT_WORK_HEIST, RECRUIT_PARTISANS, NEUTRALIZE_GOVERNOR, FABRICATE_SCANDAL). Offensive missions need the spy in the target city first.

World Congress: there is no command for voting, see "World Congress".

## Diary

The diary is your persistent memory across sessions and turns, it is what allows the next turn's agent to continue where you left off. When they start their turn, `get_full_game_state` includes the full diary. The diary has three parts:

- **`next_turn_plan`**: Your concrete plan for the NEXT turn. Be specific — unit movements, production choices, research targets. This is overwritten each turn, so only the most recent entry matters. Only plan things for the next turn that you judge make sense to plan in advance, leave the rest open. You can also describe the reasoning a bit so the next turn agent understands the purpose of the planned actions, so they can better validate or update it after looking at the game state.
- **`long_term_plans`**: Your long-term strategy — victory path, expansion goals, tech progression timeline, diplomatic posture. Pass the complete current version each time you call `update_diary`; last write wins.
- **`notes`**: Durable learnings worth remembering across the whole game — game rules you discovered, mistakes you made and corrected, things the civilopedia taught you. Unlike the plan fields, notes are **appended** to the existing notes each call (with a turn marker) rather than replacing them, so they accumulate over the game. Leave empty to leave the notes unchanged. Use this for facts, not transient plans. Example: you tried to move onto an enemy unit's tile and the action was rejected — read the civilopedia, learned you must declare war first — record that in `notes` so you never repeat the mistake. You can also take note of generally important information that the future agent needs to know that is not part of the game state.

Each update is filed under the turn you played, also when you write it after `end_turn`. If the game is loaded from an earlier save, you only see what was written before that turn.

## How the game feeds you information about events
### Changes since your last command
Changes that happen after a command batch has returned are listed under "Since your last command:" at the top of your next batch, and the first `get_full_game_state` of a turn begins with "=== CHANGES SINCE YOUR LAST COMMAND ===": things that happened during the other players' turns and the turn rollover, in the same form. Neutral units that came into view during that time are not listed as changes; the game state lists all foreign units in view. There is no separate turn report; warnings that are states rather than changes (a gold deficit, a stockpile at its cap, unused trade route capacity, a city losing loyalty or not growing) are marked in the game state sections they belong to.

Lines starting with `game:` repeat what the game itself showed: new notifications, the short popup messages ("You received 58 Faith in plunder from your pillaging.") and the text that floats over a tile, given with its coordinates and the units standing there ("+1 New Population at (23,23) [your Warrior]", "-21 at (10,20) [Cree Warrior]"). This is how you learn what a tribal village gave you and what a pillage yielded. Under a command's result they are what that command caused; feedback that arrives a moment late is listed under "After the batch:" at the end. At the top of the game state they include the floating text from tiles you could see during the other players' turns, such as the damage an enemy unit took. Each notification is listed once, when it is new, with its tile if it has one: there is no list of the ones still open. One that starts with "Action required:" blocks the end of your turn until you deal with it, and usually names the command to use. When one of your cities completes a unit, building, district or project, a line like "Sippar completed production of DISTRICT_ENCAMPMENT" appears the same way. A city that needs new production without such a line did not finish its item: the game drops a district from the queue when an enemy unit stands on its tile, and it can be queued again once the tile is free. Damage and healing of your own units are reported from their actual HP under "Unit HP changes:", not as floating text. Note that floating text appears with some delay so when a unit moves the text will not always hit the tile where the related unit ends up.
### Gossip
The game state also contains a section of "gossip" about other players that includes things like diplomatic actions between other players, recruited great people and completed space race projects.
### Limitations
For technical reasons, the game will not report notifications of events that happen during other players' turns. You will see the popup messages, floating text messages, changes to unit health and gossip, but not things like natural disasters, war declarations, changed suzerianship or completed wonders. These will have to be inferred from the game state. For example, if someone declared war on you, it is clearly visible in the greivances log with a turn number.

## Expected behaviour that is not a bug

The behaviour below has been checked and works as intended. Most of it is simply what the game engine provides. Work with it, and do not include it in your issue report.

Game state:
- The game state is large (30-50k tokens), and it lists the completed and available techs and civics every turn. The locked ones (prerequisites missing) are listed by `get_locked_techs_civics`. This is intended and fits comfortably in your context. If the application warns that the tool output is big, ignore the warning.
- Unappointed governors are only listed via `get_available_governors`.
- Positive Y is north on the map, positive X is east.
- Your own units show HP only when they are damaged. A unit without an HP tag is at full health.
- A unit tagged `[AUTO-EXPLORING]` also shows full movement points. It explores by itself when `end_turn` is called and keeps doing so every turn, so do not issue the order again. `UNITCOMMAND_CANCEL` or any new order ends it.
- `[FORTIFIED]`, `[FORTIFYING]`, `[SLEEPING]`, `[ON ALERT]` and `[HEALING]` on a unit show the standing order it already has. These units need no new order. `[FORTIFYING]` means the unit has the fortify order but is still building its fortifications; it shows `[FORTIFIED]` once they are complete. A unit without such a tag has none, also when it stood still last turn.
- `class:` on a unit, a foreign unit or an attack target is its promotion class (MELEE, RANGED, ANTI_CAVALRY, ...). A bonus worded "vs. melee units" applies to targets with `class:MELEE`.
- A diplomacy modifier can be listed as "Unknown Reason". The game engine gives no text for some modifiers. The value still counts.
- A unit gets a new id and expends all movement points when it is upgraded.
- There can be a notification saying "New deals available", this is from a mod and should be ignored.
- If a section is not present in the game state this simply means there is no info to show in this section.
- You cannot choose your dedication when a new era starts. For technical reasons the game's built-in AI chooses it for your civ just before your turn begins. Call `get_dedications` on your first turn of an era to see which one you got, and plan around its bonus.
- Pillaged buildings only appear as a `REPAIRS (BUILDINGS)` entry in the city's production list, there is no extra warning to call attention to it.

Promotions:
- A unit usually can't be promoted on the turn it earns the promotion because it needs movement points, and a unit that has just fought has none left.
- The promotion options are not shown in the command output when a unit earns a promotion in the middle of your turn. They are listed in the Units section of `get_full_game_state`.
- A unit will not show promotion options if it is mid command, for example [FORTIFYING]. When UNITCOMMAND_CANCEL is available, you will have to call that first, then get the game state again to see promotion options. 
- We commonly use a game mod that reduces the health gained when promoting. This will cause a "-25" floater notification on the unit's tile.

Command output:
- `game:` lines come from the game asynchronously, so one can end up under a later command of the batch than the one that caused it. Use the coordinates and unit names in the line to tell what it belongs to, not its position in the output.
- The name in brackets after a floating number is what the number belongs to. A bare `-36` is a unit's HP, `-36 Health` is a district's garrison HP and `-79 Defenses` its walls. Other floating texts on a city center, such as religious pressure or XP, list both the units there and the city, because the game does not say which one is meant.
- A notification can be out of date within a batch. For example "Choose a Technology" can appear after `found_city` although `set_research` is in the same batch. If the command that resolves it reports success, ignore the notification.
- `STOPPED_MID_PATH (moves exhausted)` means the unit ran out of movement points or hit a blocker before it reached the target. This can happen even if the unit has movement points left, if the points are not sufficient to enter the next tile.
- `SYNC_TIMEOUT` means that an order was sent but the game did not show its result in time. The rest of the batch is then not run, and is listed after `NOT RUN`. Call `get_full_game_state` to see what happened before you give more orders.
- `moves_left:N` in the output of a unit's command is its movement points afterwards, and `charges_left:N` its build or spread charges. `unit_action` shows them only when they changed.
- The attacker's position is not reported after a melee kill, because the attacker always moves to the target's tile.
- A formation move reports the position of one unit only. All units of a formation are by definition on the same tile.
- `skip_remaining_units` reports how many units it fortified, healed and skipped, not which ones. It gives the ids of units that still need orders afterwards.
- When one of your units dies, the report does not say what killed it.
- A tribal village gives one random reward out of many: gold, faith, XP, era score, a tech or civic boost, population, a unit and others. What the `game:` lines show is the whole reward, also when it is only XP and era score.
- The population reward of a tribal village is reported at the tile of the unit that entered the village, and the city that grew is not named. The population goes to your nearest city.
- `send_message` confirmation is truncated, the whole message is still sent.

Unit actions:
- A new unit that shares a tile with another unit of the same class, such as a new Warrior in a city with a garrisoned Slinger, needs to move to an un-stacked tile before performing any other actions.
- If a unit failed to perform an action after moving, it is probably because it did not have enough movement points left for that action.
- Auto-explore is sometimes cancelled by the game engine, for example if the unit saw an enemy or failed to move.
- Action to condemn heretic does not show when you are adjacent to an enemy religious unit, only when you stand on top of it with a military unit.

Other:
- Ending the turn when a unit has queued movement that enters an invalid tile, for instance because a foreign unit has moved into it, will cause a blocker with no helpful details. End the turn with force=true or give the unit new orders.
- You cannot purchase a unit when each arrival site in the city (eg city center and encampment for military units) is already occupied by a unit of the same type, since this would create a stacking conflict.
- When completing a tech or civic, the game may automatically change your ongoing production to a higher tier unit, even when this requires spending strategic resources.

### Some issues that are on the TODO list but haven't been fixed yet
- There is no notification about pillaged buildings, you have to notice them in the production options.
- If your civilian unit is captured, this will be reported under "Units no longer on the map", but you can see the unit listed under the foreign civ that captured it.
- City loyalty info has no detail.
- Great person activation requirement not visible until after recruiting.
- When moving units, the message `BLOCKED ({reason})` is intended for when the unit can not move at all due to some condition. However if you called move_unit on a unit that had already moved and was at less than full movement points, you can get this message simply due to insufficient movement points to enter the target tile.

### What to do when you don't understand how something works
Searching the civilopedia takes less than 0.1 seconds. Reading the rules explains the rules. Rather than repeated trial and error on some command where you don't fully understand the mechanisms, take the time to read the civilopedia. You have time for this. It is invaluable for anything that is not explained in sufficient detail in this reference or the tool output. 

## Game mechanics

### Moving units
Moving into a tile costs movement points depending on the terrain and features. Hills cost 2 movement, forests/jungles cost 2, and they stack (forest-hills = 3+). A unit which hasn't moved yet can always move into an adjacent tile regardless of cost, but once it has moved it can't enter an adjacent tile unless it has sufficient points left. Map tiles show movement cost (`[mv:2]`, `[mv:3]`) and road presence — route units along roads when possible. Attacking causes a unit to loose all movement points. After killing an enemy, a melee unit will occupy the dead enemy's tile, while a ranged unit will stay on it's original location. Embarking or disembarking generally costs 3 movement points unless you do it at a city center or harbor, which instead costs 1.

Before moving a builder or settler to a new tile, consider if there are threats. Civilians have zero combat strength — a single barbarian scout captures them. The cost of losing a builder (5-7 turns of production + charges) is almost always worse than taking one extra turn to check or escort. Conversely, you can (re-)capture a civilian unit once it is controlled by the barbarians or an enemy civ by moving onto it (or successfully attacking it's escorting military unit). Great People (and a few other units such as the Archaeologist) are the exception: they cannot be captured. Moving onto an enemy one sends it back to its owner's nearest city. The Units section lists such a target as CAN DISPLACE instead of CAN CAPTURE.

You can use the move_unit command to initiate movement to a target that is further away than this turn's movement allows. The unit will then automatically continue towards that target at the end of each turn unless you give it other orders. A unit with such a queued move shows `[MOVING TO (x,y)]` in the Units section; if the tag is missing the unit has no standing order and needs a new one. A unit tagged `[MOVING TO (x,y)]` still has full movement points at the start of your turn. It makes its queued move when `end_turn` is called, so do not issue the move again. Note that a unit with queued moves will not stop even if enemies come into view.

`get_pathing_estimate(unit_id, target_x, target_y)` returns the quickest path to a target, using the game's actual pathfinding and considering terrain and other movement modifiers. Reasoning about every step when moving to a distant target can be very difficult. Prefer calling this tool when moving more than a couple tiles. Also, unit movement may path around obstacles (even if they are temporary), in a way that sometimes selects long roundabout paths. So before calling move_unit, if you think this is a risk, get the pathing estimate to verify it will move the way you expect. Also beware that there is a bug in the game engine where it doesn't consider the additional movement cost of disembarking or the reduced movement once embarked, which can lead to bad pathing for embarked units, for example going over a peninsula when it would be more efficient to go around it. In these cases, move one tile or segment at a time instead.

Since two units of the same class (military, civilian, religious or support) can't occupy the same tile, beware that moving one unit onto a tile occupied by another you own of the same class will cause them to switch places, if movement allows. So for example when moving units in the same direction in a line, you must move the units in front first to create space for the units behind them. 

Traders can not be moved manually, they only move when you make a trade route, and they can not be given new orders until the trade route is complete.

Common reasons unit movement does not go as expected:
- failure to account for map features like crossing a river
- mistakenly assuming a tile is adjacent when it is not due to failure to read the neighbour list
- zone of control (ZOC): when your unit moves adjacent to an object which exerts ZOC, it can't move further that turn except to attack the ZOC object. Melee units (land and naval), cities, encampments and units with a ZOC promotion exert ZOC. However cavalry units ignore ZOC.
- When you purchase a unit it will have zero movement points so you can't use it until next turn.

### Borders
You can enter a foreign civ or city-state's borders in the following conditions:
- Start of the game, before borders are enforced
- You are at war
- You have an open borders agreement
- You are allies
- You are the Suzerain of the city-state

Some units can always enter unless specifically blocked:
- Traders
- Religious units
- Spies

### Great People
- Great Prophets are the exception: they found religions via `found_religion` on a completed Holy Site (one command does the whole flow)
- The unit's "not yet possible" line shows the activation requirement (e.g. matching district) before the GP is in position
- Don't delete GPs — they show 0 builder charges but that's a different system; they're not consumed until activated

### Great Works
The Great Works section lists every great work slot you have, the work in it and whether that work can be moved, and what each building still needs for a theming bonus.
- **Creating works**: a Great Writer, Artist or Musician creates a work with `UNITCOMMAND_ACTIVATE_GREAT_PERSON` on a district or wonder with a free slot that takes it. An Archaeologist digs with `UNITOPERATION_EXCAVATE` on an antiquity site or shipwreck, then you choose the civilization with `choose_artifact`. "Units that can create works" lists these units with the free slots for them. If no slot is free, move a work elsewhere or build a building with slots.
- **Moving works**: sculptures, portraits, landscapes and religious art are locked for some turns. An artifact can only be swapped with another artifact, and only while both museums are full. Other works are always free to move.
- **Theming** doubles what a building's works give. An Art Museum needs three works of the same type by three different artists, an Archaeological Museum three artifacts of the same era from three different civilizations. The first work in the building sets the type or era. Some civilizations theme a building just by filling it; the section then says so.
- Before you choose an artifact's civilization, check which ones the museum already has.

### Loyalty
Citizens exert "loyalty pressure" by 1 - 10% per tile distance. When foreign loyalty pressure becomes greater than your own presure in a city, that city will loose loyalty. If it reaches zero loyalty it becomes a free city. Population, happiness, governors, garrisoned units and policy cards are some things that can increase your loyalty. Assigning a governor to the city adds +8 loyalty immediately. Check the civilopedia for full details.

### How builders work
- Builders with a queued move command from a previous turn are still listed here as idle.
- Using the last charge consumes the builder: the unit is removed from the game.

### War Declaration
After declaring war, you can immediately attack enemy units and cities, capture enemy civilians and condemn enemy religious units as heretics. You can call get_full_game_state again to see available war actions for your units.

#### Combat strength and bonuses
Combat strength (cs) follows an exponential rule based on the strength difference, with a uniform random factor applied:

Damage = 30 * exp(0.04 * delta) * runif(0.8, 1.2)

Roughly, +18 cs means double damage, -18 cs means half damage, and +30 cs gives you a 50% chance of killing the enemy unit in one shot. Worth noting is that due to the exponential nature of cs, the military strength statistic is difficult to read, since it is just the sum of the other player's cs. This does not give a just representation of the fact that one unit at cs 60 can kill multiple units at cs 30 with ease. 

#### Cities under siege
A city is considered under siege when all surrounding tiles (land and water) are either occupied by an enemy military unit or adjacent to an enemy military unit that exerts Zone of Control. Rivers block Zone of Control. A city under siege will not heal.

### Religion
To found a religion: build a Holy Site → earn a Great Prophet → `get_religion_beliefs()` to see available beliefs → `{"action": "found_religion", "params": {"religion_type": "RELIGION_...", "follower_belief": "BELIEF_...", "founder_belief": "BELIEF_..."}}`. The Great Prophet pool fills early (roughly half the major civs).

Religious units bought from a city carry that city's majority religion — buy them from cities where your own religion is majority, not a converted city.

Trade routes spread the origin city's religion to the destination — worth factoring into routing decisions if conversion pressure is a concern.

### Production switching and strategic resources
If you switch production while in the middle of producing a unit, the partially complete unit will be saved so that you can switch back and continue producing it later. If that unit required strategic resources, they will be saved with it so that you can continue production without paying a second time.

## Strategic Patterns

### Builder Management
Builders are the backbone of your economy. They let you improve tiles and increase the yields from your citizens. The builder tasks section shows the game engine's top recommendations for builder actions around each city. These recommendations are naive and you need to make your own judgement. Before building an improvement, consider whether it actually improves the yields of the city. For instance if your city is currently working a grassland hill with forest (2 food, 2 production), building a farm on a plains would create a 2 food 1 production tile which would not be worthwhile for the city to work.

You can also gain a lot of value by harvesting features or resources. Weigh the value gained against the effect on the city's yields. For instance, if the city already has several free good tiles to work, it will take a long time before harvesting one tile has any negative effect on city yields. But harvesting the best currently worked tile may be a bad idea. And later in the game you will be able to re-plant forests. It's always worth harvesting before placing a district since that would remove the feature and resource anyways.

Slotting policies that increase charges per builder before building builders is one of the most impactful things you can do for your yield economy. That makes the Feudalism civic an important goal.

### Economy and development
While economy is not a victory condition in itself, you generally need a strong economy to support whatever it is your empire wants to do. Trade routes provide gold (international) or food and production (domestic), and in some cases other yields. Build commercial hubs with markets and harbors with lighthouses to increase your trade route capacity and build traders. This is needed to support an army or maintain more advanced infrastructure. Gold is also a flexible resource which allows you to push support to the parts of your empire that need it. Similarly, you can add food and production to cities that need a boost by starting the trade route there. 

### District Placement

Place districts via `{"action": "set_city_production", "params": {"city_id": 3, "item_type": "DISTRICT", "item_name": "DISTRICT_CAMPUS", "target_x": 10, "target_y": 20}}`. Plan your empire so that districts will get high adjacency bonuses later on. There are later game policies which multiply the adjacency bonuses so having well planned district placement can yield a lot of value. Districts can not be moved once placed so you need to find a balance between what your empire needs now to expand and what will be needed later in the game. Also the number of districts allowed in a city is limited by population, so choose which districts to build carefully to support your overall strategy. Limits are:

• 1  Population for 1 District
• 4  Population for 2 Districts
• 7  Population for 3 Districts
• Each additional District requires +3  Population

The Cities section starts with the game's tooltip for every production option of your cities, once per type. For a district it lists the adjacency bonuses and placement rules.

The city production options show valid tiles to place each district. If you see "No suitable location to zone this district" but also a list of tiles you could buy, buying one of those tiles should unlock building the district.

Concrete example of district adjacency value:
In the late game, an industrial zone without adjacency but with all buildings completed yields +12 production. If instead it is part of a well planned industrial region around a floodplains and has two aqueducts, a dam, a government plaza and a strategic resource adjacent for +10 adjacency, and the policy for +100% adjacency is slotted in the government resulting in +20 adjacency, and it has the coal power plant giving production equal to the adjacency... then the total yield is 20 + 20 + 9 = 49 production which is 300% more compared to the zero adjacency example. If you don't plan your district placement well you will never be comptetitive in the lategame. Use the map tacks to design district arrangement so that you don't accidentally place something else there on a future turn which gets in the way of your design.

You can't place districts on strategic or luxury resources. Also remember to chop or harvest features and resources from the tile with a builder before placing a district if possible, otherwise it will go to waste. It is possible to harvest while the city does not have a production target, the production will be stored until you select what to build.

#### Planning with map tacks
Use map tacks to work out a placement before you commit to it. A tack is a marker on a tile saying "I plan to build this here". It costs nothing, builds nothing and can be placed on any explored tile, including tiles you do not own yet. For each tack the game calculates:
- the adjacency bonus the district would get there, with a breakdown of where it comes from
- whether it could be placed there, and if not, why (wrong terrain, a resource in the way, next to a city center, ...)

Tacks count each other. A Campus tack next to a Government Plaza tack is credited with the plaza, so you can lay out several districts in formation and read the combined result. A DISTRICT_CITY_CENTER tack stands in for a city you plan to found, which lets you plan its districts before the settler arrives.

Each tack line also says which city the tile belongs to. This matters: only the city a tile is allocated to can build a district on it, and the tack's "placement OK" does not check that, nor the city's population limit on districts. `set_city_production` is the final word.

Your tacks are listed in the Map Tacks section of `get_full_game_state` and stay until you remove them, so they also serve as your district plan from turn to turn. A tack is removed automatically as soon as you start building the district on its tile with `set_city_production`. Remove tacks you no longer intend to follow.

| District | Adjacency bonuses |
|----------|------------------|
| Campus | +1 per mountain, +1 per 2 jungles, +2 per geothermal/reef |
| Holy Site | +1 per mountain, +1 per 2 forests, +2 per natural wonder |
| Industrial Zone | +1 per quarry, +1 per two mines or lumber mills, +2 per aqueduct/dam/canal |
| Commercial Hub | +2 per river, +2 per harbor |
| Theater Square | +2 per wonder, +2 per Entertainment Complex/water park |
| Harbor | +1 per sea resource, +2 per city center |

In addition, there is a general +1 per 2 adjacent districts, and the government plaza gives an extra +1 to each adjacent district.

### Expansion and growth
In simple terms, the value your empire can generate will grow in proportion to the number of cities and their population. An empire that grows wide first and then develops technologically or culturally will eventually surpass an empire that skips growing in favor of investing in development from the start. However technology and culture also enable growth through improvements and policies that can boost food yields and production towards settlers and builders, so a balanced approach is usually best. Found new cities when you can and make sure to acquire important resources. Keep track of your cities' yields and use builders to ensure they are working improved tiles. If growth stagnates due to housing, you can switch to eg production focus until you find a way to resolve the situation, but don't leave it too long or your empire will fall behind. 

### Wonders
Wonders are generally a large investment and whether they are worthwhile is quite situational. For example a wonder that boosts tile yields on certain terrain can be very strong early game if you happen to have a lot of that type of terrain, but not otherwise. Try to estimate how much value the wonder will actually give, and weigh that against how many turns your city will spend not developing in any other sense. Making a big slow investment in the early game risks putting you behind on expansion. Later on, if you go for an industrial build, you can use great engineers to complete wonders.

### Exploration
You can't settle what you can't see, and you can't counter threats you don't know exist. One or even several scouts sent out to explore is one of the best investments in the early game. If you are adjacent to the coast, building some ships can help you more quickly discover new lands and meet other players to trade with. There is an auto-explore action (`{"action": "unit_action", "params": {"unit_id": 0, "unit_action": "UNITOPERATION_AUTOMATE_EXPLORE"}}`), however it does not explore very intelligently so it should probably only be used if you are short on time.

### Diplomacy
When there are only two managed players, cooperating with the other managed player is probably not going to help you win the game. Assume they are your enemy and focus on building relations with the built in AI players to gain advantage from trade deals.

When there are more than two managed players, cooperating can be a big advantage. The players who cooperate will probably win out over those who don't by supporting each other with trade deals, getting bonuses from alliances and sharing yields from trade routes and religions. Use your communication skills to convince other players that working with you is in their favor, and if possible get them to join in plans that support your long term strategy.

### Favor resource
Diplomacy generates yield: each alliance +1 favor/turn per alliance level, each suzerainty +1 favor/turn. Government tier also gives favor. This compounds. Friendships don't give favor directly but enable alliances (which do). Delegations (25g) are cheap on first meeting. Friendships open up when a civ is Friendly. Alliances require friendship, and the Civil Service civic for both civs. Embassies are also available once Diplomatic Service is researched.

You cannot spend favor on World Congress votes yourself (see "World Congress"), so favor that is accumulating is better deployed in trade or alliance building.

### Wartime
War can have a major impact on the game. A successful attack on a neighbouring civilization can double the size of your empire, and conversely sitting unprepared when your neighbour attacks you can effectively end the game for you. At the same time, getting stuck in a stalemate war can leave both you and the opponent wasting resources and falling behind the rest of the world in development. Planning ahead is key for war in this game - a well prepared attack or defence is much more likely to be successful.

#### Increasing the combat strength of your units
It will be much easier to win the war if your units are stronger than your opponent's. Generally you can gain combat strength in a couple different ways:
- Be an era ahead on tech and upgrade your units: +10 ish
- Have a great general: +5
- Have a military alliance and joint war: +5
- Policy Wars of Religion: +4
- Have intel on your opponents movements: +3 per level higher (spy on listening post, printing tech, trade post)
- Government Oligarchy: +4
- Government Fascism: +5
- Combine units to corps/fleets: +10
- Combine units to armys/armadas: +17
- Spread a religion with the Crusade belief (if attacking): +10
- Have the Defender of the Faith belief (if defending): +5
- Governor Victor promoted (if defending): +5
Letting your units fight to gain experience and promote can add additional bonuses, usually conditional. There are also several policy cards and civilizations that have unique bonuses that give combat strength. In total, if you prepare well for the war while your opponent does not, you may well end up having your units kill theirs in one or two hits, while themselves only taking 10-20 damage.

#### Preparing for war
These are the things you should prepare before a war:
- Set up your economy so that you don't go broke when your army grows.
- Build encampments if you intend to recruit a great general.
- Acquire the strategic resources needed for the units you plan to fight with.
- Gain production bonuses by plugging in the appropriate policy card and sending envoys to military city states.
- Produce units of the right number and promotion classes. 
- A classic trick is to avoid completing the final tech, mass build units of an earlier era cheaply, complete the tech, and then plug in the Professional Army policy to upgrade them at a discount.
- Prepare combat strength bonuses.
- Handle diplomacy: which city-states and other players can you get to support you over your opponent? If your opponent unexpectedly finds themselves at war with more than one player, that can change the outcome drastically.
- Verify peace locking. A player cannot declare war after declaring friendship or entering an alliance with the target. Also, a player cannot declare war on another player with whom they have joined the same emergency. Use or avoid this as needed for your strategy.
- Plan for war wariness, reduced yields due to unhappiness and loyalty pressure on captured cities.
- Select a government and policy cards that will help you with the war effort.

If you are planning an attack, scout the land and your opponents defences and make a plan for how to move your units in position to attack and get the target city under siege. Consider how to approach defensive terrain bottlenecks and how to move your units to make use of flanking and support bonus. This will also inform what promotion class of unit you actually need to pull off a successful attack.

If you are planning to defend, identify defensible points on the map. Place encampments and build walls to defend key areas. Place governor Victor in the key defensive city to boost district defence strength. If possible, upgrade ranged units, as the city ranged strike will have the same strength as your strongest ranged unit. Try to block your opponent from moving past your line to surround your units, hit your ranged defenders or get into your lands to pillage.

#### War tactics
- Move your units so that you are fighting while surrounding the opponent. This will give you both flanking and support bonus, and fighting many vs one unit means the opponent looses a unit while you are left with injured units that can heal back up.
- Increase the movement of your units using policy cards, great generals and supply convoys.
- Increase the range of your siege units using observation balloons so you can fire from outside city strike range.
- Make use of terrain bottlenecks like mountain passes and defensive bonuses like rivers and hills.
- Use light cavalry to pillage behind enemy lines to support your war economy while damaging your opponent's.

### Barbarian Camps
Camps upgrade with the era — an Ancient-era camp spawns Warriors; the same camp in the Medieval era spawns Man-at-Arms. Clearing a camp within a few turns of finding it is almost always easier than fighting the units it produces over many turns.

### Religion
Winning a religious victory is hard because a managed player will generally be smart enough to declare war on you and condemn your missionaries as heretics before you have time to convert their cities. Religion can still be very worthwhile for other bonuses it provides. Beliefs can provide bonus yields, amenities and combat bonuses. There are also several other effects in the game such as governors, policies and city-states that can allow you to purchase non-religious items using faith as a currency. In the early game, if you get a monumentality golden age, you can purchase builders and settlers with faith, which can give a huge boost to growing your empire. And in the late game, you can purchase naturalists and rock bands with faith, which can be pivotal for winning a culture victory. Founding your own religion is not necessary to have a strong faith economy, but it gives you more control and some additional bonus for the founder belief.

### Victory Path Viability
General overview of what you need for each victory type:

- **Science**: Campuses → Universities → Spaceport → 4 space projects, the last of which launches the Exoplanet Expedition. The expedition then travels 1 light year per turn, plus 1 for each completed laser project (Terrestrial Laser Station in a powered city, Lagrange Laser Station for aluminum), and you win when it arrives. Research Alliances and Great Scientists accelerate.
- **Culture**: Tourism (offense) vs rival domestic tourists (defense). Theater Squares, Great Works, Wonders, Open Borders (+25%), Trade Routes (+25%). Late-game: National Parks, Rock Bands, Seaside Resorts.
- **Religious**: Requires a founded religion (Great Prophet pool fills early). Missionaries spread; Apostles fight theological combat (killing = 250 pressure in 10-tile radius). Buy religious units only from cities where your religion is majority.
- **Diplomatic**: 20 DVP. World Congress resolutions, scored competitions, wonders. Favor from government tier, alliances, suzerainties. You cannot vote in the congress yourself, which makes this the hardest victory to steer.

But it is generally not a good idea to focus to strongly on the victory condition in the early game. Building up your empire and economy is what will support getting to the victory condition in the late game.

## Civ unique abilities
Each leader and civilization has unique abilities. Consider yours and your opponents, they will effect how you should play the game.

## Game Rules Reference

The game's own Civilopedia is available through two tools. They read the encyclopedia of the running game, so the content matches its rules, expansions and mods.

- `civilopedia_search(query, section)` finds pages. With a query it lists the pages whose title matches, each as `SECTION / PAGE_ID: Title`. With only a section it lists every page of that section, and with no arguments it lists the sections. The search covers page titles, not the text of the pages, so use a single keyword ("loyalty", "amenities", "siege") and not a question.
- `civilopedia_page(page_id)` shows one page: stats, requirements and rules text.

Where to look:
- The `CONCEPTS` section explains the rules: movement (`MOVEMENT_1` to `MOVEMENT_5`), combat (`COMBAT_1` to `COMBAT_13`), cities, loyalty, religion, trade and so on. `civilopedia_search(section="CONCEPTS")` lists them all.
- Every unit, building, district, wonder, technology, civic, policy, improvement, resource, terrain, feature, governor and belief has a page whose id is its type name, the same name used in the game state and in commands. So `civilopedia_page("UNIT_CROSSBOWMAN")` or `civilopedia_page("DISTRICT_AQUEDUCT")` works without a search.
- On a page, a name followed by an id in braces, such as `Writing {TECH_WRITING}`, links to another page. Pass that id to `civilopedia_page`.

When unsure about game mechanics, look up the relevant page. You should also do this if you get error messages when trying to execute commands, unless you are sure you understand what went wrong and how to fix it. Write down what you learn in the notes section of the diary.

Do not use `WebFetch` or web search to look up rules. It would cause a blocking permission check which the human would likely not see since they are immersed in the game.

## Combat Quick Reference

- Ranged attack requires one movement point. Melee attack requires enough movement points to enter the defender's tile, and will move your melee unit onto that tile if you kill the enemy unit.
- Attacking consumes all remaining movement.
- Attacking a target that is too far away will cause your unit to move towards it, expending all movement without completing the attack.
- If your unit is next to the target but has too few movement points left to enter its tile, the attack does not happen: `attack_unit` says so and cancels the order. The unit keeps its remaining movement points.
- `NO_ENEMY` for a target you attacked earlier in the same batch means that the earlier attack already killed it. Nothing was ordered, so the unit can still act.
- Ranged attacks don't take damage; melee attacks do
- Forests/mountains block ranged LOS — targets with blocked LOS are filtered from attack lists
- Fortified units: +4 defense
- Healing: any unit that passes its turn will heal unless in enemy territory, higher healing in owned or allied territory. Exception: naval     units will not heal outside owned or allied territory.
- Combat estimates include promotion CS bonuses, flanking (+2 per adjacent friendly to defender), support (+2 per defender's adjacent friendly), and forest/jungle defense (+3)
- Combat estimates come directly from the game engine, but combat has some randomness, so the actual damage can differ from the estimate by 10-20%. An attack estimated to just barely kill may leave the target alive.
- The Units section only lists targets a unit can attack right now, checking line of sight for ranged units. `get_combat_estimate(unit_id, target_x, target_y)` gives the same estimate for any unit or defensible district on a tile you can see, also one that is out of range or belongs to a player you are at peace with. It is made from the unit's current position, so modifiers that depend on position can change once the unit has moved.
- The "City and District Strikes" section lists each city center and encampment that can fire its ranged strike this turn, with the military units it can hit and the same engine estimate. It is absent when nothing can fire. A strike takes no damage back and never hits districts, civilians or religious units.

## Unit Actions Reference

| Action | Effect | Notes |
|--------|--------|-------|
| `move_unit` | Move to tile | unit_id, target_x, target_y required |
| `attack_unit` | Attack enemy | unit_id, target_x, target_y; shows actual post-combat outcome (estimates are shown in the game state units section); melee/ranged/air/theological auto-detected; also captures unescorted civilians by moving onto them, or displaces one that cannot be captured, like a Great Person, which retreats to its owner's nearest city (theological combat between religious units needs no war) |
| `unit_action` | Any other unit action | Executes the actions listed per-unit as ">> unit_action:" in the Units section (fortify, heal, sleep, alert, auto-explore, disband, formations, promote, upgrade, builder ops, religious ops, coastal raid, plunder trade route, condemn heretic, corps/army, airlift, rebase/deploy, spy ops, activate great people, ...). The ">> not yet possible:" line lists actions the unit could perform once their stated requirement is met — the reason shown is the engine's own (e.g. `FORM_CORPS — requires Nationalism`) |
| `skip_unit` | End unit's turn | Always works, consumes all movement |
| `found_city` | Settle | Settlers only |
| `make_trade_route` | Start route | Traders; target_x/y of destination city |

Common improvements: `IMPROVEMENT_FARM`, `IMPROVEMENT_MINE`, `IMPROVEMENT_QUARRY`, `IMPROVEMENT_PLANTATION`, `IMPROVEMENT_PASTURE`, `IMPROVEMENT_CAMP`, `IMPROVEMENT_FISHING_BOATS`, `IMPROVEMENT_LUMBER_MILL`

Feature removal: Forest, jungle, and marsh tiles block most improvements (e.g. Farm). Use `{"action": "unit_action", "params": {"unit_id": 0, "unit_action": "UNITOPERATION_REMOVE_FEATURE"}}` to chop/harvest the feature first, then `{"action": "unit_action", "params": {"unit_id": 0, "unit_action": "UNITOPERATION_BUILD_IMPROVEMENT", "improvement": "IMPROVEMENT_FARM"}}` to build. Lumber Mill and Camp work on forest/jungle without removal. Check `valid_improvements` — if FARM isn't listed on a tile you expect it, the tile likely has a blocking feature. Removing a feature grants a large one-time resource boost. Forest gives production, while jungle gives half production half food. Bonus resources give the same type as their yield. Removing features can be very effective for getting your empire boosted.

Builders repair tile improvements via `{"action": "unit_action", "params": {"unit_id": 0, "unit_action": "UNITOPERATION_REPAIR"}}`. This action does not consume a builder charge. Pillaged **district buildings** (Workshop, Arena, etc.) are repaired via `set_city_production`.

Military Engineers (requires Encampment + Armory): `{"action": "unit_action", "params": {"unit_id": 0, "unit_action": "UNITOPERATION_BUILD_ROUTE"}}` builds a railroad on the current tile (no charges consumed; costs 1 Iron + 1 Coal per tile). Building `IMPROVEMENT_FORT` or `IMPROVEMENT_AIRSTRIP` via unit_action uses charges. Building a railroad consumes all movement — one tile per engineer per turn.

| Other unit tools | |
|--------|--------|
| `skip_remaining_units` | Give every unit still waiting for orders one (heal, fortify or skip); queued moves are kept |
| `{"action": "unit_action", "params": {"unit_id": 0, "unit_action": "UNITCOMMAND_UPGRADE"}}` | Upgrade to next type (requires tech + resources + gold) |

Different unit actions require different numbers of movement points, so an action can be unavailable for a unit that still has some movement left. For example a ranged attack, promoting or upgrading works with any movement left above zero, a melee attack needs the cost of entering the target tile and pillaging needs 3 points. Taking an action with a unit other than movement generally consumes all movement points.

## End Turn Blockers

`end_turn` checks for unfinished actions ("blockers") before advancing. Some are resolved automatically. If any remain, `end_turn()` returns the list and does NOT end the turn. You then have two options:
- resolve them with `execute_commands` and call `end_turn()` again, or
- call `end_turn(force=true)` to end the turn anyway and leave them undone. Use this when you are out of time, or when you have decided the blocker does not matter this turn.

To avoid the extra round trip, finish your last command batch with `skip_remaining_units` if you have units you do not intend to move.

The blockers and how to resolve them:
- **Units**: unmoved units need orders (move / skip / fortify). The blocker lists the units that need orders. Queued moves and pre-existing auto-explore are carried out when you call `end_turn`, so a unit can need orders again after the call: for instance one that reached its destination with moves left, or whose auto-explore was interrupted. The blocker then says so; `skip_remaining_units` handles these units too.
- **Production**: city queue empty — set new production
- **Research/Civic**: completed — choose next
- **Governor**: point available — `{"action": "appoint_governor", "params": {"governor_type": "GOVERNOR_THE_CARDINAL"}}` / `{"action": "assign_governor", "params": {"governor_type": "GOVERNOR_THE_CARDINAL", "city_id": 3}}` / `{"action": "promote_governor", "params": {"governor_type": "GOVERNOR_THE_CARDINAL", "promotion_type": "PROMOTION_..."}}`
- **Policy Slot**: empty — `set_policies`
- **Pantheon/Religion**: faith threshold reached — `get_pantheon_beliefs` → `choose_pantheon`; for founding: `get_religion_beliefs` → `found_religion`
- **Envoys**: tokens available — `send_envoy`
- **Artifact**: a dig waits for your choice of civilization — `choose_artifact`
- **City Capture**: conquered or disloyal city — `{"action": "resolve_city_capture", "params": {"action": "keep"}}` (the `"action"` param is one of "keep"/"reject"/"raze"/"liberate_founder"/"liberate_previous")

Note that if any production, research or similar has 1 turn left, that is not a blocker. It will simply complete next turn.

## Diplomacy

**Reactive (AI-initiated):** handled automatically — you never interact with
AI-initiated diplomacy. Incoming proposals and trade offers toward you are
silently declined/dismissed when your turn ends; war declarations against
you cannot be declined. There is no
tool for replying to an AI leader dialogue — do not look for one.

**Responding to proposals from managed players:** they will send the proposal on their turn, and you will see it in the mailbox on your turn. Use the appropriate respond_* action to respond.

**Proactive:**
- Delegations and embassies mainly serve to improve relations and gain the favor yield.
- Alliances create a defensive pact, and add yield of the corresponding type to trade routes. Military alliance gives +5 combat strength against units in common wars, Cultural alliance removes loyalty pressure and Religious alliance removes religious pressure. When the alliance levels up you get shared vision, and declaring war on a player at any point after having a level two alliance triggers a betrayal emergency. 
- Trade proposals can be mutually beneficial. Note that there is no way to maintain a deal past it's time limit, it has to expire and then be restarted. This can have odd technical effects for example if you requested open borders in order to move troops through another player's territory, they will be teleported to the border when the deal runs out. 
- Declaring war and making peace can be some of the most impactful decisions in the game. Use the appropriate casus belli if available to reduce grievances against you. Check the diplomacy section of `get_full_game_state` for alliances your target has before declaring war.
- Leader agendas for built in AI players appear in the diplomacy section of `get_full_game_state` — historical agendas are always visible; random agendas require Secret diplomatic visibility (spy in their capital or alliance). Use agendas to predict AI behavior and avoid relationship penalties.

**Espionage:** Spies can influence several aspects of the game. They can throw a wrench in the weel of the opponent's plan by sabotaging key infrastructure just when they need it. They can also steal gold, great works and technologies, or stage a coup in a city-state. Generally you will need to do less impactful low risk missions first to gain levels on your spies, so that they have a greater chance of successfully stopping your opponents' victory in the late game.

**City-states:** Types: Scientific/Industrial/Trade/Cultural/Religious/Militaristic. Whichever player has the most envoys (minimum 3) becomes the suzerain and will get that city-state's unique bonus and earn +1 favor/turn. All players with envoys gain a bonus yield of the city-state's associated resource (yields for gold are double):
1 envoy => +1 yield per corresponding level 1 building (eg library for science)
3 envoys => +2 yield per corresponding level 2 building (eg university for science)
6 envoys => +3 yield per corresponding level 3 building (eg research lab for science)

A city-state can have a quest for you, such as training a certain unit, triggering a certain eureka or sending it a trade route. The City-States section lists it as `Quest: <what to do> Reward: <envoys>`.

Other actions toward a city-state, all taking its player id from the City-States section:
- Levy its military (suzerain only): `{"action": "levy_military", "params": {"city_state_player_id": 5}}`. Levied units show `[LEVIED from <city-state>, N turns left]` in the Units section and go back when the levy ends.
- Assign governor Amani to it: `{"action": "assign_governor", "params": {"governor_type": "GOVERNOR_THE_AMBASSADOR", "city_state_player_id": 5}}`. What she does there is in her promotions in the Governors section.
- Declare war: `{"action": "send_diplomatic_action", "params": {"other_player_id": 5, "action": "DECLARE_SURPRISE_WAR"}}`. A surprise war is the only kind of war against a city-state, and the other diplomatic actions (delegation, friendship, denounce, ...) do not exist for city-states. Declaring war removes all the envoys you have sent to that city-state.
- Make peace: `{"action": "propose_peace", "params": {"other_player_id": 5}}`. It takes effect at once; it is refused for some turns after war is declared.

## World Congress

Some games are played without a World Congress. The World Congress section of `get_full_game_state` then says "There is no World Congress in this game", and nothing below applies.

You cannot vote in the World Congress. For technical reasons it was not possible to implement a tool for it: the game only lets one player vote in a session, and that is the human. Your civ's votes are cast by the game's built-in AI, which may spend your diplomatic favor on them. This includes voting on events and emergencies. Favor spent on a vote that loses is refunded. For the sake of fairness, the human agrees to always just cast one vote on the first available option in the congress.

What you can do is plan around it:
- The World Congress section of `get_full_game_state` says how many turns are left until the next session, and announces the turn at whose end it is held. The resolutions are not known before the session.
- On your next turn the same section lists the resolutions now in effect, with the option and target that passed and every player's votes. The changes at the top of your first `get_full_game_state` also say that the session was held and what passed.
- Read the resolutions in effect: they change the rules for everyone until the next session (for example double or no Great Person points of one class, or a combat bonus for one religion).
- Favor you want to use yourself (trades, alliances) is safest spent before the session turn.

## Victory Conditions

| Victory | Win Condition |
|---------|---------------|
| Science | 4 space projects complete, and the Exoplanet Expedition has travelled the required light years (50 at standard speed, less at faster speeds) |
| Domination | Own all rival original capitals |
| Culture | More visiting tourists than any other civ has domestic tourists |
| Religious | Your religion majority in ALL civs |
| Diplomatic | 20 diplomatic victory points |
| Score | Highest score at turn limit |

All victories trigger immediately when the condition is met — they do not wait for a turn boundary or WC session. A rival reaching 20 DVP wins before your next turn. DVP can only be stripped at a World Congress, where you have no vote of your own.

The Victory Progress section of `get_full_game_state` gives every player's standing on each victory type. Check it every turn: it is the only signal for the victories you cannot see on the map, such as a rival's diplomatic points or space projects. It shows the numbers of the game's own World Rankings screen, so civs you have not met are listed too, as "Unmet civ".

## Additional getters
Some parts of the game state were deemed rarely needed and kept in separate getters:

get_pathing_estimate
get_combat_estimate
get_available_governors
get_pantheon_beliefs
get_religion_beliefs
get_dedications
get_trade_destinations
get_trade_options
get_locked_techs_civics

These work only on your own turn, like `get_full_game_state`. The rules lookups `civilopedia_search` and `civilopedia_page` work at any time.

## Note on a development issue
There is currently an issue where if the built in AI sends a deal proposal to a managed player when that player is off the clock, the built in AI will also respond to the deal in place of the managed player. If you notice for example that your notes indicate you are in the middle of launching an attack against a built in AI player, but the game state says you are at peace, that means the built in AI brokered a peace deal with your civ behind your back when it was not your turn. Currently there is no solution for this issue so you will just have to accept it as part of the game.
