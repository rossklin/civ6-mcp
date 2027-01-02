# Engine and project notes

Hard-won facts about the Civ 6 engine and about how this server works around it. Most were verified against a live game; the date and turn are given where known. They are point-in-time observations, so check the code before relying on a function name or line reference.

Terms used throughout:

- **InGame context**: the UI Lua state, reached with `connection.execute_write`.
- **GameCore context**: the simulation Lua state, reached with `connection.execute_read`.
- **DAV context**: the `DiplomacyActionView` UI state, reached with `execute_in_named_state("DiplomacyActionView", ...)`.
- **Managed civ**: a civ played by an agent or the human through this server, as opposed to a built-in AI civ.

## Lua API pitfalls

### `Locale.Lookup(nil)` raises an error

`Locale.Lookup(nil)` throws instead of returning `""`. A `pcall` catches it, but an unguarded call kills the surrounding section of the script.

This bites on nullable `GameInfo` columns. `Units`, `Buildings`, `Districts` and `Improvements` rows often have a nil `Description`. `Traits` rows can have nil `Name` and `Description` for marker traits. Some civics (Political Philosophy, Mysticism, Civil Service) have a nil `Description`.

Always guard before the lookup. The shared `mcpLocText(key)` in `lua/game_text.lua` does this (see "Game text carries markup" below).

### Lists from the engine can start at index 0

Verified in InGame on 2026-12-29. `GetRecentVisibleGossipStrings` and `GetGrievanceLogEntries` return plain tables whose first entry is at index 0.

- **The game's `ipairs` includes index 0**, unlike standard Lua's. `ipairs({[0]="a", "b", "c"})` visits 0, 1, 2, and a table without a 0 entry starts at 1 as usual. `pairs` visits 0 last.
- **`#list` does not count the entry at 0.** A list with one entry has length 0, so do not test for an empty list with `#`; loop over it or use `next(list)`.

### Game text carries markup

Localized text holds the UI's markup: `[ICON_x]` icons, `[COLOR_x]` / `[COLOR:x]` ... `[ENDCOLOR]` colours (also `[/COLOR]`) and `[NEWLINE]`. The game spells icon tags both `[ICON_Science]` and `[Icon_Science]` (Nalanda's trait text uses the second), so markup must be matched case-insensitively. Some text also holds real line breaks.

Markup is turned into plain text in one place: `strip_markup` in `src/civ_mcp/game_text.py`, which `_logged` in `server.py` runs on every tool result except `run_lua`. Lua scripts leave the markup in. They only make text safe for our line and `|` parsing with `mcpCleanText(s)` / `mcpLocText(key)` from `lua/game_text.lua` (real line breaks become `[NEWLINE]`, `|` becomes `/`), included through a template's `LUA_GAME_TEXT` placeholder line (`_helpers.lua_game_text`). Do not write another local cleaner. Python code that needs one piece of text as a plain line (a model field, a comparison) uses `clean_game_text` from the same module.

The rules, from what the game's text does:

- An icon usually stands before the term it illustrates (`58 [ICON_Faith] Faith`, `[ICON_Strength] Unit Combat Strength`, `[ICON_Citizen] Citizens`, `([ICON_GreatWork_Writing] Writing)`). It is dropped when one of the next three words starts with the first four letters of a word of its name; otherwise it becomes its name as a word (`+58 [ICON_Faith]` reads `+58 Faith`). `[ICON_GoingTo]` is an arrow, `[ICON_Bullet]` is dropped.
- `[NEWLINE]` becomes `; `, or a space after `.`, `:`, `;`, `!` or `?`, so a description stays on its line. The Civilopedia keeps the game's line breaks and bullets instead (`civilopedia.py`).
- Printing markup is safe from the `%` problem below: every `%` is escaped by the print wrapper.

### `print()` formats its text, and a `%` can crash the game

Verified on 2026-12-05 (Sumeria, T55, first turn of a Dark Age), with two crashes and a probe through `run_lua` in InGame.

The game's `print` passes the text to a printf-style formatter when it writes `Lua.log`. No arguments are behind it, so every conversion in the text reads garbage:

| Printed from Lua | Returned over the tuner | Written to `Lua.log` |
|---|---|---|
| `probeA %d end` | `probeA %d end` | `probeA 1090494808 end` |
| `probeB 100%% end` | `probeB 100%% end` | `probeB 100% end` |
| `probeC 50% Production end` | `probeC 50% Production end` | `probeC 50Production end` |

Only the log is formatted. The text sent back over the tuner is the text as printed.

A conversion that dereferences its argument can crash the game: `EXCEPTION_ACCESS_VIOLATION`, "Error reading address 0x5", with a call stack going from HavokScript into the exe and then `ucrtbase.dll`. The first crash was the Policies section of `get_full_game_state`. Dark Age cards were listed for the first time, and Monasticism's text is `+75% [ICON_Science] Science`, which becomes `+75% Science` once the icon tag is removed. `% S` is a wide-string conversion. Printing a cut-down copy of that Policies text (governments, cards and Dark Age cards in one `print`) through `run_lua` reproduced the same crash.

It is not deterministic per conversion. A single line `+75% Science in cities with a Holy Site. BUT: -25% Culture in all cities.` did not crash; the line was only missing from `Lua.log`. Which garbage argument `%S` picks up is assumed to depend on the conversions before it in the text; that was not isolated. Text with `% P`, `% C`, `% G` or `% F` had been printed for many turns without a crash.

A line that fails to format is dropped from `Lua.log` without an error, so a missing line there does not mean the script did not print it.

The fix is in `connection.py`. `lua_print_prefix` is put in front of every script sent through `GameConnection`. It shadows `print` with a local wrapper that doubles each `%`, and `_parse_output` collapses `%%` back to `%` in every line that wrapper printed. The same wrapper adds the command's id (see "Every print carries a command id" under "FireTuner connection"). What follows from that:

- Verified live on the same save after the fix: `get_full_game_state` returned the Policies section with the Dark Age cards (`+75% Science` with a single `%`), and `Lua.log` showed the governors, policies and diplomacy text with single `%` signs. Before the fix those multi-line prints were missing from the log altogether.
- `Lua.log` cuts a long `print` off after roughly 2 KB (the Policies text ended mid-word at "coast"). The tuner output is complete.
- The wrapper is a local of the chunk, so a listener function defined in a script keeps using it when it runs later.
- A chunk compiled with `loadstring` inside a script only sees globals, so a `print` in it is the raw one. The current uses (`civilopedia_page.lua`, `map_tack_common.lua`) do not print.
- The standalone REPL in `tuner_client.py` sends scripts without the prefix.
- A listener installed by a server version from before the fix keeps the raw `print` until the game is restarted.

### Crash while clearing a tile's yield icons

Seen once, on 2026-12-27 (America P3, T93), during an `execute_commands` batch. Read from the crash dump; not reproduced, and the cause is not known.

- **Where to find a dump.** The game writes one folder per crash under `%LOCALAPPDATA%\Firaxis Games\Sid Meier's Civilization VI\dumps`. `header.json` has the error and the call stack as absolute addresses, to be matched with the module list in the same file. The dump folder has no `Lua.log`, and the one in `Logs` is overwritten at the next start: copy the `Logs` folder before restarting the game.
- **What crashed.** `EXCEPTION_ACCESS_VIOLATION` in the exe itself, with no HavokScript frames, so no Lua was running (unlike the `%` crash above). The stack holds the marker `SerialEvent::LensClear`, the lens layer hash 0xB5DB5D23 and the tile (11,14). Layer hashes are FNV-1a of the layer name, and this one is `Yield_Icons`.
- **What asked for it.** The game's `PlotInfo.lua` clears and redraws a tile's yield icons when a district or wonder is placed there (`OnDistrictAddedToMap`) or its yields change. The third command of the batch placed Jebel Barkal on (11,14).
- **The placement is probably not the cause.** The engine keeps the icons in a hash table whose bucket depends on the layer only, so all yield icons of the map are in one linked list. The crash was a bad pointer met while walking it, and the damaged entry can belong to any tile. About 25 districts and wonders had been placed the same way in that game without a crash.
- **The suspect.** Petra was finished at the start of that turn, which changed the yields around the city and opened the wonder popup. Our popup clean-up then restored the map lens twice (next section). That this damages the list is a guess, and it is not enough by itself: see the replay.
- **The replay did not crash.** The same day the T93 autosave was replayed on the old code, with the same batch and the two read calls that were in flight. `Lua.log` shows the lens restored twice around the Petra popup, and the wonder was placed on (11,14). The game had just been started for the replay, while it had been running for an hour before the crash. The double restore is fixed all the same, so a second crash of this kind would speak against it.

### Cinematic popups restore the map lens themselves

From the game's files. `WonderBuiltPopup`, `NaturalWonderPopup`, `NaturalDisasterPopup` and `ProjectBuiltPopup` call `UILens.SaveActiveLens()` and set `InterfaceModeTypes.CINEMATIC` when they open. Their `Close()` sets the mode back to `SELECTION` and calls `UILens.RestoreActiveLens()`, once, after the last queued popup.

Until 2026-12-27 `dismiss_popup` did the same in InGame before it called `Close()`, so the lens was restored twice. Now it leaves the mode to the popup. `cinematic_reset.lua` ends it only when no popup is visible in two checks 0.75 s apart, because a popup sets the mode before it shows. It logs a warning when it does.

Live-verified the same day at T93 (America, Petra finished at the turn start), from `Lua.log`: the wonder popup was closed by its own `Close()` alone, every check after it found the cinematic mode off, and the fallback did not run. Not yet seen: the fallback being needed, and the natural wonder, disaster and project popups since this change.

### `Game.GetWinningTeam()` returns nil when nobody has won

It returns nil, not -1, in both the InGame and GameCore contexts (verified 2026-09-09). Wrapping the call in `pcall` does not protect a later `winTeam < 0` comparison, which fails with "attempt to compare nil with number" and ends the script with no output.

The game-over checks in `src/civ_mcp/lua/overview.py` use `Game.GetWinningTeam() or -1`. Keep that guard in any new code that reads the winning team.

### `GetStats():GetMilitaryStrength()` fails in GameCore

Seen in the server log on 2026-12-10: `Players[me]:GetStats():GetMilitaryStrength()` sent to GameCore ended in a Lua runtime error (the message was cut off in the log, so which call is missing is not known). Every other read of it runs in InGame and works. The own-strength read for the military disparity warning in `end_turn._check_empire_warnings` was the one GameCore call; it failed silently every fifth turn, so that warning never appeared. (That warning was removed on 2026-12-18 with the turn report; the Victory Progress section shows the military strength of every civ we have met.)

### `DiplomacyManager` is nil in GameCore

Diplomacy session reads need the InGame context.

### Unit lookups resolve an id by its low bits

Verified at T85 on 2026-12-02, in both contexts. `UnitManager.GetUnit(me, 0)` (InGame) and `Players[me]:GetUnits():FindID(0)` (GameCore) returned the Hul'che whose real id is 589824, and `FindID(3)` returned the unit with id 655363. An id far out of range (999999) returned nil. So a wrong or stale id does not reliably give nil: it can return a different unit. An agent that passed `unit_id` 0 got `NO_MOVES` from a unit it had not meant.

Every unit lookup therefore compares `unit:GetID()` with the requested id and reports `UNIT_NOT_FOUND` on a mismatch: `_lua_get_unit` and `_lua_get_unit_gamecore` in `lua/_helpers.py`, and the move, attack, unit action and pathing templates. Keep that check in any new lookup.

### `Map.GetUnitsAt` misses religious units and traders

Verified at T53 on 2026-12-04, in both contexts, on a tile holding a Russian Apostle and a city-state Trader.

| Call | Result |
|---|---|
| `Map.GetUnitsAt(x, y)` (InGame), `Map.GetUnitsAt(plot)` (GameCore) | a list with 0 units |
| `Units.GetUnitsInPlot(plot)` | empty |
| `Units.GetUnitsInPlotLayerID(x, y, MapLayers.ANY)` | both units, as a plain table for `ipairs` |

The first two only return the default map layer, which holds military units and ordinary civilians. Religious units and traders are on other layers. On a tile with a Galley and a Trader, `Map.GetUnitsAt` returned only the Galley. For a tile with no units the layer call returns an empty table, not nil.

Because of this the Units section never listed a theological combat target, and `attack_unit` answered `WRONG_ATTACKER_TYPE` for one. With the all-layer scan, the Apostle attack at peace worked and reported both HP changes.

Which call to use:

- All layers when religious units matter: the attack listing in `units.lua`, `attack_unit.lua` and the floater labels in `effect_log.lua`. A trader then appears as a `FORMATION_CLASS_CIVILIAN` unit, so the capture logic skips rows with `MakeTradeRoute`.
- `Map.GetUnitsAt` where only the military defender or a capturable civilian matters: city ranged attacks, garrisons, the capture check.

`build_move_unit.lua` scans all layers too. It skips traders, and it refuses a religious mover whose destination holds a foreign religious unit (`ERR:RELIGIOUS_UNIT_ON_TILE`), because the move would become theological combat.

### Attack rules are defined once

`lua/attack_rules.lua` is a snippet that `_helpers.lua_attack_rules()` injects into `units.lua` (the attack targets of the Units section) and `attack_unit.lua` (the command), so that what is listed is what can be attacked. It defines `attackProfile` (how a unit attacks), `classifyAttackTile` (what stands on a tile and what the attacker engages) and `simulateAttack` (the `CombatManager.SimulateAttackInto` estimate). Change a rule there, not in a template.

Three rules came with it on 2026-12-09. They were read from the game's files and are not yet verified live:

- **Only what is in view is a target.** The tile must be visible now and a unit must pass `PlayersVisibility:IsUnitVisible`. Before, the listing showed any unit on a scanned tile, and `attack_unit` accepted a charge at a tile in the fog; that is now refused with `ERR:NOT_VISIBLE`.
- **Siege units fire.** They have `Bombard` and no `RangedCombat` in `GameInfo.Units` (a Catapult is Combat 25, Bombard 35, Range 2), so a test on `RangedCombat` treated them as melee units with range 1. The profile reads the live `unit:GetRangedCombat()` and `unit:GetBombardCombat()` and routes either to `RANGE_ATTACK`.
- **The simulated combat type follows the UI** (`UnitPanel.lua`, `GetCombatResults`): `CombatTypes.RANGED` for a unit that fires, `CombatTypes.BOMBARD` when its bombard strength is the higher one, nil otherwise so the engine picks melee or theological combat.

The Units and Foreign Units sections show `bombard:N` in place of `RS:N` for a unit whose bombard strength is the higher one. For our own units that is the live value from the profile; for foreign units it is the `Bombard` column of `GameInfo.Units`, like their other strengths.

What an attack did is also read there, for `attack_unit` and `city_attack` alike: `attackTargetBefore` notes the HP of the engaged target before the order, and `attackTargetOutcome` compares it afterwards.

### Melee attacks across land and sea

Added on 2026-12-12 after agents reported a melee ship listing units on land as targets; `attack_unit` then answered "Combat could not resolve". Live results are at the end of this section.

- **`CanStartOperation(MOVE_TO)` with the `ATTACK` modifier does not validate an attack.** It was true for a melee ship against a unit on land, and the engine then dropped the order without a word. The game's UI does not rely on it either: `Civ6Common.lua` `RequestMoveOperation` sends the `MOVE_TO` unchecked.
- **The UI filters targets in the combat preview** (`UnitPanel.lua` `ReadTargetData`): a unit defender is shown only when `CombatManager.CanAttackTarget(attackerComponentID, defenderComponentID, combatType)` is true, with the combat type of the `SimulateAttackInto` result. A district defender is shown without a check.
- **The rules are ours**, in `moveAttackDomainBlock` and `moveAttackBlock` of `attack_rules.lua`. They apply to an attack that moves onto the tile (melee, capture, theological), not to a unit that fires:
  - a naval unit attacks onto a land tile only against a city center: no encampment, no unit, no capture. On water it attacks anything, embarked land units included;
  - a land unit never attacks onto water, not even against an embarked land unit;
  - a religious attacker has no land and sea rule. Whether it can attack an embarked religious unit from land is left to `CanAttackTarget`, and is not known;
  - an adjacent hostile unit target must pass `CanAttackTarget`.
- A refused target is not listed, `attack_unit` answers `ERR:WRONG_DOMAIN` or `ERR:NOT_ATTACKABLE`, and `get_combat_estimate` gives the same error in place of an estimate.
- A `MCP_TRACE|attack_rules|` line is written when `CanAttackTarget` allows what a rule refuses, and when it alone refuses. Read these lines after a naval war to correct the rules.

Not handled: `UnitOperationTypes.COASTAL_RAID`, which the UI tries before `MOVE_TO` for the same click.

Live-verified at T56 to T57 on 2026-12-12 (Sumeria at war with Russia), through `get_full_game_state`, `get_combat_estimate` and `attack_unit`:

- **A Galley next to a Warrior on land and a Galley on water** lists only the Galley. `attack_unit` at the Warrior answered `WRONG_DOMAIN` and sent no order; so did the estimate.
- **A Scout next to a Warrior on land and a Galley on water** lists only the Warrior. `attack_unit` and the estimate at the Galley answered `WRONG_DOMAIN`.
- **A Galley attacks a city center across a cliff edge.** Tula was listed for a Galley on a water tile whose edge to the city is a cliff; the attack landed (city 200 -> 163, Galley 54 -> 27), as estimated (~34 and ~26).
- **A land Apostle attacks an embarked Apostle.** It was listed as theological combat, as in the UI, so `CanAttackTarget` allows it. The attack landed (28 damage each); the defender's modifier reads "Adjusted base strength when embarked".

- **A Galley attacks an embarked Warrior** (T58). The estimate was ~46 dealt and none taken, strength 26 vs 15, with "Adjusted base strength when embarked" on the defender. The attack dealt 37 and the Galley took 0: an embarked land unit does not strike back. The Units listing for this case was not read; the estimate and the command use the same rules.

Not yet seen: a ship next to an encampment, and a `NOT_ATTACKABLE` refusal.

Live-verified at T53 to T54 on 2026-12-09 (Sumeria at war with Russia), through `get_full_game_state` and `attack_unit`:

- **Estimates were close.** A Warrior against a barbarian Warrior: estimated 31 dealt and 29 taken, the fight gave 24 and 27. An Apostle against a Russian Apostle at peace: 34 and 27 estimated, 28 and 31 in the fight. A Scout against the city centre of Tula (no walls): 28 and 32 estimated, 26 and 27 in the fight.
- **A Catapult was listed and fired.** It showed `CS:25 bombard:35 range:2`, listed an adjacent Scout at about 46 damage with the engine's "-17 Less effective vs land units", and `attack_unit` sent `RANGE_ATTACK`: 41 damage, none taken, popup "Your Catapult bombarded an enemy Scout". A shot at distance 2 is not yet seen.
- **Refusals.** `attack_unit` answered `NOT_VISIBLE` for a tile in the fog and `NOT_AT_WAR` for a Russian Scout before the war. An Archer with no line of sight got `NO_LOS`, and the listing showed no target for it.
- Not yet seen: a foreign siege unit's `bombard:` display, a stealth unit, a lone support unit and a capture.

### An attack without enough movement stays queued

Verified at T126 on 2026-12-24 (Rome at war with Cree), with one Legion at (7,6), 1 of 2 moves left and `HasMovedIntoZOC()` true, next to two enemies:

| Target | Terrain cost | Strict `CanStartOperation(MOVE_TO)` | Last turn of `GetMoveToPathEx` | In `GetReachableTargets` | Result |
|---|---|---|---|---|---|
| Man-at-Arms on a forest (7,7) | 2 | true, no failure reasons | 2 | no | nothing happened |
| Man-at-Arms on flat plains (8,6) | 1 | true, no failure reasons | 1 | yes | the attack landed |

- **There is no strict check for this.** `CanStartOperation(MOVE_TO)` with target params is the strict form (the loose one passes `true` in place of the params), and it was also true for a target three turns away and for a Galley with no path to its target.
- **The refused order stays queued.** `UnitManager.GetQueuedDestination(unit)` was the target tile, the GameCore operation was `UNITOPERATION_MOVE_TO`, and the unit kept its move. After the attack that landed nothing was queued.
- **The engine has no call for what entering a tile costs a unit.** The function lists of `UnitManager`, `Map`, unit and plot were searched in both contexts. `plot:GetMovementCost()` is the terrain alone; `plot:IsRiverCrossingToPlot(other)` tells about a river. `GetMoveToPathEx` gives turns and river `obstacles`, no costs.
- **A unit with full moves can enter any adjacent tile.** `GetMoveToPathEx` gave turn 1 for a Warrior with 2/2 moves and a tile of cost 3. So terrain cost against moves is not a valid test by itself.

`attack_unit` therefore predicts nothing. When an attack that moves onto an adjacent tile had no effect, its `report()` looks for the queued order, cancels it as a follow-up order and reports the moves left; the terrain cost and a river are named only where they explain the failure. The UI's predictions were right in this zone of control case, but it is only one case. An order that stopped a unit two or more tiles away is still left queued, and the message says so.

Live-verified the same day on the same turn, through `execute_commands` after a server restart: the attack on (7,7) answered "not enough movement ... with 1 of 2 movement points left ... The tile's terrain costs 2. The order was cancelled", and the attack on (8,6) by the same Legion, next in the same batch, landed. Not yet seen: a river crossing, a capture, a displacement, theological combat, a charge that runs out of movement next to its target, and an order still queued at full movement. This was before the command runner (2027-01-02); the cancel as a follow-up order has not been seen live.

### Civilians that retreat instead of being captured

Added 2026-12-12, from the game's data and the project owner's report.

Live-verified at T125 on 2026-12-12 (Maya at war with Cree): a Hul'che in Coba listed `CAN DISPLACE: UNIT_GREAT_GENERAL`, `get_combat_estimate` answered `CIVILIAN_TARGET` with the retreat text, and `attack_unit` answered `DISPLACE` and confirmed the Hul'che on the general's tile. Not yet seen: the `~displaces:` field for an escorted one, and `move_unit`'s `DISPLACE_MOVE`.

- `GameInfo.Units` has a `CanRetreatWhenCaptured` column. It is true for every great person and the Archaeologist in `Units.xml`, and for some DLC units. All of them are `FORMATION_CLASS_CIVILIAN`.
- When a hostile unit moves onto such a unit it is not captured. It is moved to the nearest city of its owner, and the mover takes the tile.
- The attack rules record the flag as `retreats` on the civilian record. The Units section lists such a target as `kind:displace` (`CAN DISPLACE`), and as `~displaces:` in place of `~captures:` when a defender escorts it.
- `attack_unit` answers `DISPLACE` and verifies by position: our unit must stand on the target tile afterwards. The ownership check of a capture would never succeed.
- `move_unit` answers `OK:DISPLACE_MOVE` when the only foreign unit on the destination is such a civilian. Like `CAPTURE_MOVE`, the tag does not test for war.

### Combat estimate for a chosen tile

`get_combat_estimate(unit_id, x, y)` (`combat_estimate.lua`) gives the estimate the Units section lists, for any tile in view. The line of a target is built in one place, `attackTargetToken` in `attack_rules.lua`, which both `units.lua` and `combat_estimate.lua` call; `units.py` parses it and `narrate._format_attack_target` prints it, with the lead-in ESTIMATE for the tool. The differences from the listing are deliberate:

- No movement, range, line-of-sight or `CanStartOperation` gate. Whether a distant attack can be made cannot be told reliably, so the tool does not try.
- No war gate (`classifyAttackTile` with `includePeaceful`). The reply says when the target's owner is at peace with us.
- `SimulateAttackInto` takes only the attacker and the target tile, so the estimate is for an attack from where the unit stands now.

Since this change a target line also carries each side's strength in the fight (`COMBAT_STRENGTH` plus `STRENGTH_MODIFIER`, as `UnitPanel.lua` adds them), the modifier texts per side, and for a district with walls the preview's wall damage (`DEFENSE_DAMAGE_TO`).

Not yet verified live: the tool as a whole, whether `SimulateAttackInto` gives a result for a target out of reach or at peace, the strength values, and the wall damage. How the preview's district damage and wall damage relate when a district has walls is not known; both are shown as the engine gives them.

### City and district ranged strikes

Added 2026-12-10. Read from the game's files; what was verified live is listed at the end of the section.

What the game does (`WorldInput.lua` `CityRangeAttack` and `DistrictRangeAttack`, `UnitPanel.lua` `InspectPlot` and `OnUnitFlagPointerEntered`, `CityBannerManager.lua` `CanRangeAttack`):

- **The command** is `CityCommandTypes.RANGE_ATTACK`. It is given to the city object for a city center and to the district object for an encampment. The target params use the `UnitOperationTypes.PARAM_X`/`PARAM_Y` keys.
- **Can it fire**: `CityManager.CanStartCommand(cityOrDistrict, RANGE_ATTACK)` without a target decides whether the strike button is on the banner.
- **Targets**: `CityManager.GetCommandTargets(cityOrDistrict, RANGE_ATTACK, {})` returns `CityCommandResults.PLOTS` (tiles in reach) and `MODIFIERS`; the plots whose modifier is `MODIFIER_IS_TARGET` hold a target.
- **Estimate**: the preview simulates with a district object as the attacker and no combat type: `CombatManager.SimulateAttackInto(pDistrict:GetComponentID(), nil, x, y)`. For a city that is its city center district, `Players[owner]:GetDistricts():FindID(city:GetDistrictID())`.
- **Strength shown**: `pDistrict:GetAttackStrength()` (`ReadDistrictData`).

How the server uses it:

- The helpers are at the end of `lua/attack_rules.lua` (`strikeProfile`, `strikeAttackers`, `strikeCanFire`, `strikeTargetPlots`, `classifyStrikeTile`). `district_strikes.lua` (the "City and District Strikes" section of `get_full_game_state`) and `city_attack.lua` (the command) both use them.
- A strike target is a hostile military unit in view on a tile the engine marks. Districts, units standing in one, civilians, support units, religious units and traders are not targets.
- `city_attack` takes optional `district_x`/`district_y` for an encampment. It sets the target under both the `UnitOperationTypes` and the `CityCommandTypes` param keys: the inline builder it replaced used the latter, and whether the two are the same value is not known.
- When a district has no target at all, the command cannot tell "already fired" from "nothing in range": it reports `NO_WALLS` when the district has no outer defense, else `NO_TARGETS` naming both causes.
- `district_strikes.lua` prints a trace line when the engine marks a tile on which we see no hostile military unit. If that shows up in the log, the target rule above is too narrow.

Live-verified at T53 on 2026-12-10 (Sumeria at war with Russia), through `get_full_game_state` and `city_attack`, for a city center only:

- **Listing.** Shuruppak (walls) listed a fortified Russian Scout at distance 2: `est ~48 dmg (ranged), strength 28 vs 16`, with the modifier texts of both sides. The section's strength (25, `GetAttackStrength`) is the base value; the 28 in the fight includes the difficulty bonus. Cities without walls or without a target were left out, and no trace line appeared.
- **Strike.** The command fired: popup "Shuruppak bombarded an enemy Scout! (40 damage)" and a `-40` floater, against the estimate of 48.
- **Refusals.** `NO_WALLS` (Lagash), `NO_TARGETS` (Uruk, 11 tiles away, and Shuruppak when ordered a second time), `NOT_MILITARY` (a Russian Apostle) and `NO_STRIKE_DISTRICT` (a Holy Site tile given as `district_x`/`district_y`).
- **InGame HP is late after a strike too.** The InGame follow-up read `city_attack` used then (`attack_followup_query.lua`, since removed) still gave the Scout 100/100 right after the strike, see the "Combat HP" section below.

Live-verified at T54 to T57 on the same day, when `city_attack` read the outcome in GameCore (since 2027-01-02 it reads InGame after the echo, which is not yet seen live):

- **The reported HP is the real one.** `enemy HP: 70 -> 18/100` for a strike the game reported as 52 damage, and the same agreement for five more strikes (estimates 16 to 60, damage 17 to 52).
- **A kill.** A strike estimated at 74 on a Scout with 18 HP reported `enemy HP: 18 -> KILLED`. The game's popup for a kill reads "(0 damage)"; the floater has the real `-18`.
- **An encampment.** It has no strike until its city has walls: with the district built and no walls, `GetMaxDamage(DISTRICT_OUTER)` was 0 and the command answered `NO_WALLS`. One turn after Sippar finished Ancient Walls the encampment was listed (`Sippar DISTRICT_ENCAMPMENT at (3,3), ranged strength 25`, two barbarian targets) and fired through `district_x`/`district_y` with the district object as the command target: 31 damage against an estimate of 27. The game's popup names the city, not the district ("Sippar bombarded ...").
- **City centre and encampment fire separately**, one strike each per turn. A second order for the encampment, and one for the city centre at a target 3 tiles away, both answered `NO_TARGETS`.
- **City-state and barbarian units are targets** like those of a major civ at war (a Nalanda Archer, a barbarian Man-At-Arms and Swordsman).
- **An enemy unit on the tile stops a district under construction.** A barbarian stood on the encampment tile on the turn it was due; the district was not finished and the city's queue was emptied. The rollover report still said "finished building DISTRICT_ENCAMPMENT", because it took any change of the queue item for a completion. Fixed on 2026-12-10, see "Completed city production" under "Game feedback".

Not yet seen: a target out of line of sight (`NOT_A_TARGET`).

Seen in the same session, in `attack_unit`: the HP before a second attack on the same target was the InGame value from before the first attack (a melee attack after a ranged one reported `enemy HP: 42 -> 5` when the target was at 25). Fixed on 2026-12-25, see "Combat HP".

### Religious units do not share a tile

Verified at T54 on 2026-12-04, each time by sending the raw `MOVE_TO` and reading the position from GameCore.

- **Two of our own.** A Missionary ordered onto the tile of another of our Missionaries (which had no moves) stayed where it was and kept its movement. `CanStartOperation(SWAP_UNITS)` was false. `move_unit` reports this as `STACKING_CONFLICT`.
- **Ours and a foreign one.** An Apostle ordered onto a Russian Apostle's tile without the `ATTACK` modifier did not move, no combat happened and no movement was charged. With the modifier the same order is theological combat (see below). `move_unit` refuses with `RELIGIOUS_UNIT_ON_TILE`.
- **`CanStartOperation(MOVE_TO)` was true in both cases**, so it cannot be used to predict either refusal.
- A religious unit bought while another stands next to the Holy Site appears on the Holy Site as usual. What happens when the Holy Site itself is occupied by a religious unit was not tried.

### Theological combat

Verified at T53 on 2026-12-04 (our Apostle against a Russian Apostle, at peace).

- There is no dedicated operation. A `MOVE_TO` with the `ATTACK` modifier onto the other religious unit's tile is resolved as theological combat, and `CanStartOperation` for it is true without a war.
- `CombatManager.SimulateAttackInto(unit:GetComponentID(), nil, x, y)` returns `COMBAT_TYPE == CombatTypes.RELIGIOUS`. It estimated 34 dealt and 27 taken; the fight gave 28 and 31.
- `unit:GetReligiousStrength()` (InGame) is the strength the unit panel shows: 110 for an Apostle, 0 for a Warrior.
- The game raised the usual attack popup and a damage floater on both tiles.
- Four attacks over T53 to T56 dealt 28, 34, 31 and 7 (the kill) and cost our Apostle 31, 23, 28 and 17. The Units section estimates were close each time (33 dealt and 27 taken before the second attack, which gave 34 and 23).
- **A kill** (T56): the popup read "Your Apostle (17 damage) destroyed an enemy Apostle!". Our Apostle survived on 1 HP and advanced onto the defender's tile with 0 moves, as a melee winner does. `attack_unit` reported the kill.
- **The kill changes religious pressure in nearby cities.** Floaters `-250 Eastern Orthodoxy` and `+250 Zoroastrianism` appeared on the city centre tiles of Tula, Lagash, Shuruppak and Ur. The same kill raised a "Civic Boost" notification for Reformed Church. All of it arrived in the feedback of the `attack_unit` command.
- The feedback labelled those pressure floaters with whatever unit stands on the city tile (`-250 Eastern Orthodoxy at (8,8) [your Warrior]`), although they belong to the city. Since 2026-12-23 the city is listed as well, see "Whose number a floater shows" under "Game feedback".
- `move_unit` always carries the `ATTACK` modifier, so moving a religious unit onto a foreign religious unit's tile would start the same fight. `build_move_unit.lua` refuses that move and points to `attack_unit` (seen live at T54).

### Unit promotions, level and experience

Verified at T57 on 2026-12-06 (Sumeria), from InGame. Used by `units.lua` and `foreign_units.lua`.

- `unit:GetExperience():GetPromotions()` returns the promotions a unit has, as indices into `GameInfo.UnitPromotions`, for `ipairs`. The unit panel reads them the same way (`UnitPanel.lua`, `ReadUnitData`).
- Religious units are covered by the same call: an Apostle returned `PROMOTION_ORATOR`.
- `GetLevel()` starts at 1 and was the number of promotions plus one for the military units seen (an Archer and a War-Cart with one promotion each were level 2). `GetExperiencePoints()` and `GetExperienceForNextLevel()` gave 17/45 and 15/45 for them, and 15/15 for a Warrior with a promotion on offer.
- Religious units earn no experience, so the Units section shows level and XP only for units with combat or ranged strength.
- The call works on foreign units too (a Russian Apostle, Scouts and an Archer each reported one promotion). The game itself shows only the count for them, as the number on the unit's flag (`UnitFlagManager.lua`, `UpdatePromotions`), so the Foreign Units section shows `promotions:N` and not which ones.

### Unit upgrade target and cost

Verified at T115 on 2026-12-13 (Maya and Rome), from InGame. Used by `units.lua` for the upgrade flag on the unit's line.

- The loose check `UnitManager.CanStartCommand(unit, UnitCommandTypes.UPGRADE, true)` is true while the upgrade cannot start: Warriors without iron or without gold passed it. It was false for units whose upgrade tech is not researched (Hul'che without Machinery, Galleys, a Scout).
- The strict check `CanStartCommand(unit, UPGRADE, false, true)` names the target in `tRes[UnitCommandResults.UNIT_TYPE]` even when it fails, and the target is the civ's own replacement: a Roman Warrior got `UNIT_ROMAN_LEGION`, a Mayan one `UNIT_MAN_AT_ARMS` (it skips the Swordsman once Apprenticeship is known). `GameInfo.Units[...].UpgradeUnitCollection` knows neither.
- `unit:GetUpgradeCost()` (gold) and `unit:GetUpgradeResourceCost()` (resource index, amount; Gathering Storm only) answer for a unit that cannot upgrade now: 250 gold + 20 iron to Man-at-Arms, 150 gold + 10 iron to Legion. The Legion figures match an upgrade paid in an earlier game turn.
- Once Rome held 278 gold and 20 iron (T116), the strict check passed for all three Warriors with the same target and costs. Each unit is checked on its own: all three were startable although the gold covered one upgrade.
- The failure reasons name one blocker only. Rome had neither the gold nor the iron and got only "Not enough Gold in treasury".
- Not verified: that both costs follow modifiers (Professional Army, Magnus's Black Marketeer). They are the calls the button's tooltip uses (`UnitPanel.lua`, `UnitPanel_Expansion2.lua`).

### A unit's standing order: activity, operation and fortify turns

Verified at T32 on 2026-12-07 (Zulu), by giving each order through `unit_action` and reading both contexts. Used by `units.lua`, `unit_operation_bridge.lua` and `narrate._standing_order_tag`.

| Order given | `UnitManager.GetActivityType(u)` (InGame) | `u:GetOperationType()` (GameCore) | Startable to end it |
|---|---|---|---|
| none, or woken | `ACTIVITY_AWAKE` | -1 | |
| `UNITOPERATION_FORTIFY` (Warrior) | `ACTIVITY_SENTRY` | -1 | `UNITCOMMAND_WAKE` |
| `UNITOPERATION_ALERT` (Warrior) | `ACTIVITY_SENTRY` | hash of `UNITOPERATION_ALERT` | `WAKE` and `UNITCOMMAND_CANCEL` |
| `UNITOPERATION_HEAL` (Scout) | `ACTIVITY_OPERATION` | hash of `UNITOPERATION_HEAL` | `CANCEL` |
| `UNITOPERATION_AUTOMATE_EXPLORE` (Scout) | `ACTIVITY_OPERATION` | hash of `UNITOPERATION_AUTOMATE_EXPLORE` | `CANCEL` |

- **Only GameCore names the operation.** `GetOperationType` does not exist on the InGame unit object. It returns a hash that matches `GameInfo.UnitOperations` rows, and it was up to date on the round-trip after the order.
- **InGame reaches it through `ExposedMembers`.** That table is shared by the two Lua states, and a function stored in it from GameCore runs in GameCore when InGame calls it: a probe function returning `GetOperationType()` gave the three operations above when called from InGame. `unit_operation_bridge.lua` installs `ExposedMembers.MCP_UnitOperation(playerId, unitId)` this way and `units.lua` calls it, so the operation is a column of the units reply. The function lives in the GameCore state and is expected to be lost on a save load, so `handoff.install_unit_operation_bridge` is run at server start and by the keeper's post-install hooks. After a save load on the same day the function was present once the keeper had re-armed (the local player had changed from P1 to P0, so the hooks ran); whether it would have survived the load by itself was not separated from that. On 2026-12-23 a test function stored in `ExposedMembers` from GameCore was still there after a save load that wiped the InGame test globals; whether it could still be called was not tried. So clear test entries by hand.
- **The fortify operation runs while the fortification builds up.** In the loaded save (start of T32, after `skip_remaining_units` on T31) a Scout that had moved on T30 reported `UNITOPERATION_FORTIFY`, `ACTIVITY_OPERATION`, pending operations and 1 fortify turn. The two Warriors and the Archer, which had stood still for longer, reported no operation, `ACTIVITY_SENTRY`, no pending operations and 2 fortify turns. The Warrior fortified by hand already had 2 fortify turns and went straight to that second state. So the operation is shown as `[FORTIFYING]` and sentry without an operation as `[FORTIFIED]`. No value above 2 was seen for the fortify turns; a unit fortified with 0 fortify turns was not tried. Verified through `get_full_game_state` on that save: the Scout showed `[FORTIFYING]`, the Warriors and the Archer `[FORTIFIED]`, and the Scout with the heal order `[HEALING]`. Without it `units.lua` prints a trace line and reports `?`. Verified through `get_full_game_state` after a server restart on the same turn: the five units showed `[HEALING]`, `[FORTIFIED]`, `[AUTO-EXPLORING]`, `[ON ALERT]` and no tag, matching the orders given.
- **InGame cannot tell fortify from alert, or heal from auto-explore.** The activity is the same for each pair. `u:HasPendingOperations()` is true for alert, heal and auto-explore and false for fortify.
- **There is no automation flag.** `u:IsAutomated()` (InGame only) stayed false for the auto-exploring Scout, and `UNITCOMMAND_STOP_AUTOMATION` was not startable on it, neither loose nor strict. `CANCEL` is what ends auto-explore.
- **`GetFortifyTurns()` is not a standing order.** It counts turns without moving (2 after two idle turns) and stays above 0 after `WAKE`, so a woken unit with no order still has it. It was 0 right after the auto-exploring Scout moved. The game draws the fortified flag from it (`UnitFlagManager.lua`, `UpdateFlagType`).
- **The auto-exploring Scout moved at once** when the order was given (moves 3 to 0), and on later turns it shows full moves until the end of the turn.
- **`unit_action` reports that move**, and any other action that moves the unit, with `from`/`now_at`. Since 2027-01-02 it reads the position once, after the echo; the verification below is from when it polled. The revealed tiles are reported by the world watch for the whole batch since 2026-12-09; the verification below was made when `unit_action` listed them itself. Verified at T85 on 2026-12-08 (Maya) through `execute_commands`: a Hul'che went (24,19) to (25,18) with nothing new revealed, and a Warrior went (10,19) to (9,20) with 5 tiles listed. A GameCore read afterwards gave the same positions with 0 moves left, and the revealed-plot count was unchanged (233) and 5 higher (238). Both moved a single tile, so a multi-tile explore, and with it the wait for the move to settle, is not yet seen live. The moves on later turns are not reported.
- **`move_unit` reports the movement points left** as `moves_left:N`. Verified, when they were still read in GameCore, at T116 on 2026-12-13 (Rome) through `execute_commands`: a Warrior blocked by water kept `moves_left:2`, a Builder and a Settler that each moved one flat tile had `moves_left:1`, and a Warrior that stopped mid path after two flat tiles had `moves_left:0`. `get_full_game_state` afterwards showed the same values (1/2, 1/2, 0/2). A fraction of a point left (a road of a later era, for example) is not yet seen live.
- **A unit that can fortify has no sleep order.** `UNITOPERATION_SLEEP` was not startable on Warriors, the Archer or Scouts; it is the civilian counterpart. `ACTIVITY_SLEEP` and `ACTIVITY_HEAL` were not seen.
- **`skip_remaining_units` leaves these orders behind.** After it ran on T31 the Warriors and the Archer were in `ACTIVITY_SENTRY` and the Scouts in `ACTIVITY_OPERATION`.
- **`unit:IsReadyToMove()` (InGame) is false for a unit with a queued move or a standing order.** Verified at T85 on 2026-12-20 (Maya) through `skip_remaining_units`, which since then acts only on units that are ready to move. Three units with a queued move and full moves (a Settler, a Builder and a Warrior), a Trader on its route and an auto-exploring Warrior were not touched: they kept `[MOVING TO]`, `[ON ROUTE]` and `[AUTO-EXPLORING]`. A damaged Hul'che got `UNITOPERATION_HEAL` and a Settler with 1 move left and no queue got `UNITOPERATION_SKIP_TURN`. Afterwards `NOTIFICATION_COMMAND_UNITS` was gone, and an unforced `end_turn()` listed no units blocker, although units with queued moves still had all their moves.
- **A queued move that runs at the end-turn request can make a unit ready again.** Verified at T30 on 2026-12-22 (America) by replaying an agent's batch on the loaded save. After `skip_remaining_units` no unit was ready, `UI.CanEndTurn()` was true and the native UI showed no unit needing orders. A Slinger with a queued one-tile move and full moves stood in the city. On the unforced `end_turn` the engine carried out the move: the Slinger arrived with 1 move left, `IsReadyToMove()` became true, the request was taken back and `NOTIFICATION_COMMAND_UNITS` was raised. An auto-exploring Scout explored at the same moment and used all its moves. So `skip_remaining_units` cannot prevent this blocker, and `end_turn` lists the ready units (`ready_units.lua`) with a note that the blockers appeared during the request. Verified live on the same save after the change: the unforced `end_turn` listed `Slinger (UNIT_SLINGER) at (4,12) moves 1/2 [id:655363]` under the units blocker with that note, `skip_remaining_units` then fortified the Slinger, and the next unforced `end_turn` ended the turn. Other known triggers, from the project owner and not yet seen live: a unit left with movement it cannot use on the terrain, a blocked queued move, and an auto-explore that runs into enemies.
- **Loose and strict `CanStartOperation`.** `UnitPanel.lua` calls `CanStartOperation(unit, hash, nil, true)` to decide whether to show a button (it "only fails if the unit could never do the operation") and `..., nil, false, ...)` to enable it. `skip_remaining_units.lua` used the loose form until 2026-12-22, so a heal or fortify that was visible but not startable would have been counted as done and the unit left without orders. In the T30 and T31 replays above the two forms agreed for every unit; it now uses the strict form.
- **Two fortify turns are the full bonus.** A Hungarian Scout that the human fortified (T33, after standing still the turn before) reported 2 fortify turns, `ACTIVITY_SENTRY` and no operation, read from the Zulu seat. The combat preview for our Archer listed "+6 Fortified Defense" for it, and the Foreign Units section showed `fortified`. So `GetFortifyTurns()`, `GetActivityType` and the bridge all answer for a foreign unit.
- **Auto-explore persists.** On the turn after the order the Scout showed full moves (3/3) and still reported `UNITOPERATION_AUTOMATE_EXPLORE`, so the `[AUTO-EXPLORING]` tag stays.
- **Moving ends the fortified state.** The fortified Archer moved one tile and showed no standing-order tag afterwards.
- **A war declaration moves the other side's units out of our territory at once.** A Hungarian Scout standing inside Zulu borders was one tile further away, outside them, on the next read.
- `ActivityTypes` values are hashes, and `ActivityTypes.NO_ACTIVITY` is -1.
- `u:GetRange()` works in both contexts: 2 for an Archer, 0 for melee units and for a foreign Scout. `GetFortifyTurns()` also answered for the foreign Scout (0). A foreign ranged unit and a foreign fortified unit are not yet seen.

### `PlayersVisibility:IsUnitVisible` exists only in InGame

Verified at T85 on 2026-12-02. `PlayersVisibility[me]:IsUnitVisible(unit)` is a function in InGame and nil in GameCore. The game's UI uses it together with tile visibility to decide whether to show a foreign unit (`MapSearchPanel.lua`, `WorldInput.lua`). In the test game it agreed with tile visibility for all 37 foreign units; no stealth unit was present, so the filtering of an unseen unit is not yet observed.

The Foreign Units section (`foreign_units.lua`), the map lines (`tile_describe.lua`) and the shared attack rules (`attack_rules.lua`, so also the city and district strike targets) use it. The GameCore queries cannot: `world_watch.lua` goes by tile visibility alone and relies on `change_tracker.py` dropping tiles that the InGame describer shows no foreign unit on. Its "no longer in view" list can therefore name a stealth unit that was never visible.

### Player and city operations land asynchronously

The effects of `UI.RequestPlayerOperation` and `CityManager.RequestOperation` are not visible in the same script round-trip. Verifying there gives false negatives. Commands therefore go through the command runner, which waits for the marker's echo; see "An order from InGame reaches GameCore after the script" and the section after it under "Which context has fresh state".

A unit created by such a request (a recruited Great Person, a purchased unit, a unit whose production a harvest or feature removal completes) is therefore found by comparing our unit ids before the request with the ids on later round-trips. Since 2026-12-09 the world watch does this for the whole command batch (next section), not the command. Live-verified at T86 on 2026-12-06, with the per-command check that preceded it, for a gold purchase (Scout, appears with 0 moves) and for a forest chop (`UNITOPERATION_REMOVE_FEATURE`) that completed a Scout in the same turn: the unit appears at once, with full moves, not at the next turn start. The Great Person and `UNITOPERATION_HARVEST_RESOURCE` paths are not yet live-verified.

`found_city` describes the city itself: once the city is verified it is described with `cities.lua` limited to its id (`build_cities_query(only_city_ids=...)`). Live-verified at T86 on 2026-12-06: a Maya city founded 4 tiles from the capital was fully readable (yields, production options) on the round-trip after verification, and its free Builder appeared within 0.75 s.

### Change tracker: what changed since the seat last looked

One tracker (`change_tracker.py`) reports what changed, the same way wherever it is read: before and after each `execute_commands` batch, and at the top of every `get_full_game_state` ("=== CHANGES SINCE YOUR LAST COMMAND ==="). There is no turn report: the first read of a turn reports what happened since the seat's last read on its previous turn, that is the other players' turns and the turn rollover. No command looks for these changes itself. The tracker has three sources:

- **The world watch** (`world_watch.lua`, one GameCore query): revealed tiles, hostile units that came into view or went out of view, neutral units that came into view, civilizations and city-states met, units of ours gained, lost, damaged or healed, cities of ours founded, lost, grown or shrunk, techs and civics completed. It compares against the baseline it keeps in the global `__civmcp_changes[player]`, prints the differences and makes the current state the new baseline.
- **The game feedback log** (`effect_log.lua`, see "Game feedback" below): notifications, popups and floating text since the seat's last read. Until 2026-12-28 notifications were left out with the full state, whose Notifications section listed the open ones instead. One that was no longer open when the state was read was then never shown, so that section was removed and the log is the only source. Since the same day the listeners are installed by `handoff.install_all` with the other hooks, and each player's place in the log is kept next to it in the game (`__MCP_fx.read`), as the world watch keeps its baseline. Before, the first agent's first read installed them and each seat's first read skipped what was logged. Live-verified on 2026-12-28 (Maya P1, human Cree P0, T85 to T86): after Connect on the human's turn, Maya's first `get_full_game_state` listed the notifications of her turn start and a completed district, and a second one listed nothing. After a save load with the server connected, the listeners were back, and Maya's first read (at T86, after a server restart) listed everything since the load; the notifications resolved by then were worded as plain news. After another server restart her read at T87 listed only what was new since. Not yet seen: a notification with a location, and two agent seats.
- **Notes** only server code can produce, kept in `GameState._change_notes`: the default World Congress votes cast for the seat, and the outcome of a session held after it ended its turn (`end_turn.congress_outcome_notes`).

How the world watch works:

- **The baseline is per player and lasts across turns.** Every seat shares the GameCore state, so the baseline is keyed by player. Until 2026-12-18 it was valid only for the turn it was taken in (global `__civmcp_watch`), and the turn rollover was left to a separate turn report built from snapshots taken at `end_turn` and on the next turn; that report, its threat scan and its warnings were removed.
- **A save load needs no reset.** The global lives in the GameCore tuner state, the same one as the handoff hook, and the keeper detects a load by that state being gone. A server restart keeps the baseline. Since 2026-12-28 `handoff.install_world_baseline` records one for each agent player that has none, together with the other installs, so the first read after a load reports what changed since then. Before, that read only recorded the baseline. Live-verified the same day at T85: the first read after Connect had "Civic complete: Political Philosophy". After a save load with the server connected, the first read reported the HP lost to an attack on the human's turn before Maya's first one, and the attacker coming into view.
- **Hostile units** are every unit of a barbarian, of the Free Cities player (62) or of a player `IsAtWarWith` says we are at war with, standing on a visible plot, keyed by owner and unit id. Keying by unit, not plot, means an enemy that walks into a tile already in view is reported (the plot-based check it replaced missed that). A unit still in view whose owner is no longer at war is not reported as gone. Diplomacy state can lag in GameCore (see "Which context has fresh state"), so the units of a civ that just declared war may come one read late.
- **Neutral units** are all other foreign units on a visible plot, allies and city-states included. One that came into view is reported only when the baseline is from the current turn (the baseline stores its turn number), so a unit found standing in the way during the seat's own turn is listed, while the many that moved during the other players' turns are not. Every read records them, so the first read of a turn sets the comparison for the rest of it. Going out of view is not reported: on the seat's own turn that only means our own unit moved away. A unit whose owner made peace with us while it was in view is not reported as new.
- **Details come from InGame.** Revealed tiles and the tiles of foreign units that came into view are described with the map dump's describer, and new units with `units.lua` limited to their ids (`build_units_query(only_unit_ids=...)`), retried once because InGame can learn of a unit a moment after GameCore. Everything else is printed as finished `TXT|` lines by the Lua: units lost (type, id, last recorded position), hostile units out of view, HP changes, cities, completed techs and civics. The world part of one read is capped at 12000 characters.
- **Own units' HP comes from the units.** The damage and heal floaters on the seat's own units are always dropped from the feedback, as the UI only raises them for units in view of the local player of the moment (see below).
- **Known limits.** A foreign unit that comes into view and leaves again between two reads is not reported. Units that are used up (a Settler founding a city, a Builder's last charge) are listed as no longer on the map.
- **Live-verified at T122 to T125 on 2026-12-18 (Maya P1 at war with the human's Cree P0), through `get_full_game_state`:**
  - The first read of each turn began with the changes block covering the human's turn and the rollover; the read on T122 right after a server restart only set the baseline. `Locale.Lookup` of unit, civ, tech and civic names works in GameCore.
  - A Cree Archer and Horseman that came onto already explored tiles were listed under "Hostile units now in view" (the plot-based check would have missed both); the Horseman moved back into fog the next round and was listed under "no longer in view" with its last position. Cree units that moved between tiles in view were not listed.
  - "Unit HP changes" gave damage (100 -> 79 from an Archer's shot, whose floater was dropped; 100 -> 56 from a barbarian with no floater at all) and healing (79 -> 94). A Hul'che killed by a barbarian and one killed by the Cree were listed under "Units no longer on the map".
  - "Coba grew to population 10", "Research complete: Military Tactics", "Civic complete: Civil Service", and a Great Scientist granted at the rollover under "New unit:".
  - **Peace.** After a peace deal the Cree units still in view were not listed as gone.
  - A city's damage and healing floaters were labelled with the unit standing in the city (`-79 Defenses at (19,16) [your Hul'che]`). Changed on 2026-12-23, see "Whose number a floater shows" under "Game feedback".
- **Neutral units live-verified at T68 to T69 on 2026-12-25 (America P3, at war with nobody), through `execute_commands`, checked against the UI by the human:**
  - A Scout's move brought a Mohenjo-Daro Builder on an explored but fogged tile into view, and the batch listed it under "Neutral units now in view". The next batch did not list it again, and the four neutral units in view since the start of the turn were never listed.
  - A Johannesburg Warrior appeared during the other players' turns. The first batch of T69, sent before any state read, did not list it.
  - Not yet seen: the units of a civ that declares war or makes peace while they are in view, and Free Cities units.
- Not yet seen: a city shrinking, founded or lost.
- **Live-verified at T32-T38 on 2026-12-09 (Zulu) through `execute_commands`**, with the per-turn baseline and the plot-based foreign-unit check:
  - Two scout moves in one batch gave one block of 6 revealed tiles, and the barbarian Spearman at a camp that came into view was listed under "Foreign units now in view".
  - A Scout bought with gold as the only command was listed under "New unit:" with its id and 0/3 moves.
  - `UNITOPERATION_AUTOMATE_EXPLORE` on a Warrior reported its move and 3 revealed tiles in the same batch; the next batch had nothing late to add, so the "Since your last command" path for world changes is not yet seen live.
  - Stepping onto a tribal village revealed 4 tiles (the reward was an envoy, not a unit).
  - The envoy that made us Suzerain of Vatican City revealed 2 tiles and listed three Vatican units that came into view.
  - `levy_military` listed the two levied Warriors under "New units:" with their levy tag. The command printed its own short list as well at the time; that list was removed afterwards, so the command now gives only the count (not live-tested after the removal).
  - A Builder's last charge (`UNITOPERATION_REMOVE_FEATURE`) listed it under "Units no longer on the map".
  - The first batch of each turn reported no world changes, as intended.
- A lost fight, a captured civilian and a unit granted by a tribal village are not yet seen live.

#### Civilizations and city-states met

Added 2026-12-12. The baseline also holds the players we have met (`GetDiplomacy():HasMet`, read in GameCore), and the watch prints `MET_NEW|pid|MAJOR` or `MINOR` for one that is new. The report then describes it, so the agent has the player id without fetching the full state:

- **A civilization** gets the block the Known Civilizations section has for it, under "New civilization met:". It comes from `diplomacy.lua` limited to those ids (`build_diplomacy_overview_query(managed_ids, only_player_ids=...)`), so it has `[player N]` and the "Can:" line. `GameState.managed_ids` (set in `server.py`) hides the attitude of a managed civ, as in the full state.
- **A city-state** gets its lines of the City-States section, under "New city-state met:", from `city_states.lua` limited to those ids.
- When the details cannot be read, a short line still gives the player id.
- Barbarians and the Free Cities player (62) are never reported.

Live-verified at T97 on 2026-12-12 (Rome), through `execute_commands`:

- **`HasMet` is fresh in GameCore.** A Scout stepped next to Brazil's border; the read after the batch reported the meeting, and the InGame details query had the block on its first attempt.
- **The block is complete on the turn of meeting**, except that the capital is not revealed: "Cities: 1 (all in fog)".
- **The capital is revealed only when the human goes through the first-meeting screen.** When the project owner closed the leader screen by hand, the seven tiles around Rio de Janeiro were revealed and came under "Since your last command" in the next batch. In the two runs where the server closed the session (`EXIT`), no tiles were revealed, also not in later batches. Which choice on the screen causes the reveal was not recorded; it is assumed to be the exchange of capital information.
- **Diplomacy works on the same turn once the first-meeting session is closed.** Meeting a new civ opens a leader session. `send_diplomatic_action` with `DIPLOMATIC_DELEGATION` to the id from the block answered `NO_ANSWER` while that session was still open. The command's own cleanup then removed the session, and the same command was accepted on the second try.
- **The batch now closes the session itself.** `execute_commands` ends with `end_turn.clear_diplomacy` (the clean-up of `_auto_clear_diplomacy`: pending deals declined, sessions closed), after the settle wait and before the world read. With that, the delegation sent in the batch after the meeting was accepted on the first try, with nobody touching the UI. A diplomatic action in the same batch as the move that causes the meeting is still sent while the session is open.
- The game's own notification ("You have met a new civilization") arrived under the command that caused the meeting, in the same batch.

Not yet seen live: a city-state met (this game has none), two players met in one batch, a managed civ met, and the fallback line. A meeting while the seat is off the clock is reported by the seat's first read of its next turn, like any other change; until 2026-12-18 a Python diplomatic-state watch in `_auto_clear_diplomacy` reported it, and also wars and denouncements, which now reach the agent only as the game's notifications.

### Loyalty warnings of the settler lens

Verified at T116 to T117 on 2026-12-13 (Rome and Maya), through `get_full_game_state`. Used by `tile_describe.lua` for the `[loyalty:-N]` tag after `[VSL]`.

- `Map.GetContinentPlotsLoyalty()` (InGame) returns a table from plot index to the number on the flag the settler lens draws (`SettlerInfluenceIconManager.lua`, `RealizeInfluenceTiles`). It takes no player argument and answers for the local player.
- **Only tiles with a warning are in the table.** For Maya (4 cities, 25 population) two of the roughly 30 settleable tiles in view had an entry, both next to Rome and Cree at -16. For Rome on the turn before, every settleable tile had one, nearly all at -20; four tiles far from any city had -18, -17, -17 and -10. The project owner's explanation: Rome was in a Dark Age and Cree in a Golden Age.
- **The values depend on the player.** The tile (9,19) was -20 for Rome and -16 for Maya.
- **-20 is the lowest value seen**, which matches the game's cap on pressure per turn.
- **Tiles in the fog and tiles we cannot settle have entries too**: snow at the far end of the map was tagged for Rome. The server shows the tag only on `[VSL]` tiles.
- **The number is the pressure of nearby cities only.** The flag's tooltip (`LOC_SETTLER_LOYALTY_WARNING_TOOLTIP`) reads "The influence of nearby cities would apply N Loyalty per turn to a new city settled here." A new city's own bonuses are not in it.
- On failure of the call the describer prints `MCP_TRACE|tile_describe|...`, which `map.drop_tile_trace_lines` logs and removes from the map text. Without the loyalty rules the function is expected to be nil and the tag is left out; neither case is seen live.

Not verified: that the numbers equal the flags in the lens tile by tile (the project owner compared the overall picture, not single values), and how the value relates to the loyalty a founded city then shows.

### Great People ability text comes with the timeline

Read from the game's `GreatPeoplePopup.lua` (`GetData`, `ViewCurrent`) on 2026-12-14. Used by `lua/great_people.lua`, the Great People section of `get_full_game_state`.

- Each entry of `Game.GetGreatPeople():GetTimeline()` carries finished text: `ActionNameText`, `ActionUsageText` (where the ability can be used, such as "Must be on a completed Holy Site"), `ActionEffectText`, `PassiveNameText` and `PassiveEffectText`. The popup shows them without `Locale.Lookup`.
- Charges come from `GameInfo.GreatPersonIndividuals[id].ActionCharges`, the extra earn conditions from `GetGreatPeople():GetEarnConditionsText(player, id)`.
- The section used to build the text from `GreatPersonIndividualActionModifiers` rows and printed raw modifier types (`PLAYER_UNITS_GRANT_ABILITY`, `DISTRICT_ADJUST_YIELD_BASED_ON_ADJACENCY_BONUS`) for any it did not know, and never showed where the ability can be used.
- A person with no action and no passive text gets an `MCP_TRACE` line, logged as a warning.

Live-verified at T122 on 2026-12-14 (Maya), through `get_full_game_state`: all eight people in the timeline, none recruited, had their action texts. Hildegard of Bingen read "Gain 100 Faith. This Holy Site district's Faith adjacency bonus provides Science as well." with "Requires: Activate at a Holy Site district." Sun Tzu and Artemisia had their passive text, and Artemisia the earn condition for a Great Admiral (a coastal city center or a Harbor); she had no patronize cost. No trace line was printed. The action names are generic ("Activated Effect", "Retire") and the passive name is always "Passive Effect". The template therefore leaves out a name equal to the text of `LOC_GREATPERSON_ACTION_NAME_DEFAULT` or `LOC_GREATPERSON_PASSIVE_NAME_DEFAULT` (`GreatPeople_Text.xml`) and keeps "Retire" (`LOC_GREATPERSON_ACTION_NAME_RETIRE`), which says the unit is used up. Seen live on the same turn: "Active, 1 charge:" for Hildegard, "Active (Retire):" for Sun Tzu and "Passive:" for both Great General and Admiral; "Create Great Work" also stays.

### Great works: slots, moves, themes and the artifact choice

Added 2026-12-31, read from the game's files (`GreatWorksOverview.lua`, `GreatWorksOverview_Expansion2.lua`, `ChooseArtifact.lua`). What was verified live is listed at the end of the section. Used by the Great Works section, `move_great_work` and `choose_artifact`; the shared rules are in `lua/great_works_common.lua`.

- **The engine has no check for a move.** The rules exist only in the screen's Lua (`CanMoveWorkAtAll`, `CanMoveGreatWork`), so we mirror them. The request is `PlayerOperations.MOVE_GREAT_WORK`; a taken slot means a swap, and both works must fit and be movable.
- **Locks.** Sculptures, landscapes, portraits and religious art are locked for `GREATWORK_ART_LOCK_TIME` (10) turns, counted from `GetTurnFromIndex`. The tooltip says "Moved into this slot recently", the variable is called `iTurnCreated`: whether a move restarts the lock is not known. Artifacts can only be swapped, between full museums.
- **Themes.** `IsBuildingThemedCorrectly` is the verdict. Only the two museums have `Theming*` flags in `Building_GreatWorks`. The screen hardcodes the two building names; we read the flags.
- **Themed by being full.** Kristina: `GetCulture():IsAutoThemedEligible(buildingHash)`, for buildings with 3 or more slots and wonders with 2 or more. England: `GetAutoThemedBuilding()`, but Gathering Storm deletes that trait (`Expansion2_RemoveData.xml`). Whether `IsAutoThemedEligible` is false for a building with too few slots is not known.
- **No store for works without a slot was found.** Activating a great person and receiving a work in a deal both need a free slot. What happens to a relic earned without one is not known.
- **An Archaeologist does not carry artifacts around, as far as the project owner has seen**: the artifact appears in a slot after the choice. `unit:GetGreatWorkIndex()` and the AI behavior tree text "moves to his home and donates any carried artifact" (`BehaviorTrees.xml`) look like remains of an earlier design. The section therefore lists Archaeologists under "Units that can create works".
- **The artifact choice** blocks the end of the turn (`ENDTURN_BLOCKING_ARTIFACT`) through a notification. The popup opens only when that notification is activated, and only its buttons send `PlayerOperations.CHOOSE_ARTIFACT_PLAYER`. Hiding it should therefore leave the choice open. `dismiss_popup` does not touch it (`ChooseArtifact` is not in its lists), and our request does not need it.

Live-verified at T107 on 2026-12-31 (Cree P2, writings only), through `get_full_game_state`, `execute_commands` and `get_trade_options`:

- **The section** listed 9 slots in 5 buildings (Palace, two Amphitheaters, an empty Art Museum, a Temple) with their 4 writings, without a trace line. A Great Admiral and a Great Scientist, who create no works, were left out.
- **A move** to an empty slot and **a swap** with the work in the Palace were confirmed by the reads after the request. The same writing was moved three times in the turn, so writings have no lock.
- **Refusals**: `WRONG_SLOT_TYPE`, `SLOT_NOT_FOUND`, `ALREADY_THERE`, `WORK_NOT_FOUND`, `NO_SLOTS`, `CITY_NOT_FOUND`, and `NO_ARTIFACT_CHOICE` from `choose_artifact`.
- **The ids** are the ones `get_trade_options` lists.

Not yet seen: a locked work, artifacts, a themed or partly themed building, Kristina's rule, the "Units that can create works" list, and a dig with its choice (also with the popup open).

## Which context has fresh state

The two Lua contexts update at different times for different subsystems, and the direction is opposite for combat and diplomacy.

| Subsystem | Fresh in | Stale in | Read with |
|---|---|---|---|
| Unit HP after combat | GameCore | InGame | `execute_read` |
| Diplomacy validity and state | InGame | GameCore | `execute_write` |

### An order from InGame reaches GameCore after the script

Measured on 2027-01-02 through `run_lua`, with GameCore reader functions stored in `ExposedMembers` and called from InGame. `RequestOperation` only queues the order: GameCore carries it out after the script has returned, and InGame learns of the result in the same frame or a later one. So there are two delays, and neither context shows the effect in the script that made the request.

| Order | Save | GameCore changed | InGame changed |
|---|---|---|---|
| `UnitManager.RequestOperation`, `MOVE_TO` one tile (Builder) | T85, Maya: 233 revealed tiles, 3 cities, 8 units | frame 2, 0.066 s | frame 3, 0.098 s |
| The same (fortified Crossbowman) | T111, Cree: 1670 revealed tiles, 11 cities, 27 units | frame 2, 0.066 s | frame 3, 0.099 s |
| `CityManager.RequestOperation`, `BUILD` (Workshop to Walls) | the same T111 save | frame 2, 0.066 s | frame 2, 0.066 s |

- **How it was measured.** A per-frame handler, set in the same script as the request, read both contexts on every frame for 180 frames. Frame 1 is its first call. The change came between the frame before the one listed and that frame. Nothing changed later, and the position and the moves left changed together.
- **The size of the game state made no difference to the move.** Both saves ran at about 33 ms per frame, which looks like a frame cap. The delay probably follows the frames, so it may be longer in seconds when the game runs slower; that was not tested.
- **A direct change in GameCore is immediate there.** `UnitManager.ChangeMovesRemaining`, run in GameCore through an exposed function, was visible to the GameCore reader in the same script, while InGame still had the old value. So the reader does see live state, and the old values right after a request mean that the order had not been carried out.
- **What follows.** Never verify an order in the script that requests it, not even through an `ExposedMembers` function. Wait for the marker's echo (next section), or poll GameCore in later round-trips until the change shows, with a time limit.
- **A per-frame handler in InGame.** `ContextPtr:SetUpdate(function(dt) ... end)` is called every frame with the seconds since the last one, and `ContextPtr:ClearUpdate()` ends it. A context has one such handler. Neither the base game's nor Gathering Storm's `InGame.lua` sets one, so the InGame context's is free; no installed Workshop mod was found using it either. Prints made after the script has ended do not reach the caller, so record into a table and read it with a second script.

Each row is a single run on the seat's own turn. More kinds of request were measured the same day, see the next section.

### A marker that shows when an order is done in both contexts

Probed on 2027-01-02 at T122 (Maya P1, at war with the human's Cree) through `run_lua`, with the per-frame recorder described above.

Used by `command_runner.run_command`: a command is a Lua file with `start()` and `report(before)` (`lua/command_start.lua` explains them), and the runner sends the order with a marker, waits for the echo and then runs the report in InGame. A report can send a follow-up order instead, which gets its own marker and report (`attack_unit` cancels an attack that stays queued). `handoff.install_command_sync` installs the two listeners. When the echo is late the runner closes popups and diplomacy sessions once; if that does not help, the batch stops.

Every command of `execute_commands` waits this way. Those that wait for another player's answer, and `skip_unit`, keep their own flow, and the executor sends a marker of its own after them (`@command(sync_after=True)`, see `commands.py`). `settle_ui` uses the same echo.

**Only `move_unit` has been tried live.** The other commands were converted on 2027-01-02 and have only run against a simulated game. Open questions for the live test:

- The echo after founding a city, envoys, governors, a government change, trade routes, religion, great people and great works.
- Whether it covers a change made directly in GameCore (`skip_unit` uses `FinishMoves`).
- Whether the leader screen of a war declaration, a denouncement or a deal is closed by its command (`diplo_session.py`). The command waits at most 2 s for the screen to come up, closes it and returns. Until 2027-01-02 this ran in the background, 2 s after the command and 8 s after a war declaration. If a screen comes up later than that, it stays open.
- Whether `resolve_city_capture` works in the same batch as the attack. The agents are still told that it does not.
- Whether the game feedback is complete when the echo arrives. Then the wait at the end of a batch (`_FEEDBACK_SETTLE_SECONDS`) can go.

Live-verified on the same save at T122 with `move_unit`, through `execute_commands`:

- **Units in line.** Three units that each moved onto the tile the one before had just left, and a swap, in one batch. Each took 0.2 to 0.33 s from the order to the echo, and the batch of four moves 1.9 s.
- **An open wonder popup.** The runner closed it, reported the move and went on with the batch.
- **No echo at all** (its listener removed by hand): the batch stopped after 11 s with `SYNC_TIMEOUT`, and the commands after it were not sent. With the listener back the next batch ran as usual.
- **The leader screen does not hold the echo.** With the screen of a `DIPLOMATIC_KUDO` session open, two echoes arrived after 0.07 and 0.4 s, although `InitializeView` in `DiplomacyActionView.lua` calls `UI.ReferenceCurrentEvent()`. The screen of a first meeting was not tried.
- **A unit that has moved into a zone of control** (`unit:HasMovedIntoZOC()`) stays put with moves left. The order stays queued and `GetMoveToPathEx` gives turn 1. `ChangeMovesRemaining` does not clear the flag. `move_unit` said `BLOCKED (tile appears passable ...)`; since then it names the zone of control and the queued move (live-verified the same day; a mountain as the target is still named first).

Not yet seen: a move that captures or displaces a civilian, a unit that dies on the way, and the first meeting with a civ.

- **The marker.** `UI.RequestPlayerOperation(me, PlayerOperations.EXECUTE_SCRIPT, { OnStart = "SomeName", n = 1 })` from InGame calls the GameCore listener added with `GameEvents.SomeName.Add(function(playerId, params) ... end)`. The listener can be added from the GameCore tuner state.
- **Requests are carried out in the order they were sent**, whatever their kind. The marker's listener took a snapshot of GameCore, and each snapshot held exactly the orders sent before it. Seen for `UnitManager.RequestOperation` and `RequestCommand`, `CityManager.RequestOperation` and `RequestCommand`, `UI.RequestPlayerOperation` and `RequestPolicyChanges`, mixed in one script. GameCore reached the marker on frame 2 or 3 (0.066 to 0.1 s).
- **The echo.** `ReportingEvents.SendLuaEvent("SomeEcho", { n = 1 })` called from that GameCore listener raises `LuaEvents.SomeEcho` in InGame. It waits in the same event queue as the changes: in every run InGame already showed all orders up to that marker when the echo arrived.

| Orders in the script | GameCore changed | Echo arrived |
|---|---|---|
| Move, production | 0.065 s | 0.165 s |
| Research, civic, unit purchase, policies | 0.067 s | 0.100 s |
| Ranged attack | 0.065 s | 0.921 s |
| Melee attack | 0.066 s | 1.287 s |
| Ranged attack, move, auto-explore, production | 0.066 s | 1.023 to 1.350 s, in the order sent |

- **Marker reached but no echo means a popup holds the event queue.** With the wonder popup open (Hanging Gardens, finished with `FinishProgress` in GameCore), a move and its marker were done in GameCore at once, while InGame did not change and no echo came for 16 s. The echo arrived 0.2 s after InGame caught up, once the server had closed the popup.
- **Taking `UI.ReferenceCurrentEvent()` in a `LuaEvents` or `Events.UnitMoved` listener did not hold the queue**, so a popup cannot be simulated that way.
- **Two adjacent units.** One unit was ordered off a tile and another onto it in the same script, and both moves were carried out. InGame still showed the first unit on the tile when the second order was sent, which is why the stacking check of `build_move_unit.lua` refused the second move in a batch before the command runner.
- **Auto-explore moves the unit in one step.** Two tiles were covered between two frames in GameCore.
- **A melee attack across a river was queued, not carried out**, by a Warrior showing 2/2 moves (`GetMoveToPathEx` gave turn 2). The queued order was there once the marker was reached. The unit had been placed with `PlaceUnit` and `ChangeMovesRemaining`, so this may not hold for a unit that has not moved.

### Research and civic requests need the hash and an insert mode

Verified in the same session. `PlayerOperations.RESEARCH` and `PROGRESS_CIVIC` did nothing with the row index in `PARAM_TECH_TYPE` / `PARAM_CIVIC_TYPE`. With the type's hash and `PARAM_INSERT_MODE = PlayerOperations.VALUE_EXCLUSIVE`, as `ResearchChooser.lua` and `CivicsChooser.lua` send it, both took effect. `set_research.lua` sends them this way since 2027-01-02. Before, `set_research` and `set_civic` only worked through a fallback that wrote GameCore directly, which could also set a tech whose prerequisites were missing; that is now refused with `NOT_AVAILABLE`.

### `UNLOCK_POLICIES` charges gold we do not have

Verified in the same session. `PlayerOperations.UNLOCK_POLICIES` took 195 gold (`GetCostToUnlockPolicies()`) from a treasury of 11.71 and left it at -183.29. `set_policies.lua` therefore compares the cost with the treasury first and refuses with `CANNOT_AFFORD_UNLOCK`. A game rule can make the currency faith (`GOVERNMENT_UNLOCK_WITH_FAITH`, read from `GovernmentScreen.lua`; not seen live).

### Combat HP

InGame shows the result of a combat a moment after GameCore. Measured at T125 on 2026-12-25 (Maya, a Hul'che firing at an adjacent Cree Horseman through `attack_unit`), with a listener that read both contexts on every `Events.GameCoreEventPublishComplete`:

| Time | InGame | GameCore | |
|---|---|---|---|
| before the shot | 79 | 79 | |
| 0.00 s | 79 | 42 | the combat resolved in GameCore |
| +0.66 s | 42 | 42 | `Events.UnitDamageChanged` fired |
| about +5 s | 42 | 42 | read again by unit id and by tile |

- **It does catch up in the same turn.** This section used to say that InGame keeps the old HP for the rest of the turn, however long you wait. That was wrong. The earlier cases behind it (a melee attacker at 88 HP in GameCore and 61 in InGame, a Scout at 100/100 after a city strike) were reads right after the attack, or InGame may have been held up by a popup (see "InGame is behind while a popup holds the event queue"); which one is not known.
- A melee attack took 1.3 s to show in InGame (see the marker's table above).

`attack_unit` and `city_attack` read the HP in InGame, before the order and again after its echo. That is safe because every command waits for its echo, so InGame is up to date when the next one starts. An attack on a unit that the attack before it killed finds no target (`NO_ENEMY`). Until 2027-01-02 commands did not wait, and both reads came from GameCore.

- **The attack landed when the target or the attacker differs** from before.
- **A dead unit can still be returned by id, at x = -9999.** That counts as killed.
- **For a district both the walls and the city's own HP are compared**, so damage behind walls at 0 is seen too.

`GetMaxDamage` and `GetDamage` with `DefenseTypes.DISTRICT_OUTER` and `DISTRICT_GARRISON` work in GameCore (read on 2026-12-25 for all 19 city centers and encampments on the map, with and without walls). This section used to say that they exist only in InGame.

Not yet seen live in this form: any attack. Worth trying are two attacks on one target in a batch (the first kills it, or it survives), a melee attack that is refused for movement and cancelled, an attack on a district (walls standing or at 0), and a captured city.

### Diplomacy state

After a diplomatic effect registers, such as a completed friendship, a GameCore read still returned the old state: `IsDiplomaticActionValid` true and `GetDiplomaticStateIndex` -1. The InGame read and the game UI showed validity flipped to false and both state indices at 1 (verified at T85).

Read diplomacy outcomes through InGame, as `diplo_session.await_ai_answer` and `build_diplo_effect_check` do. Same-frame staleness still applies in InGame, so re-read in a separate round-trip after about 0.5 s.

### InGame is behind while a popup holds the event queue

Reported by an agent and reproduced on 2026-12-24 on the same save (Cree P2, T66, the Hanging Gardens finished at the turn rollover).

- **What happened.** `wait_for_turn` answered "Your turn", which it reads from GameCore, and the `get_full_game_state` right after it, which reads InGame, showed most of the state from before the turn started: units with 0 moves, a city's old population, the old era score, finished buildings missing, `building: nothing (-1 turns left)`.
- **The cause.** InGame learns of changes through the engine's event queue. A popup that uses `ExclusivePopupManager` (`PopupManager.lua`) takes `UI.ReferenceCurrentEvent()` and holds the queue until it is closed. Here it was `WonderBuiltPopup`. The changes before the held event had arrived (the wonder itself was in the city's building list), the ones after it had not.
- **It does not pass by itself.** With the popup left open, InGame was unchanged after more than 20 seconds.

| Read | InGame, popup open | GameCore, popup open | InGame, popup closed |
|---|---|---|---|
| Population of Mistawasis | 2 | 3 | 3 |
| Moves of the Okihtcitaw | 0 | 3 | 3 |
| Era score | 43 | not read | 47 |

- **InGame catches up on a later frame.** The values were still old in the script that called the popup's `Close()`, right after the call, and new in the next script 2.6 s later. The time in between was not measured.
- **No flag shows it.** While InGame was behind, `Players[seat]:IsTurnActive()` was true, `UI.CanEndTurn()` true, and `UI.IsProcessingMessages()` and `UI.HasSentTurnComplete()` false.
- **Which popups do it.** From the game's files, the users of `ExclusivePopupManager` are the wonder, natural wonder, era, project, natural disaster and corporation popups. `DiplomacyActionView` and `AdvisorPopup` take the same hold themselves. Only the wonder popup was tested here. `BoostUnlockedPopup` was open while InGame was up to date.
- **Readable in both contexts:** gold and faith balance, the current research and its progress, a city's population and buildings, a unit's moves. They were equal once InGame had caught up. `GetCulturalProgress` and the city's `GetFood` are missing in GameCore, `CurrentlyBuilding` in InGame.

**The fix.** `ui_sync.settle_ui` closes the popups, sends a marker and waits for its echo (see "A marker that shows when an order is done in both contexts"), for at most 5 seconds. `wait_for_turn` runs it before it answers "Your turn", `get_full_game_state` before it reads; without an echo the state starts with a warning and the server logs the reason. It asks GameCore first and does nothing when the seat is not on turn. Until 2027-01-02 it compared the values above in both contexts until they agreed (`lua/sync_snapshot.lua`). That comparison still runs once after the echo and only logs, because the echo has not been tried at a turn start; delete it when it has shown no difference there. It does not close a diplomacy screen; `wait_for_turn` runs `end_turn.clear_diplomacy` first for that (see "The agent's own built-in AI opens a leader screen at its turn start").

**Verified live** on 2026-12-24 on the same save, in the earlier form that compared values, through the tools: `wait_for_turn` was already waiting when the human passed the turn, and the first `get_full_game_state` after it had population 3 with the Granary, full moves, era score 47 and Drama and Poetry boosted, with no warning. In the middle of the turn, a unit move and a chop that grew a city also led to no warning. Not yet seen: the warning itself, the other popups that hold the queue, and a check right after an attack (InGame may show old moves for a moment, as it does old HP). A diplomacy screen open at the start of a turn was seen on 2026-12-25: the compared values were equal in both contexts all the same.

## Game feedback: notifications, popups and floating text

Verified live on 2026-12-04 in two handoff games (Maya T85 to T89, Arabia T1 to T3), with listeners added from the InGame context. Used by `lua/effect_log.lua`, `lua/effects.py` and `change_tracker.py`, which list this feedback under each command of `execute_commands` and among the changes at the top of the game state.

The game tells a human what an action did in three ways. Each is an engine event that a script in InGame can listen to with `Events.<name>.Add`, alongside the game's own handlers:

| What the human sees | Event | Arguments |
|---|---|---|
| Icons on the right | `Events.NotificationAdded` | `playerID, notificationID`; read the text with `NotificationManager.Find` |
| Auto-closing popup at the top | `Events.StatusMessage` | `message, displayTime, type, subType` |
| Text floating over a tile | `Events.WorldTextMessage` | `messageType, delay, x, y, text, visibility, targetID` |

What each action raised:

| Action | Notification | Popup | Floating text |
|---|---|---|---|
| Enter a tribal village | "Tribal Village Contacted" (+1 era score) | none | the reward, e.g. `+1 New Population` |
| Attack | none | "Your Warrior (38 damage) attacked an enemy Warrior (32 damage)!" | damage on both tiles, XP on the attacker's |
| Pillage | none | "You received 58 [ICON_Faith] Faith in plunder from your pillaging." | `+58 [ICON_Faith]` on the tile |
| Heal at end of turn | none | none | `+10` on the unit's tile |
| Declare war | "Declaration of War" | none | none |
| Capture a civilian, either direction | none | none | none |
| Build an improvement | none | none | none |

Details that the implementation depends on:

- **Popups are worded for the local player.** When the human attacked an agent's unit, the popup read "Your Warrior attacked an enemy Warrior" from the human's side. No "your unit was attacked" text is produced for the other player. So a popup is only shown to the seat that was the local player when it was raised.
- **Floating text has no perspective**, only a tile, and it is raised for fights anywhere on the map, including ones the seat cannot see. The listener records which players could see the tile at that moment and the reader filters on it. In every case seen, the `visibility` argument was 0 and `targetID` was -1.
- **Damage and heal floaters are not a complete record.** `UnitFlagManager.lua` only creates one when the unit's flag is visible to the local player of that moment. At the end of a turn the damage-changed event fired for a Cree and a barbarian unit, but floaters appeared only on the local player's own units. A unit hit during another player's turn, out of that player's sight, gets none. The change tracker therefore takes HP changes of the seat's own units from the world watch and always leaves those floaters out (`effects._own_unit_hp_floater`).
- **The unit on a floater's tile may not be the unit the number belongs to.** The number appears a moment after the HP change. When the human killed an agent's warrior in melee, the `-36` on the dead warrior's tile arrived after the Cree warrior had moved in, and the attacker's own `-21` arrived on a tile it had already left (2026-12-04, T86). `Events.UnitDamageChanged` fires first, while the unit is still in place, so the listener remembers the damaged unit per tile and the floater with the same number takes its label from that.
- **Damage floaters come from Lua, and still raise the event.** `UnitFlagManager.lua` creates them with `UI.AddWorldViewText` on `Events.UnitDamageChanged`; that call raises `WorldTextMessage` like the engine's own floaters (XP, yields, rewards). One listener covers both. Lua-raised ones carry `EventSubTypes.DAMAGE` as message type.
- **The event arrives on a later frame.** A script that calls `UI.AddWorldViewText` does not see its own event before it returns. After a real command the feedback was in the log by the next round-trip, but `execute_commands` still reads once more after a short wait.
- **Gossip uses `StatusMessage` too**, with `type == ReportingStatusTypes.GOSSIP`. Combat and plunder popups have `ReportingStatusTypes.DEFAULT`. Only the latter are logged.
- **`NotificationAdded` repeats.** The engine raises it again for every open notification at the start of a turn, and "Command Units" gets a new id after almost every command. The listener logs each (player, id) pair once, and `effects.py` drops the notification types that carry no news. "Command Units" is shown as "Action required:" while it blocks the end of the turn and dropped otherwise. So a notification that stays open over several turns is reported once. One that was open before the listeners were installed is reported once the engine raises it again.
- **An agent civ gets no notification of some events outside its own turn.** Seen for a war declared on it and for a wonder. The war: verified at T85 on 2026-12-28 (Cree P0, human, on Maya P1) with a probe on the notification lists and events: Cree got "Declaration of War", Maya's list stayed empty until the human's turn ended, and the ids then created for her (227 to 234) had no gap and no war among them. `Events.DiplomacyDeclareWar(0, 1)` did fire in InGame at once. The wonder: Rome, which both had met, completed the Oracle during the AI players' turns of T86, while the human was local; Cree got "Wonder Completed" and Maya nothing. The likely reason is that the engine creates notifications only for the player that is human at that moment. Other events are not tested.
- **"Command Units" is one notification per player.** `GetCount()` is the number of units that need orders: it was 4 with four units for which `IsReadyToMove()` was true (T86, same day). Giving one of them an order replaced it with a new notification with count 3, so a new id does not mean that another unit needs orders.
- **Text is marked up** with `[COLOR_*]`, `[ENDCOLOR]`, `[NEWLINE]` and `[ICON_*]` tags. `clean_game_text` (`game_text.py`) removes them; see "Game text carries markup".
- **The listener notes which units stand on a floater's tile** with `Units.GetUnitsInPlotLayerID(x, y, MapLayers.ANY)`. `Units.GetUnitsInPlot(plot)` works in InGame too, but leaves out religious units and traders (see "`Map.GetUnitsAt` misses religious units and traders").
- **The listeners must read the real local player.** `connection.apply_perspective` replaces the text `Game.GetLocalPlayer()` with the seat's id in every script, including function bodies that are installed once and then run during other players' turns. `effect_log.lua` therefore calls `Game["GetLocalPlayer"]()` inside its listeners. The same applies to anything run through `run_lua`.
- `Events.GoodyHutReward(playerID, unitID, rewardType, rewardSubType)` and `Events.ImprovementActivated` also fire in InGame for a tribal village, but carry only type hashes. The floating text has the finished wording.

Only one tribal village reward (population) was observed. Gold, units and boosts are expected to arrive the same way, because no Lua file in the install builds that text, but they are not yet seen.

The capture of a civilian raises none of the three, so it is reported from the command result (`attack_unit`) on the capturing side. On the losing side the world watch lists the unit under "Units no longer on the map".

### Whose number a floater shows

Read from the game's Lua on 2026-12-23, and the labels in `effect_log.lua` that build on it live-verified the same day at T122 to T123 (Maya P1 at war with the human's Cree P0), through `get_full_game_state` and `execute_commands`:

- Cree attacked Uxmal, a walled city with a fortified Hul'che inside. The changes block listed `-7 Defenses`, `-4 Health`, `-15 Defenses`, `-26 Health` and the healing `+1 Health`, each `at (19,16) [your Uxmal City Center]` without the Hul'che. The numbers add up to the city's HP (199 to 170) and walls (85 to 63) in the state.
- The attacker's own damage kept its unit label: `-8 at (18,15) [Cree Man-At-Arms]`.
- The Hul'che shot from the city: `+4XP at (19,16) [your Hul'che, your Uxmal City Center]`.
- Religious pressure, at T53 to T54 in another game (Sumeria P1, Russia P0 human): our Apostle spread religion while standing on Shuruppak's center, `+220 Zoroastrianism at (12,11) [your Apostle, your Shuruppak City Center]`. Russia's Apostle then spread on the same city during its own turn, from the tile next to it, and our next read had `+220 Eastern Orthodoxy` with the same label.
- Not yet seen: an encampment, a unit and its district both damaged at once (a flood), and a city captured by the hit.

How it works:

- **Unit and district damage are worded differently.** `UnitFlagManager.lua` writes a bare `-36` or `+10` on `Events.UnitDamageChanged`. `CityBannerManager.lua` writes `-36 Health` (garrison) or `-79 Defenses` (walls) on `Events.DistrictDamageChanged`. Both use `EventSubTypes.DAMAGE`. A unit and the district it stands in, both hit by a flood, should therefore get one floater each.
- **District floaters are recognised by the game's own texts**, `LOC_WORLD_DISTRICT_GARRISON_DAMAGE_*_FLOATER` and `LOC_WORLD_DISTRICT_DEFENSE_DAMAGE_*_FLOATER`, looked up with the number, so the check does not depend on the language. They are labelled with the district alone (`your Coba City Center`) and do not use up the remembered damage record of a unit on the tile.
- **The district's owner is read when the floater appears**, so the last hit on a city captured in that moment may name the new owner.
- **Abilities gained by a unit** are also raised with `EventSubTypes.DAMAGE` (`OnUnitAbilityGained`), without a number. They keep the units on the tile as label.
- **Every other floater** has nothing that says whether it is about a unit or the city, so on a city center the label lists the units and the city.

### Completed city production

Verified at T53 to T55 on 2026-12-10 (Sumeria), with a probe listener added through `run_lua` in InGame.

- **`Events.CityProductionCompleted(playerID, cityID, orderType, itemIndex, canceled, typeModifier)` fires when a city finishes an item.** `orderType` was 0 for a unit, 1 for a building and 2 for a district, with `itemIndex` the row index in `GameInfo.Units`, `Buildings` or `Districts`. 3 is a project: not seen in that test, but on 2026-12-23 the log reported "Sippar completed production of PROJECT_ENHANCE_DISTRICT_HOLY_SITE" at a turn rollover. `canceled` was false in every event.
- **It fires twice for a district** and once for a unit or a building.
- **It fires for every player's cities**, whoever is the local player (Russia, Inca and a city-state were seen from the Sumerian seat).
- **A dropped item raises nothing.** Sippar had an Encampment under construction at (3,3). A barbarian Swordsman moved onto the tile (it captured a Builder standing there). At the start of Sippar's next turn `DistrictBuildProgressChanged` reported the progress going from 29 to 58 percent, and then the queue was empty. No `CityProductionCompleted`, `CityProductionChanged`, `CityProductionQueueChanged` or `DistrictRemovedFromMap` followed. The district stays on the map, incomplete.

So a changed queue item does not prove a completion, and the event is the only reliable sign of one. `effect_log.lua` records it as kind `P` ("Sippar completed production of DISTRICT_ENCAMPMENT"), drops the repeat for a district, and the reader shows a seat its own cities' entries. The line appears under the command that completed the item (a chop or harvest), or among the changes at the top of the seat's next `get_full_game_state` or batch. Nothing else reports production.

Until 2026-12-28 the first turn after a save load was not reported, because a seat's first read of the log only marked its place. Now it is, if the listeners were installed again before that turn started.

Live-verified at T55 to T57 on the same day, through `get_full_game_state` and `execute_commands` after a server restart:

- **Rollover report** (the turn report of the time). The T55 to T56 report listed "Uruk completed production of UNIT_WARRIOR", the same for Sippar and Ur, and "Lagash completed production of BUILDING_LIGHTHOUSE". Cities that finished nothing had no line.
- **A chop.** `UNITOPERATION_REMOVE_FEATURE` on a forest gave "+35 Production at (6,3)" and "Adab completed production of UNIT_CATAPULT" under the command, and the Catapult was listed under "New unit:".

Not yet seen: a project, a completed district through the new listener (the duplicate was only seen with the probe), and `canceled` being true.

## Handoff: only the local player is human

In the human-vs-agent handoff, the keeper makes one managed civ the local player at the start of its turn. The engine treats that civ as human and every other player as built-in AI for the whole turn. That includes the other managed civs.

Consequence (verified at T49): opening a diplomacy session with `DiplomacyManager.RequestSession` to any non-local player makes the engine's AI answer for that player within seconds. A `DECLARE_FRIEND` to AI Brazil was auto-accepted. The same request to the managed Cree civ was auto-rejected during the agent's turn. `SendWorkingDeal` auto-resolves deals for managed civs for the same reason. There is no Lua-visible moment between "proposed" and "AI decided".

### A missing handoff hook means a save was loaded

The handoff hook (`__civmcp_handoff`) lives in the GameCore tuner state, which the game destroys when a save is loaded or the game restarts. `HandoffKeeper` polls for it every 2 seconds (10 until 2026-12-28) and re-installs it when it is gone. The game refuses the tuner connection until it is fully loaded (from the project owner), so a new connection never finds a half-loaded game. Seen in the server log when the human reloaded an earlier save while the server kept running (2026-12-08): the status queries failed during the load, then `Handoff installed` was logged about 18 seconds after the load began.

The server has no other reload signal: seat tokens stay valid and each seat's `GameState` keeps what it remembered. So the keeper runs its reload callbacks (`add_reload_callback`) when a non-forced install reports `HANDOFF|installed`, which the install Lua prints only when it had to create the handler (`HANDOFF|updated` when it was there). The keeper's status query cannot be used for this: while the save loads it times out with a partial reply and no `HOOK|` line, the keeper installs on that, and by the next poll the hook is back (seen live the same day, where a check on the status reply missed the reload). The callback registered in `server.py` calls `Seat.reset_after_save_load` on every seat, clears `conn.last_autosave_turn` and empties the deal and diplomacy mailboxes (`DealMailbox.clear`, `DiploMailbox.clear`). A seat keeps its claim and drops its turn timer; its `GameState.reset_after_save_load` drops the end-turn bookkeeping, the turn high-water mark, the pending change notes and the World Congress bookkeeping (the place in the feedback log is kept in the game and goes with the load). What this looked like before the reset existed (live, same day): a civ met again after a reload to before the meeting was not reported, and a replayed turn got a turn-timer warning from the turn played before the load.

The world watch's baseline needs no reset: it lives in the GameCore tuner state and is gone with the load, and the keeper's install records a new one for each agent player. (Until 2026-12-18 a turn report was built from snapshots in Python, and the reset dropped them, so the first turn after a load had no report either.)

The mailboxes are emptied whole, also of proposals made before the save point: the server cannot tell those from later ones on the loaded turn itself, and a proposal accepted in a game where it was never made is the worse error. A proposal lost this way has to be made again.

The game store (diaries and chat messages, see "Game properties are stored in the save") is not emptied: the callback schedules `_attach_game_store(after_load=True)`, which drops what is filed under the loaded turn and later, then reloads the message mailbox from the store.

### Game properties are stored in the save

Verified on 2026-12-15 (Maya P1, T85 to T86). `Game:SetProperty(key, value)` and `Game:GetProperty(key)` work from the GameCore tuner state (`execute_read`). Gameplay objects also have them (players, plots, units, cities), and the scenario DLCs use them for state that has to persist (`BlackDeathScenario_StateUtils.lua`, `CivRoyaleScenario_StartScript.lua`). They are not available in InGame: the UI side of those scenarios sends `PlayerOperations.EXECUTE_SCRIPT` to a gameplay handler instead.

A string property set on T85 was still there after the T86 autosave was loaded. A value only reaches disk with the next save, so a save made before it was set does not have it.

The game store uses this: `lua/game_key.lua` stores a random `CIVMCP_GAME_ID`, and the store file is `~/.civ6-mcp/game_{id}.json`, so every save of one game finds the same file and no other game does (`civ_mcp/game_store.py`). The GAME_SYNC_RANDOM_SEED alone is the same for all saves of a game and can repeat across games.

The store files everything by turn: `{"turns": {"41": {"diaries": {"maya": {...}}, "messages": [...]}}}`. Pruning happens in one function, `server._attach_game_store`, which also binds the message mailbox to the file. Code that uses the diary or the mailbox never prunes or binds. It runs in two places:

- **At server start**, when the forced handoff install succeeded: it drops the turns after the current game turn, which covers a save loaded while the server was not running. The current turn is kept, so a write after a restart mid-turn merges into that turn's entry.
- **After a save load detected by the keeper** (the reload callback): it drops the loaded turn and later (`drop_turns_from`). The loaded turn goes too, so the first diary write after a load starts that turn's entry fresh instead of merging into the abandoned game's. If the game was not reachable at server start, the keeper's first install once it is reports a created hook, so this path also covers that start.

The keeper is started only after its reload callback is registered, so a game that becomes reachable during server startup is not missed.

Known gap: the keeper polls every 2 seconds. A message or diary entry written in the seconds between a save load and its detection is filed under the loaded turn and then dropped with it, and if another game was loaded, a chat message in that window goes into the previous game's file.

Each part reads as of the game turn T in its own way: the diary uses entries from before T (the entry for T is written after T is played), the chat messages up to and including T.

The diary rules were live-tested on 2026-12-15 (Maya T85 to T87) with the former per-civ diary files, which kept the same turn rules.

### The human is local while the built-in AI players move

The handoff handler moves the local-player slot to a managed player when that player's turn starts, and to nobody else. Left at that, the last agent in turn order stays local while the built-in AI players move, and the engine treats it as the human for that whole phase:

- **AI-initiated diplomacy toward that agent opens a real session.** The human saw leader screens addressed to the last agent's civ after that agent had ended its turn, and had to answer them by hand.
- **A World Congress session opens for that agent** (see "World Congress").

So a second `GameEvents.PlayerTurnStarted` listener (`lua/handoff_return_to_human.lua`, installed by `handoff.install` after the handler) moves the slot to the human when a player that is not managed starts its turn while an agent holds the slot. The agent's turn is complete by then, so nothing of it is handed to the built-in AI. The human is then local during the AI phase, as in an ordinary single-player game: the human answers the AI's diplomacy and votes in the congress.

Consequences to keep in mind:

- **Every agent is now a non-local player during the AI phase**, so a built-in AI's proposal to any agent is answered by the engine's AI for it. Before, that applied to all agents but the last.
- **"The human holds the slot" no longer means "it is the human's turn".** The status query (`lua/handoff_status.lua`) therefore also reports whether the local player's turn is active (`ACTIVE|`, `TurnOwnership.local_turn_active`), and `describe_ownership` says "the built-in AI players are moving" for the human's slot with an inactive turn. See "Notifications to the human expire with the turn" below for what went wrong before that.
- **The handler still runs when the human's turn starts**, with the human already local. `SetLocalPlayerAndObserver` with the id that is already local did no harm (2026-12-05, T56).
- `build_status_lua` reports the hook as installed only when both listeners are present, so a game armed by an older server gets the second one from the keeper.

Verified live on 2026-12-05 for a swap at the first AI player's turn start on a World Congress turn (done by a temporary hook; the session opened for the human), and on 2026-12-06 for the permanent listener on a congress turn and on an ordinary turn, with one agent (see the run under "World Congress"). Not yet seen: a built-in AI's proposal reaching the human during the AI phase, and more than one agent.

### Dedications: the built-in AI chooses for every agent

Verified on 2026-12-23 (Hungary human P0, Zulu P1 managed, the change to the Classical Era from T40 to T41), with logging listeners in both contexts and several reloads of the same save. An agent cannot choose its dedication, and this is accepted as a limitation. There is no `choose_dedication` command; `get_dedications` shows what the civ got.

- **The choice opens for all civs at the rollover.** At `GameEraChanged` every major civ had `GetPlayerNumAllowedCommemorations` 1 and no active dedication, and that was still so during the whole of the human's T41.
- **The AI chooses when the civ's own turn is activated.** Zulu's dedication was there at `Events.PlayerTurnActivated(1, true)`, while the built-in AI civs after it in turn order were still open. It was Monumentality in each of the four runs.
- **The commemoration functions exist only in InGame.** GameCore's `Game.GetEras()` has only `GetCurrentEra` and `ChangePlayerEraScore`, so the moment of the choice within the activation could not be seen, and there is no setter.

What was tried:

- **Choosing for a non-local player.** `UI.RequestPlayerOperation(1, PlayerOperations.COMMEMORATE, ...)` during the human's turn, with the choice open, raised no error and did nothing, like a World Congress vote.
- **Switching the local player earlier.** A listener on `Events.PlayerTurnDeactivated(0)` that called `SetLocalPlayerAndObserver(1)` in GameCore (through `ExposedMembers`; the function is nil in InGame) ran before `PlayerTurnStarted(1)`, and the AI chose all the same. At that moment `Players[1]:IsTurnActive()` was already true in GameCore: the UI event arrives after the next player's turn has been activated.

Not tried: a switch on `LocalPlayerTurnEnd`. That event also fires for a request the engine takes back (see "A swallowed end-turn request is visible from InGame"), so it would need a GameCore check that the old turn is over and the new one not yet active, and it is probably too late as well. Making the agent local during the rollover was ruled out, as the human's turn would then start while the human is not local.

Live-verified through the tools after the command was removed, on the same save: `get_dedications` for Zulu said "1 dedication(s) not chosen yet" on the human's T41 and listed Monumentality with its bonus on Zulu's T41, and `choose_dedication` was refused as an unknown action. Not seen: the dedication blocker for an agent, whose hint says to force the end of the turn.

Learned about the turn events on the way:

- `GameEvents.OnPlayerTurnEnded`, which the Pirates scenario listens to, did not fire for any player in this game. `GameEvents.<any name>` returns a table, so that a name resolves does not mean the event exists.
- `Events.PlayerTurnDeactivated` fired once per real turn end and not for a request that was taken back.

### The engine drops a second notification of the same type

Found on 2026-12-11 in a two-agent game (Cree human P0, Maya P1, Rome P2), on T86, and from the game's files. The fix is not yet verified live.

- **What was seen.** Each agent sent the human a chat message and a trade proposal. The server log shows all four notifications sent within 2 seconds, on the human's own turn. The human saw one icon with no count and no paging arrows. A click opened Maya's chat message, the first one sent, and the icon was gone afterwards. In the game before, trade proposals never showed a notification and chat ones only sometimes: the chat loop always sent first.
- **The panel is not the cause.** `NotificationPanel.lua` keeps one icon per type name and adds further ids of that type to it (`AddNotificationEntry`). `RealizeStandardNotification` shows the count badge and the arrows when an icon holds two or more ids, for every type, and `ReleaseNotificationEntry` removes only the dismissed id. The Expansion files wrap `RegisterHandlers` and change none of this. So the panel received one id.
- **The engine treats same-type notifications as redundant.** The game's `DLC/BlackDeathScenario/Scripts/BlackDeathScenario_Support.lua` sets `notificationData.AlwaysUnique = true` with the comment "We are using the same notification type, but our contents are different, so tell the manager that there is no redundancy". All our notifications are `NOTIFICATION_USER_DEFINED_1` and were sent in the positional form, which has no such flag. Whether the engine drops the new one or replaces the old one is not visible in the files; the human saw the first.
- **`SendNotification` has a table form.** `NotificationManager.SendNotification(playerID, type, data)` with `data[ParameterTypes.MESSAGE]`, `data[ParameterTypes.SUMMARY]` and plain keys such as `AlwaysUnique`, `CanUserDismiss`, `AlwaysAutoActivate` and `ShowIcon` (`PiratesScenario_Shared_Script.lua`, `BlackDeathScenario_Support.lua`). Both scenario files are gameplay scripts; that `ParameterTypes` exists in the InGame state, where we send from, is not verified.
- **The fix.** `lua/user_notification.lua` defines `mcpSendUserNotification(pid, marker, summary)`, which sends the table form with `AlwaysUnique`. The deal, diplomacy and chat senders all use it (`_helpers.lua_user_notification`). If the table form raises, it sends the positional form, and the server logs a warning that the notification may be dropped. The reply lines end in `|unique` or `|positional`.
- **Icons.** The panel (`OnDefaultAddNotification`) uses `pNotification:GetIconName()` and falls back to `ICON_` plus the type name. The base game and the expansions define no icon for the user-defined types (only scenario packs do), and no form of `SendNotification` in the game's Lua passes an icon. When no icon is found the panel calls no `SetTexture` at all, and its item controls are pooled (`m_genericItemIM`), so ours showed whatever icon the reused control last had, often the previous native notification's (seen 2026-12-21). There is no "default" icon.
- **The icon fix.** `g_notificationHandlers` (one handler table per type, looked up on every add) and `GetNotificationEntry` are globals of the NotificationPanel state. `lua/notification_icon_hook.lua`, installed there by `install_all` ("Notification icons"), wraps `Add` for our types: it calls the original, then sets the icon on the entry's control. `_helpers.USER_NOTIFICATION_KINDS` maps each marker prefix to its type and icon: deals `USER_DEFINED_1` with `ICON_NOTIFICATION_DIPLOMACY_SESSION`, diplomacy `_2` with `ICON_NOTIFICATION_PLAYER_MET`, chat `_3` with `ICON_NOTIFICATION_CITYSTATE_QUEST_COMPLETED`. `mcpSendUserNotification` picks the type from the marker. The wrapper is harmless without the server, so Disconnect leaves it in place. Not yet verified live.
- **Types 1 to 9 are alike.** All nine `NOTIFICATION_USER_DEFINED_n` rows are `SeverityType="MID" ExpiresEndOfTurn="True" AutoNotify="False" GroupType="USER"` and have the same handlers in the panel. Each type name gets its own icon stack; the group does not merge them. We use one type per kind so each stack can have its own icon.
- **Second fallback**, suggested by the human: keep at most one notification outstanding and let the click handler send the next pending one.
- **To verify live:** that several notifications show as one icon with a count and arrows; that the click handler's `NotificationManager.Dismiss` of the clicked id leaves the others; which notification a click activates when several are stacked; and that no `positional` warning appears in the server log.

### Notifications to the human expire with the turn

Found on 2026-12-10/11 from the same games and the game's files. The T86 test above showed that this was not what hid the notifications there: they were sent on the human's turn and three of four were still missing. The change below was kept as a guard. Not yet verified live.

- **What was suspected.** Deal proposals from an agent never showed a notification, and chat notifications appeared only some of the time.
- **The notification type expires at the end of the turn.** The deal, diplomacy and chat notifications are all `NOTIFICATION_USER_DEFINED_1`, which `Base/Assets/Gameplay/Data/Notifications.xml` defines with `ExpiresEndOfTurn="True"`.
- **The loops sent them when the human got the slot**, which since the return-to-human listener is the start of the AI phase. A 5 s poll that landed in that phase sent the notification in the old turn. That it is then gone when the human's turn starts is inferred from the XML and from the symptom, not observed directly. In the server log of that game the notifications went out 4 seconds after the last agent's `end_turn`.
- **The fix.** The three loops ask `handoff.HumanTurnWatch`, which is true only while the human holds the slot, the turn is active and no agent has held the slot earlier in the same game turn. The last condition is for a World Congress session, where the engine re-activates the finished turn for the human.
- **Limits.** The watch only sees what the loops poll (every 5 s), so an agent turn shorter than that is missed, and a notification could then be sent during a congress session. A reload resets the watch.
- **Verified live on 2026-12-11 (T85 to T86, two agents):** `wait_for_turn` returned "Your turn" for P1 and then P2, the status read "the human (P0) is playing" on the human's turn, and a `get_full_game_state` sent alongside a `wait_for_turn` got the "sent alongside it" refusal. So the flag is true on an agent's turn and on the human's.
- **Not yet verified:** that `Players[human]:IsTurnActive()` is false in GameCore during the AI phase (it passed too quickly to poll). The one-agent case should have had the same fault since 2026-12-06.

So an "open the session now, let the managed target answer later" model cannot work. Diplomatic actions toward managed civs use the mailbox model instead:

1. The proposal is filed in Python at propose time, with no engine session.
2. The target records accept or reject on its own turn.
3. On accept, the server runs the completion recipe below while the target is the local player.

## Diplomacy sessions

Full background and implementation steps are in [DIPLO_EXECUTION_PLAN.md](DIPLO_EXECUTION_PLAN.md). The recipe was verified live on 2026-08-22 in both directions (human to agent and agent to human).

### What does not work

A proposer-side `RequestSession` + two `AddResponse(sid, me, POSITIVE)` + `CloseSession` never applies the effect. The engine silently ignores `AddResponse` on a Lua-created session. The old builder printed `OK:ACCEPTED` unconditionally, which was a false positive.

### Proposals to built-in AI civs

`build_send_diplo_action` routes the three response-able actions (friendship, delegation, embassy) to `build_send_diplo_proposal.lua`. It validates and then does only what the native UI button does: a bare `RequestSession`. The AI answers on later frames. Python polls the validity flip in `diplo_session.await_ai_answer` and tears down the session and leader screen.

Seen in a two-agent game on 2026-12-10:

- **A proposal to a civ that is not yet listed as met gets no answer.** An agent sent a delegation to Brazil on the turn its scout met it, with a guessed player id, and got `OK:NO_ANSWER` after the 8 s timeout. The same proposal a turn later, with Brazil listed under Known Civilizations, was accepted at once.
- **The adoption check is polled and must stay quiet.** It used to print an `MCP_TRACE` line per poll, which the server logged several times a second for as long as an attempt lasted. It now returns the view's state as an `ADOPT_STATE|` line, and the callers log one warning per attempt that ends without adoption (`parse_diplo_adoption`).

### Completion recipe for managed targets

`diplo_session.execute_agreement` runs this at accept time. The target must be the local player and it must be the target's turn.

1. Validate with `Players[from]:GetDiplomacy():IsDiplomaticActionValid(...)`. Cross-player reads work.
2. Bare-close any stale session for the pair.
3. `RequestSession(from, to, str)`. A non-local initiator is fine, but the session is an orphan that the UI ignores.
4. `SendAction(from, to, DiplomacyActionTypes.DECLARE_FRIEND | SET_DELEGATION | SET_EMBASSY, {})`.
5. From the DAV context, send `AddResponse(sid, to, POSITIVE)`. This does not complete the session. It makes the view adopt it: `ms_ActiveSessionID` is set and the native dialogue appears.
6. Poll `ms_ActiveSessionID` from the DAV context.
7. Send a second `AddResponse(sid, to, POSITIVE)` from the DAV context. The engine applies the effect. A human clicking Accept makes the same call.
8. Verify in a separate round-trip after about 0.5 s: the validity flip, or `HasDelegationAt`.
9. Bare `CloseSession`, wait, then dismiss the UI.

Details that matter:

- Orphan sessions never enter `HasQueuedSession`. No other response, session string or context advances them; all were tried.
- Closing and dismissing in the same frame leaves a stale `ms_ActiveSessionID` that swallows the next session's presentation.
- The shim's `__MCP_diplo_proposal_id` flag is armed after adoption polling, not before the first `AddResponse`. The shim consumes the flag on the first reported `AddResponse` involving a managed player, so arming it earlier makes our own nudge fire a spurious `MCPDIPLO_RESPONDED|POSITIVE`.
- For delegations, the 25 gold is charged to the proposer when the effect applies.
- On the raw engine path the executor keyword is `action`, not `action_name`. Mailbox routing reads `action_name`.
- The `_bail` and `_bail_lua` helpers do not close their own `if`. Every call site must append `end`. A Lua block-balance test guards this; it strips string literals per line before comment tails, because the `"---END---"` sentinel contains `--`.

### Dismissing the leader screen

Raw hide events from InGame (`SetHide`, `HideLeaderScreen`, `ShowIngameUI`) hide the DiplomacyActionView but skip its teardown. The UI froze completely when this was tried: the bulk-hide counter went negative, and the NaturalWonderPopup trick did not release it.

Only the DAV-context `Close()` global releases the input block. `handoff.build_dismiss_leader_screen_lua()` calls `pcall(Close)` first and must run in the DAV context. After a denouncement or a deal `diplo_session.close_leader_screen` waits for the screen to come up and dismisses it this way. All view dismissal goes through this path; do not add raw-hide calls.

### Showing free text on the leader screen without a session

Verified live on 2026-12-05 (Cree human as P0, Maya agent as P1, T85, the human's turn) with `run_lua` in the DAV and `ChatPanel` contexts. Used by `lua/leader_message.lua`, `lua/chat_notification.lua`, the respond listener in `lua/chat_shim.lua` and the chat notification handlers in `server.py`, to show an agent's chat message on the leader screen.

The recipe, all in one DAV-context script:

1. `OnOpenDiplomacyActionView(agent)` opens the view in overview mode, as a click on the leader's portrait does.
2. `SelectPlayer(agent, 1)` switches to the conversation layout (1 is the file-local `CONVERSATION_MODE`). The overview container is hidden and the speech bubble and option list are shown.
3. Set the global `ms_OtherLeaderName` to the agent's leader type name. Only a real session sets it, and it was nil before the probe.
4. Call the game's own `ApplyStatement(handler, typeName, subTypeName, toPlayer, kStatement)` with a handler table of our own:
   - `ExtractStatement` returns `{ Selections = { {Key=..., Text=...}, ... }, LeaderAnimation = ... }` with no `StatementText`;
   - `RemoveInvalidSelections` does nothing;
   - `OnSelectionButtonClicked(key)` is our click callback.
   - `kStatement` needs `FromPlayer`, `FromPlayerMood` and `Initiator`.
5. `Controls.LeaderResponseText:SetText(text)` and `Controls.LeaderReasonText:SetText("")`.

Observed:

- The native button instances were built from our selections with plain text labels ("Respond", "Ignore"), and the header read "LADY SIX SKY SAYS:".
- The bubble sized itself to the text: 146 px high for about 160 characters. It is 650 px wide and does not scroll.
- No session existed at any point (`ms_ActiveSessionID` stayed nil), so the built-in AI had nothing to answer.
- **The view is still hidden when the script returns.** `ContextPtr:IsHidden()` was true at the end of the script and false on the next round-trip, after the leader had loaded.
- A click called our callback, and `pcall(Close)` from inside it closed the view cleanly: the context was hidden, `ms_SelectedPlayerID` was back to -1 and the human could select units again.
- The leader animation name passed was `NEUTRAL_IDLE` (from `DiplomacySupport_GetPlayerMood`, as `OnLeaderLoaded` does). The human had leader animations turned off, so the animation itself is not observed.

For the reply, in the `ChatPanel` context: `Controls.ChatEntry:SetText("Lady Six Sky: ")` followed by `Controls.ChatEntry:TakeFocus()` left the text in the box and `HasFocus()` true. `Controls.ChatEntry:GetText()` returns no value, not nil, when the box is empty, so wrap it in parentheses before `tostring`.

A custom LuaEvent crosses contexts: a listener added in `ChatPanel` with `LuaEvents.MCPProbe_ChatRespond.Add(fn)` received the argument of `LuaEvents.MCPProbe_ChatRespond(1)` fired from the DAV context.

The chat box also takes focus in the same frame as the view closes: a script that called `Close()` and fired the event in one go left `HasFocus()` true and the prefix in the box.

Run through the server on the same game (T85 to T86): the agent sent two messages with `send_message`, the human got one notification at the start of their turn, and the click opened the leader screen with both messages in one bubble, separated by a blank line, and both buttons. In the bubble a `%` shows as written and the `[NEWLINE]` tag breaks the line. In the chat panel a raw line break showed as a missing-character box, so `build_send_chat_message_lua` now replaces it with `[NEWLINE]`; that tag is not yet seen in the chat panel.

How the server uses this: a message from an agent to the human is pushed to the chat panel at once and marked as not yet shown. During the human's own turn (see "Notifications to the human expire with the turn"), `_chat_notify_loop` sends one `NOTIFICATION_USER_DEFINED_1` per sending civ, with the hidden marker `MCPCHAT:<player id>`. The click handler prints `MCPCHAT_CLICK|...`, and `_handle_chat_notification_click` opens the screen with all unshown messages of that civ, capped at 600 characters. A notification is sent once per message; if the screen cannot be opened the messages become due for a new one.

A message of about 880 characters was cut at 600 with "... (continued in chat)" and the bubble stayed clear of the buttons. The "Ignore" button closed the view and left the chat box alone.

**Leader animations.** The names come from the `LeaderAnimations` table (`Base/Assets/Gameplay/Data/LeaderAnimations.xml`): a mood (`HAPPY`, `NEUTRAL`, `UNHAPPY`) joined to `IDLE`, `POSITIVE` or `NEGATIVE`, plus transitions and voiced sequences. Verified with leader animations on (2026-12-05, T88): with `LeaderAnimation = "UNHAPPY_NEGATIVE"` in our handler, Lady Six Sky played the displeased gesture to its end and then settled into the neutral idle, and `Events.LeaderAnimationComplete` reported `UNHAPPY_NEGATIVE` once. The engine's mood for her was neutral: when the leader has loaded, `OnLeaderLoaded` queues the idle pose of the engine's mood (it does so whenever no session is active), which replaces the rest of our sequence but not the gesture already playing. So the pose after a gesture follows the engine's mood, not the chosen one.

`send_message` takes an optional `animation` from those nine names (`LEADER_ANIMATIONS` in `lua/leader_message.py`). The voiced sequences (`KUDOS`, `WARNING`, `ENRAGED`, `FIRST_MEET`, `DEFEAT`, the two war declarations) are refused: `OnLeaderAnimationComplete` starts a fade for them that toggles the view into its cinema layout, which hides the bubble and the buttons. That was read from the code, not tried.

Not yet verified: opening while another popup is up, and the other eight animations.

### The trade screen when the human proposes to a managed civ

Read from the game's `DLC/Expansion2/UI/Replacements/DiplomacyDealView.lua` and verified live on 2026-12-05 (Cree human, Maya agent) with a probe layer over the deal shim. Used by `lua/deal_shim.lua`.

- **The screen does not close by itself.** The shim intercepts the human's `SendWorkingDeal(PROPOSED)` and files it to the mailbox. The native screen only leaves when the other side answers, which never happens, so it stayed up until Escape.
- **`OnResumeGame()` is the clean exit.** It is a global of the `DiplomacyDealView` state: it closes the open session and starts the exit animation, whose end callback calls `OnContinue()` (which hides the context). Escape ends up doing the same through `OnRefuseDeal`. Called from inside the intercepted `SendWorkingDeal`, it closed the trade screen and left the human on the leader's overview, with the UI responsive.
- **`UpdateDealStatus`, `OnContinue`, `SetDefaultLeaderDialogText` and `ResizeDealAndButtons` are globals called by name**, so they can be wrapped or called from the shim. `ResizeDealAndButtons` must be called again after a label is changed, since the game sizes the buttons inside `UpdateDealStatus`.
- **Labels.** While the human composes a deal the shim shows "Propose" (only when the outgoing working deal has items and `pDeal:Validate() == DealValidationResult.VALID`) and "Never mind". The game's own text for `LOC_DIPLOMACY_DEAL_EXIT_DEAL` is also "Never mind". While the human reviews a mailbox proposal (`__MCP_deal_proposal_id` set) the labels stay "Accept" and "Refuse".
- **The outgoing working deal was empty** when the human opened the trade screen again after a proposal, although `OnShow` does not clear it for a deal the local player starts. What clears it was not looked into.
- **The review flag must be cleared on close.** `__MCP_deal_proposal_id` used to stay set when the human refused or escaped out of a reviewed proposal, so the next deal they composed would have been sent as an acceptance of the old one. The shim now wraps `OnContinue` and clears the flag there. This was found by reading the code; the stale flag itself was not reproduced.

Run with the shim itself on the same day (T86 to T88): composing, proposing and "Never mind" behaved as with the probe layer. After the human accepted an agent's proposal, the game moved from the trade screen to the leader screen with the leader's reply line by itself, and the gold arrived. After the human refused a second proposal, a deal they then composed showed "Propose" and was filed as a new proposal, so the review flag had been cleared.

**Answers to a proposal.** The same run showed that the mailbox never learned the human's answer: both of the agent's proposals still read "awaiting response". The shim now prints `MCPDEAL_RESPONDED|<proposal id>|ACCEPTED` when the human's accept is sent, and `...|REJECTED` from the `OnContinue` wrapper when a review closes without one (the Refuse button, Escape and a forced close at the end of the turn all end there). `DealMailbox.accept` and `reject` keep the outcome until the proposer has read it: an agent gets a "TRADE PROPOSALS ANSWERED" block from `wait_for_turn`, the human a chat line at the start of their slot. Not yet run live.

### AI-initiated diplomacy toward an agent

`end_turn._auto_clear_diplomacy` resolves it automatically (policy since 2026-08-25):

1. Pending deals are rejected with `SendWorkingDeal` first. A deal is a session, and a bare `CloseSession` leaves its offers in limbo.
2. Remaining sessions are closed silently.
3. Nothing is reported from here. A war declaration or denouncement reaches the agent as the game's own notification (since 2026-12-18; before, a diplomatic-state watch here reported them in the turn report).

The agent-facing `get_diplomacy_sessions`, `diplomacy_respond` and `respond_to_deal` tools were removed. The methods are internal.

The same clean-up runs at the end of a command batch and, since 2026-12-25, at the start of a turn in `wait_for_turn` (`end_turn.clear_diplomacy`).

### The agent's own built-in AI opens a leader screen at its turn start

Seen live on 2026-12-25 (Russia human P0, Sumeria P1, T51 to T52), from `Lua.log` and `run_lua` in the DAV context. The human's UI was stuck on a leader screen that said "PETER SAYS:" with no text, no options and no red cross.

- **The cause.** As the human's turn ended and P1's began, the engine opened a session from P1 to P0 with the statement `DIPLOMATIC_KUDO`. None of our commands ran in between, so it came from P1's built-in AI, which also chooses the dedication around that moment. What prompted the kudo is not known; the two had declared friendship on that turn.
- **Why it was empty.** P1 was already the local player, so the view showed the session from the sender's side. `DiplomacyStatements_KudosAndWarnings.xml` has kudos and warnings for `Initiator` AI only ("Human players may never initiate a kudo or warning"), so there was no text and no exit option. The red cross (`CloseButton`) is inside `OverviewContainer`, which is hidden in a conversation.
- **Why it stayed.** `dismiss_popup`, and so `settle_ui`, only reports a visible `DiplomacyActionView`. The clean-up ran after a command batch and in `end_turn`, so the screen stayed until the agent's first batch.
- **The clean-up closes it.** One command batch closed the session and then the view, and the bulk-hide counter was back at 0.
- **Not explained:** the human saw Gilgamesh's (P1's) portrait, while `ms_SelectedPlayerID` was 0 (Peter).

**The fix.** `wait_for_turn` runs `clear_diplomacy` once the turn has started, before `settle_ui`. The screen can still show for a few seconds: the turn start is polled every 3 seconds, and the view is closed half a second after its session.

**Verified live** the same day at T53, in the middle of P1's turn: `DiplomacyManager.RequestSession(1, 0, "DIPLOMATIC_KUDO")` from InGame, with P1 local, gave the same empty "PETER SAYS:" screen, and `wait_for_turn` alone closed the session and the view, with the bulk-hide counter back at 0. Not yet seen: the fix on a kudo that the AI sends at a real turn change.

### City-states take player operations, not sessions

Read from the game's `CityStates.lua` and `DeclareWarPopup.lua` and verified live at T42 on 2026-12-02 (Sumeria, suzerain of Nalanda).

`DeclareWarPopup.DeclareWar` only opens a session when the target's `GetCivilizationLevelTypeID()` is `CIVILIZATION_LEVEL_FULL_CIV`. For a city-state the game sends a player operation instead, and so do we (`city_state_op.lua`):

| Action | Operation | Parameters | Gate |
|---|---|---|---|
| Levy military | `PlayerOperations.LEVY_MILITARY` | `PARAM_PLAYER_ONE` = city-state | `Players[me]:GetInfluence():CanLevyMilitary(cs)` |
| Declare war | `PlayerOperations.DIPLOMACY_DECLARE_WAR` | `PARAM_PLAYER_ONE` = us, `PARAM_PLAYER_TWO` = city-state | `GetDiplomacy():CanDeclareWarOn(cs)` |
| Make peace | `PlayerOperations.DIPLOMACY_MAKE_PEACE` | same two | `IsAtWarWith(cs)` and `CanMakePeaceWith(cs)` |

Observed:

- **Levy.** Cost came from `GetInfluence():GetLevyMilitaryCost(cs)` (45 gold) and was charged. The city-state's `GetInfluence():GetLevyTurnCounter()` went from -1 to 0, with `GetLevyTurnLimit()` 15. Its four military units became ours with new unit ids and 0 moves; its trader stayed. A levied unit keeps `GetOriginalOwner()` = the city-state, which is how `units.lua` marks it.
- **War.** `IsAtWarWith` turned true, no session was opened, and relations with the major civs did not change. Our envoys at the city-state dropped from 3 to 0.
- **Peace.** Not yet verified: right after the declaration `CanMakePeaceWith` is false, and `propose_peace` reports that as `CANNOT_MAKE_PEACE`.
- **Through the commands.** `levy_military` and `send_diplomatic_action` with `DECLARE_SURPRISE_WAR` were then run through `execute_commands` on a reloaded save and gave the same results, with the City-States and Units sections showing the levy and the war.
- **`CanMakePeaceWith` is true while at peace**, so it only means something together with `IsAtWarWith`.
- **`CanDeclareWarOn` is true for a city-state we are suzerain of.**
- **Player 62 (free cities) is a non-major that is not a city-state.** It reports as already at war with us. The city-state code excludes ids 62 and 63.

**Suzerain bonus text.** The game's `CityStates.lua` (`GetSuzerainBonusText`) takes the city-state's leader type from `PlayerConfigurations[cs]:GetLeaderTypeName()`, walks `GameInfo.LeaderTraits` for that leader and shows `GameInfo.Traits[traitType].Description`. The city-states query in `governance.py` does the same. Verified live at T42 on 2026-12-02: Cardiff gave "Cities receive +2 Power for every Harbor building." and Nalanda its Mahavihara text.

Other civs' envoys come from `Players[cs]:GetInfluence():GetTokensReceived(pid)` for each id in `PlayerManager.GetAliveMajorIDs()`, as in the same UI file (seen live: Cardiff had Russia 3 and Inca 3).

**Quests.** Read from the game's files and seen live at T33 on 2026-12-23 (Zulu), through `get_full_game_state`: Vatican City listed "Train a Heavy Chariot military unit." with a reward of 1 Envoy. Other quest types, and a city-state with several quests, are not yet seen. `CityStates.lua` (`GetQuests`) walks `GameInfo.Quests` and, where `Game.GetQuestsManager():HasActiveQuestFromPlayer(me, cs, quest.Index)` is true, takes `GetActiveQuestName`, `GetActiveQuestDescription` and `GetActiveQuestReward` with the same arguments. `city_states.lua` does the same and shows description and reward. The texts are used without `Locale.Lookup`, as the UI does. The trade route queries in `economy.py` make the same `HasActiveQuestFromPlayer` call for `QUEST_SEND_TRADE_ROUTE` as the game's `TradeRouteChooser.lua`, but a failing call there is swallowed by a `pcall` and reads as "no quest".

The typed wars (formal, holy, ...) exist only as session strings, and the operation carries no war type, so wars on major civs stay on the session path. `Players[a]:GetDiplomacy():DeclareWarOn(b, warType, true)` is used by scenario scripts in the simulation context; it was not tried, since it likely bypasses the rule checks.

### Governors in city-states and foreign capitals

Read from the game's `GovernorAssignmentChooser.lua`, `GovernorSupport.lua` and governor data (Expansion2) on 2026-12-24. Used by `assign_governor.lua`. What was verified live is listed at the end of the section.

- **One operation for every target.** `PlayerOperations.ASSIGN_GOVERNOR` takes `PARAM_GOVERNOR_TYPE` (the `GameInfo.Governors` index), `PARAM_CITY_DEST` (city id) and `PARAM_PLAYER_ONE`, which is the *owner of the city*, not the player who gives the order. City ids repeat across players, so the owner is needed to tell them apart.
- **Who can go abroad.** `governor:IsGovernCityState()` and `governor:CanAssignToMajorCiv()`, from the columns `Governors.AssignCityState` (Amani and Ibrahim) and `Governors_XP2.AssignToMajor` (Ibrahim).
- **Which cities are offered.** The cities of living city-states we have met whose `GetInfluence():CanReceiveInfluence()` is true, and the capital of each major civ we have met.
- **Refusal reasons.** `Players[me]:GetGovernors():CanAssignGovernor(governorHash, city, true)` returns `canAssign, results` with `results[PlayerOperationResults.FAILURE_REASONS]`. The native screen calls it for foreign cities only, so we do the same and rely on the read afterwards for our own cities.
- **Turns until established** are `GetTurnsToEstablish() - GetTurnsOnSite()`: the first is the full time.

Live-verified at T57 to T58 on 2026-12-24 (Cree P2), through `execute_commands` and `get_available_governors`:

- **City-state.** Amani was appointed and sent to Cahokia in one batch: "Amani to Cahokia (city-state), 5 turn(s) to establish", and the Governors list showed her there.
- **Moving.** On the same turn she was moved to an own city without a governor and back to Cahokia. The game raised "Governor Amani moved to ..." for both moves.
- **Countdown.** The Governors list showed 5 turns on T57 and 4 on T58.
- **Refusals.** `NOT_APPOINTED`, `BAD_TARGET`, `NOT_FOR_CITY_STATES`, `NOT_FOR_MAJOR_CIVS`, `NOT_A_CITY_STATE`, `NOT_A_MAJOR_CIV`, `NOT_MET`, `OWN_PLAYER`, `NOT_A_CIV`, `CITY_NOT_FOUND`, `ALREADY_THERE` and `GOVERNOR_NOT_FOUND` were each seen for the case they name.
- **Replacing.** Amani was sent to the city where Pingala was established, then Magnus to the same city. The command named the replaced governor each time, and the Governors list showed both of them as "Unassigned". For Pingala the game raised "Governor Idle - Pingala is available for assignment."
- Not yet seen: Ibrahim in a foreign capital, a refusal from `CanAssignGovernor` with the game's reasons, and a neutralized governor.

### Deal item durations

Read from the game's `DiplomacyDealView.lua` on 2026-11-28. Not live-verified.

- Gold per turn and luxury resources: the native trade screen passes a literal 30 to `SetDuration` at every game speed. We do the same with `MULTI_TURN_DEAL_DURATION` in `civ_mcp/lua/diplomacy.py`.
- Strategic resources (Gathering Storm): `DiplomacyDealView_Expansion2.lua` (`OnClickAvailableResource`) checks `GameInfo.Resource_Consumption[type].Accumulate`. An accumulating resource is a lump sum: `SetDuration(0)` and an amount from the stockpile. Anything else is amount 1 for 30 turns. After adding, the screen calls `pDealItem:IsValid()` and removes an invalid item. `DealManager.GetPossibleDealItems(giver, receiver, DealItemTypes.RESOURCES, deal)` lists entries with `ForType` (resource index), `MaxAmount` (what the giver can give) and `IsValid` (false when the receiver has no room under its cap). `propose_trade` follows this: `trade_items_check.lua` reads the kind and stock before the proposal is filed, and agents write `RESOURCE_IRON:20` for strategic and bare `RESOURCE_DIAMONDS` for luxuries. Live-verified T85 on 2026-12-20: `GetPossibleDealItems` works with `nil` for the deal.
- Deal validity: the native screen shows Accept only when `pDeal:Validate() == DealValidationResult.VALID` (`DiplomacyDealView.lua`, `UpdateDealStatus`). Our forced Accept button and the forced-deal primitive skip that screen, and an invalid deal then just does not happen, with no error (live T85: a mailbox deal whose Diamonds the proposer had traded away in the meantime). `mcpDealProblems` (`deal_helpers.lua`) runs that check, naming the items that fail `item:IsValid()`, before the deal is injected for the human, executed for an agent, or proposed to an AI. An invalid mailbox proposal is cancelled with the reason (`DealMailbox.invalidate`).
- Agreements (open borders, peace, alliance, joint war): the native screen takes `entry.Duration` from `DealManager.GetPossibleDealItems(fromPlayer, toPlayer, DealItemTypes.AGREEMENTS, deal)`, matching on `entry.SubType`, before it adds the item. Our `mcpAgreementDuration` helper (`deal_agreement_duration.lua`) does the same and prints a `WARN:DEAL_DURATION|` line when no entry matches. The duration is then left unset.
- Game speed: `GameSpeeds.xml` has a `GameSpeed_Durations` table mapping standard-speed turns to scaled turns, for example 30 to 20. No Lua file in the game install reads it, so any scaling happens inside the engine.

Open questions, to check in a game at a non-standard speed: whether `entry.Duration` is already scaled, what `GetDuration()` returns after `SetDuration(30)`, and how long an enacted deal really lasts.

### How an AI answers a proposed deal

Verified live at T85 on 2026-12-20 (Maya P1 proposing to Brazil P3, AI) with `run_lua` in InGame. Used by `lua/propose_deal.lua` and `lua/deal_answer.lua`.

- `SendWorkingDeal(PROPOSED, me, target)` after `RequestSession(me, target, "MAKE_DEAL")` returns before the AI's answer is visible. Read in the same script, the INCOMING working deal still holds the reply to the *previous* proposal to that player.
- The answer arrives on a later frame as `Events.DiplomacyStatement(from, to, kVariants)` with statement type `MAKE_DEAL`. `kVariants.DealAction` is the answer (a `DealProposalAction`); `RespondingToDealAction` was `PROPOSED`. The INCOMING deal is replaced with the AI's reply at the same time. `Events.DiplomacyIncomingDeal` did not fire for an AI answer.
- Observed answers: "3 Horses for Diamonds" got subtype `AI_REFUSE_DEAL`, action REJECTED, and INCOMING was our deal unchanged. "Diamonds for 3 gold/turn" got subtype `POSITIVE`, action ADJUSTED, and INCOMING held the AI's terms (Diamonds + Open Borders for 8 gold + 7 gold/turn).
- **An AI answers ADJUSTED, not ACCEPTED, to a deal it agrees to as is.** Proposing the AI's own counter-offer back got ADJUSTED with an item-for-item identical INCOMING deal. The native screen then shows Accept, and the human's click sends `SendWorkingDeal(ACCEPTED)`. So `deal_answer.lua` enacts an ADJUSTED reply whose terms (`mcpDealSignature`: giver, type, subtype, value, amount, duration, in any order) equal what was sent, and reports any other ADJUSTED reply as a counter-offer.
- INCOMING survives the session closing. The old `build_propose_trade` read it in the same frame as the send and accepted it whenever it had items, so it enacted Brazil's counter-offer to the previous proposal (Diamonds for 3 gold/turn) as the answer to the Horses proposal.
- `DealProposalAction` values: ACCEPTED=1, REJECTED=2, ADJUSTED=3, PROPOSED=4, DEMANDED=5, EQUALIZE=6, INSPECT=7, CLOSED=8, PENDING=9, EQUALIZE_FAILED=10, REJECTED_PERMANENT=12.
- Peace and alliances go through the same flow, as deals with trade items. Peace follows the native screen (`DiplomacyActionView.lua`, `CHOICE_MAKE_PEACE`): a `MAKE_DEAL` session whose deal holds a locked `MAKE_PEACE` agreement from the proposer, with `deal:Validate()` putting peace on both sides. The earlier `propose_peace` opened a `MAKE_PEACE` session with an empty deal and could carry no trade items. Live T95 (Maya and Rome at war): the AI answered ACCEPTED with an **empty** INCOMING reply to a peace deal it took as proposed, and peace was made; `deal_answer.lua` then reports the sent deal (OUTGOING) as the terms. A peace deal with trade items got a counter-offer (ADJUSTED, reply holding `MAKE_PEACE` from both sides plus the AI's terms), and proposing those terms back was accepted and enacted.
- Alliances (live T126, Rome proposing a Research alliance to Maya, both AI-answered): the counter-offer flow works as for trades. The alliance requires Civil Service for both sides (`DiplomaticActions.xml`, `DIPLOACTION_ALLIANCE` `InitiatorPrereqCivic`/`TargetPrereqCivic`), not Diplomatic Service. **The alliance shows on a later frame than the accept**: read in the same script, `GetDiplomaticStateIndex` was still 1 (declared friends), so `form_alliance` polls `build_alliance_check` on later round trips. Peace is checked the same way (`build_check_war_state`, one later round trip).
- `DiplomacyManager.CloseSession` takes effect on a later frame: `FindOpenSessionID` still returned the session in the same script, and returned no value at all (not nil-safe for `tostring`) once it was closed.

### Tradeable items: cities, great works, captives, agreement options

Probed live at T125 on 2026-12-21 (Maya P1 at war with Cree P0, which holds Uxmal, founded by Maya; Rome P2 and Brazil P3 at peace) with `run_lua` in InGame. Used by `trade_items_check.lua`, `trade_options.lua` and `lua_add_deal_item`.

- `DealManager.GetPossibleDealItems(giver, receiver, itemType, deal)` lists every tradeable item per type, as the native screen offers them (`DiplomacyDealView.lua`, `PopulateAvailable*`). Entry fields: `ForType`, `ForTypeName`, `SubType`, `MaxAmount`, `Duration`, `IsValid`, `ValidationResult`, `AiDesirability`, and for great works `ForTypeDescriptionID`. The 5-argument form `GetPossibleDealItems(giver, receiver, AGREEMENTS, subType, deal)` lists an agreement's options (`ForType` = value, `ForTypeDisplayName`, `Parameters.WarType` for war agreements). Passing `nil` for the deal gave the same lists as a scratch peace deal.
- `DealItemTypes`: GOLD, RESOURCES, AGREEMENTS, FAVOR, CITIES, GREATWORK, CAPTIVE, plus UNITS and TECHNOLOGY, which no native screen uses (always empty here). `DealAgreementTypes`: OPEN_BORDERS, JOINT_WAR, THIRD_PARTY_WAR, RESEARCH_AGREEMENT, ALLIANCE, MAKE_PEACE. There is no `CitySubTypes` enum in InGame.
- **City IDs are per owner and collide across players**: 65536 was both Maya's and Cree's capital. A city entry's `ForType` is the city's ID in its *current owner's* list.
- **City subtypes**: 2 = the giver's own city (named "X, return." when the receiver is its original owner); 1 = "X, cede.": the giver formally cedes a city the *receiver* currently holds (occupies). So the owner of a subtype-1 city is the receiver. Capitals are never listed. Cities are tradeable at peace too, not only in peace deals.
- Native city add (`OnClickAvailableCity`): `deal:AddItemOfType(CITIES, giver, receiver, subType, cityID)`, then `SetSubType`/`SetValueType`. The 2-argument form our builders used before set only the value. Great work (`OnClickAvailableGreatWork`): `SetSubType(entry.ForTypeDescriptionID)` (the great work type) and `SetValueType(entry.ForType)` (its index). Captive (`OnClickAvailableBasic`): `SetValueType` only. Option agreements (`OnSelectAgreementOption`): `SetValueType(option ForType)` and, for wars, `SetParameterValue("WarType", option.Parameters.WarType)`.
- **`deal:Validate()` on a peace deal adds "Maya cedes Uxmal" by itself** (unlocked). In the native screen removing the cede item adds the return item, and the other way round (observed by the human): a peace deal always settles an occupied city one way. Our deals call `Validate()` (`mcpDealProblems`), so this default applies to them; INSTRUCTIONS.md tells agents to request the return item to get such a city back.
- At war only `MAKE_PEACE` is offered as an agreement (duration 10). At peace Rome and Brazil offered `THIRD_PARTY_WAR` against Cree (option `ForType` 0 = Cree's player ID, WarType 1941490022); top-level entry `IsValid=false` with `ValidationResult` MISSING_DEPENDENCY until an option is chosen.
- Great works, live T89 on 2026-12-27 (Cree P2 and Kongo P4, AI): a great work was bought with `propose_trade` and sold back; `get_trade_options` showed it change sides after the first trade.
- **A joint war that is not on offer leaves an empty deal, which the AI "accepts"** (same session): `JOINT_WAR` was not in Brazil's trade options, and `propose_trade` with only `joint_war_target` (0 and 3) reported ACCEPTED with nothing on either side: the engine drops the item without an error and `Validate()` calls the empty deal VALID. So a joint war is resolved by `trade_items_check.lua` like the other agreements, for both sides, and `mcpDealProblems` refuses an empty deal.
- `GetPossibleDealItems` also lists items for a city-state (same session, Ayutthaya), which cannot trade, so `trade_options.lua` and `build_propose_trade` check `IsMajor()`. These refusals and the joint war and empty deal ones were live-verified at T90. A joint war that is on offer has not been tested live.
- Not yet verified live: captives and research agreements (none existed or were offered), and whether a research agreement is mirrored to the other side by `Validate()` as peace is.

### Whether a deal item has a value

Probed live at T104 on 2026-12-30 (Sweden P0, human, and America P3) with `run_lua` in InGame, and read from `DLC/Expansion2/UI/Replacements/DiplomacyDealView.lua`.

- **An alliance's value is the signed hash of its type** (`DB.MakeHash("ALLIANCE_...")`, as `DiplomacyActionView_Expansion1.lua` sets it): Research -768844443, Military -945164097, Religious -686676514, Cultural 1086560305, Economic 1591607776. `GameInfo.Alliances[...]` finds the row by hash or by index, and `SetValueType` takes either.
- **Do not test the sign of a value.** `lua_add_deal_item` used `value >= 0` until 2026-12-30, so a Military alliance the human proposed was rebuilt without its type when the agent accepted it. `Validate()` then dropped both items and still returned VALID, and the agent was told that the deal is empty.
- **The native screen tests the name**: `pDealItem:GetValueTypeNameID() ~= nil` (`SetValueText`, and the alliance tooltip). It was right for every agreement tried: alliances, both wars and a research agreement with and without a value, open borders and peace. Gold and favor have a name although they have no value, so the test is for agreements only. `mcpDealItemValue` (`deal_helpers.lua`) does it for us and returns nil when there is none. The deal shim then leaves `value=` out, and Python stores None.
- **Live-verified after the fix** at T104 on 2026-12-30: the human (Sweden) proposed a Military alliance on the native screen, the shim sent `value=-945164097` for both sides, the mailbox showed `ALLIANCE_MILITARY`, and `respond_to_trade` executed 2 items. The state then read "military alliance (25 turns left)". The other alliance types were not tried this way.
- **Accepting an alliance prints two `WARN:DEAL_DURATION|` lines**: `GetPossibleDealItems` lists no top-level `ALLIANCE` entry, so the duration is left unset, as on the native screen. The engine sets it: the alliance had a turn count all the same.
- For a war target, a player ID, the native screen tests `GetValueType() >= 0`.
- There is no function on the deal item for "has a value". `HasPossibleValues()` tells whether the kind of item takes one. `GetValueType()` returned -1 for every unset item tried, but the game's deal screen never tests for that.
- **Probable crash**: the game crashed (access violation) in a probe that, by the last line in `Lua.log`, was about to add a `GREATWORK` item without a subtype and value and read its name. Not confirmed. The native screen always sets both first; do the same.

### Reading enacted deals and agreement expiry

Verified from InGame at T85 on 2026-11-30. Used by the "Agreements" and "Deals" lines in `diplomacy.lua`.

- `DealManager.GetPlayerDeals(me, other)` returns the enacted deals, as the native Reports > Deals tab uses (`Base/Assets/UI/Screens/ReportScreen.lua`). Iterate with `deal:Items()`. Turns left is `item:GetDuration() - (Game.GetCurrentGameTurn() - item:GetEnactedTurn())`.
- The native tab only lists gold and resources, but the same deals also hold agreement items. An open borders deal is two `DealItemTypes.AGREEMENTS` items with subtype `DealAgreementTypes.OPEN_BORDERS`, one per direction, duration 30.
- For resources, `GetValueType()` is the `GameInfo.Resources` index.
- Declared friendship: `GetDeclaredFriendshipTurn(other)` is the turn it was declared (-1 when none). The native tooltip shows `friendshipTurn + Game.GetGameDiplomacy():GetDenounceTimeLimit() - currentTurn`; the limit was 30. Denouncement uses the same limit plus a player-order adjustment (see `DiplomacyActionView_AllianceRow.lua`). Alliances use `GetAllianceTurnsUntilExpiration(other)`.

Open question: whether `GetPlayerDeals` keeps returning deals after they expire. `diplomacy.lua` hides items with no turns left.

### Grievances and the grievance log

Read from the game's `DiplomacyActionView_WorldCongressTab.lua` (the grievances tab of the leader screen) and probed in InGame at T125 on 2026-12-17 (Maya P1 and Cree P0). Used by the "Grievances" and "Grievance log" lines in `diplomacy.lua`.

- `Game.GetGameDiplomacy():GetGrievanceLogEntries(other, me)` returns the log as a list of `{Turn, Description, Amount, Initiator, Target}`. `Description` is finished text ("War Declared between us", "City Occupied: Uxmal").
- **The list starts at index 0** (see "Lists from the engine can start at index 0"). Until 2026-12-29 `diplomacy.lua` tested it with `#entries > 0`, so a log with a single entry was not shown. Live-verified after the fix at T87: Maya's log with Cree showed its one entry, "T86 +150 War Declared between us [perpetrator: Cree]".
- **Both sides of a pair get the same entries**, and `Amount` is always positive. `Initiator` is the perpetrator: the native tab paints the amount red when `Initiator` is the local player. Maya and Cree both saw "War Declared between us" T89 with `Initiator` 0 (Cree), and "Denounced" T125 with `Initiator` 1 (Maya).
- **`Players[me]:GetDiplomacy():GetGrievancesAgainst(other)` has a sign**: +268 from Maya's side (Maya holds them against Cree), -268 from Cree's.
- **`GetGrievanceChangePerTurn(other, me)` does not follow that sign.** It was -7 for both sides, so it is the change of the total's size (decay toward 0). `diplomacy.lua` multiplies it by the sign of the total. `GetGrievanceChangeTooltip(other, me)` lists the reasons ("-8 from per turn decay in the Medieval Era", "1 for occupying one of the opponent's cities"); not shown for now.
- The log amounts are as when the event happened. They summed to 275 against a total of 268, so the total has decay applied and the items do not add up to it.

The state shows the total and the log from our side: + held by us against them, - by them against us; a log item is + when they were the perpetrator and - when we were. It is shown for managed civs too.

Live-verified at T127 on 2026-12-17 through `get_full_game_state` (Maya P1): the Cree block read "Grievances: +261 held by us against them, -7/turn" with the four log entries signed as above, and Rome and Brazil (no grievances, empty log) had no grievance lines. Not yet seen through the tool: the view from the side with a negative total.

### Gossip about other civs

Read from the game's `ReportScreen.lua` and `DiplomacyActionView.lua`, and probed in InGame at T85 to T86 on 2026-12-29 (Cree P0 human, Maya P1). Used by `gossip.lua`, the Gossip section of `get_full_game_state`.

- `Game.GetGossipManager():GetRecentVisibleGossipStrings(earliestTurn, viewer, about)` returns a list of `{text, turn, GameInfo.Gossips index, player it is about}`, starting at index 0 (see "Lists from the engine can start at index 0"). The text is already localized. The report asks for every major civ we have met, also defeated ones. It is the manager's only method, and GameCore has no `GetGossipManager`.
- **The turn argument is the earliest turn wanted, and that turn is included.**
- **A turn's gossip is only given out once the turn is over.** Cree declared war on Rome on T85, before Maya's turn. Maya's state on T85 showed the war but no gossip of it; on T86 it was there. On T86 Cree declared war on Maya, and no viewer had an entry newer than T85 for any turn argument. The human saw the same in the native screen.
- **It does not depend on who is the local player.** Maya, Rome and Brazil all had the T85 declaration, which was made while Cree was local.
- So on turn T everything from T-1 is new, and `gossip.lua` asks for `current - 1`. An event earlier in the same round reaches an agent one turn late, and an agent that does not read the state on a turn misses that turn's gossip.
- Live-verified at T87 the same day (Maya P1), through `get_full_game_state`: the section listed Cree's T86 declaration of war on Maya and nothing from T84 or T85. Not yet seen: the line for a turn without gossip.

## Ending the turn

Findings from a full bisection at T85 of a handoff game (2026-09-09, across several reloads).

- **`ACTION_ENDTURN` behaves like the native End Turn button.** The engine first processes queued unit moves (multi-turn goto orders). If a queued move completes or fails with movement points left, the engine aborts the end-turn to ask for new orders. The request is consumed with no error, the turn does not advance, and the arriving units show as needing orders. A second `ACTION_ENDTURN` succeeds, because the first one consumed the queued orders.
- **A forced `ACTION_ENDTURN` goes through despite blockers.** A unit with moves left but no queued orders does not stop it, and neither do the `ENDTURN_BLOCKING_UNITS`, `ENDTURN_BLOCKING_CIVIC` or `ENDTURN_BLOCKING_PRODUCTION` notifications. They are still blockers like all the others: the native button shows them and `end_turn()` without `force` returns them.
- **Which notifications need action.** The native UI splits on `pNotification:GetEndTurnBlocking()`. `NotificationPanel.lua` (`AddNotificationEntry`) only shows an icon in the list on the right when it is `NO_ENDTURN_BLOCKING`; `ActionPanel.lua` shows the others on the main action button. `lua/effect_log.lua` reports the value per notification and `effects.py` words those lines "Action required:". The value is looked up when the log is read, so a notification resolved before that is plain news. Type names do not tell: "Governor established" is plain news.
- **`UI.CanEndTurn()` cannot predict the abort.** It returned true in every state tested, including while the request was being swallowed.
- **Visible popups do not gate `ACTION_ENDTURN`.** A turn advanced with BoostUnlockedPopup open. The earlier popup theory was a confound: fresh reloads reset unit orders, so queued moves were pending whenever popup chains were up.
- **The original fix (superseded 2026-11-29).** `end_turn` Phase 1.5 drained popups and re-sent `ACTION_ENDTURN` unconditionally about 4 s in if the turn had not advanced. The probe described below replaced it. Phase 3 remains the long-timeout fallback.
- **Stale `_pending_end_turn` flag.** Cancelling an in-flight `end_turn` call used to leave the flag set, so every later call skipped sending and only polled. It is now cleared on `CancelledError` and healed when the turn is seen to have advanced.
- **Government change.** `Players[me]:GetCulture():SetGovernmentChangeConsidered(true)` from InGame is what the native GovernmentScreen.lua does, and it cleanly removes the `CONSIDER_GOVERNMENT_CHANGE` notification. An apparent hang after it was correlation: the civic that raised the notification also left queued moves pending.
- **Units needing orders.** `UnitManager.FinishMoves(u)` from InGame did not clear them. `UnitManager.RequestOperation(u, UNITOPERATION_SKIP_TURN)` from InGame does: it is the unit panel's Skip Turn button, and the skipped unit keeps its remaining moves but no longer needs orders (verified T85 on 2026-12-20, see the `IsReadyToMove` entry above). `skip_remaining_units` uses heal, fortify and this skip, all from InGame; the GameCore `FinishMoves` pass was removed then.
- **Popups stack.** Only the top exclusive popup is visible, and a popup's own Lua state can lag its reveal by more than a settle plus a round-trip. The `dismiss_popup` drain loop retries, bounded, while its precheck still sees one visible. Closing a popup can reveal one whose state was already looked at in the same pass; the next pass closes it. Until 2026-12-27 the clean-up probed the Lua states 50 to 199 for such a popup first, which could not find it and logged an `Invalid Lua State` error for every unused index. It now probes only for a popup whose own state is unknown or does not answer. In a live run at T93 the same popups (`HistoricMoments` above `TechCivicCompletedPopup`) were closed without probing, but there the lower one only became visible after the check, so the new rule itself is covered by the tests alone.

### A swallowed end-turn request is visible from InGame

Verified at T85 of a handoff game on 2026-11-29, with two empty policy slots (`ENDTURN_BLOCKING_FILL_CIVIC_SLOT`) and several units holding queued moves. State was recorded on engine events around two raw `ACTION_ENDTURN` requests.

- **The first request is accepted and then taken back.** `UI.HasSentTurnComplete()` is true in the same script as the request. Then `LocalPlayerTurnEnd` fires, immediately followed by `LocalPlayerTurnBegin` and `PlayerTurnActivated(1, false)`. There is no `PlayerTurnDeactivated`. Afterwards `HasSentTurnComplete()` is false and `Players[me]:IsTurnActive()` is true again, exactly as before the request. This settled within about a second; `os.clock()` in this Lua state only has one-second resolution.
- **The second request sticks.** `HasSentTurnComplete()` stays true, `PlayerTurnDeactivated(1)` fires, the other civs run, and the local player changes. The blocker was still `FILL_CIVIC_SLOT` before the second request, so why it passes is not known.
- **Useless for this:** `UI.IsProcessingMessages()` and `UI.CanEndTurn()` did not change at any point.
- **The rule** used by `end_turn_probe.lua`: local player is no longer the seat, or the turn moved on, means advanced. Turn not active means ended. Turn active with turn-complete sent means in flight. Turn active with turn-complete not sent means swallowed.
- **"Ended" needs two sightings and a GameCore check.** A swallowed request also passes through "turn not active" between `LocalPlayerTurnEnd` and the re-activation, and stays there while a popup is open (next section).
- **The re-send is issued inside the probe script**, after it has checked the local player and turn, so it cannot end another player's turn.

Not yet verified: the queued-move abort from 2026-09-09 alone, without a notification blocker. It is expected to look the same.

### A popup that opens during the end-turn request

Verified at T29 on 2026-12-22 (America, an auto-exploring Scout that finds a natural wonder), by replaying the same save.

- **What happens.** Auto-explore runs when the end-turn request is sent, so the wonder popup opens after `end_turn` has closed the open popups. The engine takes the request back, and the popup holds the event queue until it is closed (`UI.ReferenceCurrentEvent` in `PopupManager.lua`).
- **The two contexts disagree while the popup is open.** InGame keeps answering `IsTurnActive()` false (probe state ENDED), GameCore answers true. InGame had not learned of the re-activation after a minute. So ENDED from InGame alone does not prove that the turn has ended, however often it is seen.
- **The wonder raises no end-turn blocker.** After the popup is closed the probe reads SWALLOWED: the turn is active and no request is pending. With no unit needing orders there is no blocker at all, and the request has to be sent again.
- **What went wrong before.** `end_turn` took two ENDED readings as proof, went to the GameCore-only wait and hung there until the human clicked End Turn. That wait saw the active turn but only checked for a World Congress session.
- **The fix.** `end_turn._settle_request` confirms ENDED in GameCore (`seat_turn_active.lua`). As long as the seat's turn is active it checks for a World Congress session, closes popups, returns new blockers to the agent (without `force`) and otherwise re-sends, at most 3 times before it tells the agent. The long wait calls it again (`_poll_or_recover`) whenever GameCore shows the seat's turn active.
- **Verified live after the fix.** With no blocker: ENDED, popup closed (`cinematic_camera, NaturalWonderPopup`), SWALLOWED, re-sent once, ADVANCED, in 3.9 s. With a Settler whose queued move ended with 1 move left: the unforced `end_turn` returned the Settler under the units blocker.
- **Not seen live:** a request that stays IN_FLIGHT, which is re-sent after 4.5 s as a fallback, and other popups opening during the request.

### `end_turn` and `force`

Since 2026-11-29 `end_turn()` returns unresolved blockers to the agent without ending the turn, including `ENDTURN_BLOCKING_UNITS`. `end_turn(force=true)` ends the turn anyway when `UI.CanEndTurn()` is true. If an unforced request is swallowed, the blockers are read again and returned if any appeared, for example a unit whose queued move finished with movement left.

## World Congress

Verified live on 2026-12-05 in a handoff game (Russia human as P0, Sumeria agent as P1, the game's first session at the end of T55), with listeners on the congress and turn events and three runs from the same save. Used by `lua/congress.py`, the `congress_*.lua` and `seat_turn_active.lua` templates and the session handling in `end_turn.py`.

### When the session opens, and for whom

- **`GetMeetingStatus().TurnsLeft` is one lower than the game shows.** `CongressButton.lua` displays `TurnsLeft + 1`. With `TurnsLeft` 0 the button reads "1 turn" and the session opens when that turn ends. After the session it was 19.
- **Before the Medieval era there is no congress, but the counter runs anyway.** Seen on 2026-12-08 on T30 of a quick-speed game in the Ancient era (era 0): `Game.GetWorldCongress()` was a table, `GetMeetingStatus()` gave `TurnsLeft` 0 and `Percentage` 100, `IsInSession()` false and `GetResolutions()` empty, and no session was held. `GlobalParameters.WORLD_CONGRESS_INITIAL_ERA` is 2 (Medieval) and `WORLD_CONGRESS_MAX_TIME_BETWEEN_MEETINGS` 30. The game's own UI creates the congress button only when `Game.GetEras():GetCurrentEra() >= GlobalParameters.WORLD_CONGRESS_INITIAL_ERA` (`DiplomacyRibbon_Expansion2.lua`), so `congress_status.lua` applies the same check and reports the first session's era instead of a countdown. Not verified: when the counter starts and whether it stays at 0 until the Medieval era, and how many turns after the era change the first session is held.
- **A mod can remove the congress through the same parameter.** The project owner's test mod sets `WORLD_CONGRESS_INITIAL_ERA` to 20, an era that does not exist (seen 2026-12-23, T48). `congress_status.lua` then prints `WC_NEVER` and the section says "There is no World Congress in this game." (verified live at T49 through `get_full_game_state`).
- **The resolutions do not exist before the session.** `GetResolutions()` and `GetProposals()` were empty on T55 until the session opened. Nothing can be shown or decided in advance.
- **The session opens after the last managed player's turn.** The seat ends its turn, the built-in AI players move, and then the engine re-activates the same game turn for the local player: `LocalPlayerTurnBegin`, `WorldCongressStage1(playerID)` and `PlayerTurnActivated(player, false)`, with `IsInSession()` true and two resolutions. The blocker is `ENDTURN_BLOCKING_WORLD_CONGRESS_SESSION` ("Resume Congress"); the blockers the turn was forced past are still listed beside it.
- **It waits only for the local player.** Every other player is voted for by the built-in AI, including a managed civ. In the runs the AI cast one free vote per resolution for it and spent no favor.
- **The local player can be chosen before the session.** A `SetLocalPlayerAndObserver(0)` from a `GameEvents.PlayerTurnStarted` handler on the first AI player's turn (P1's turn was already complete) made the session open for P0 instead, with the native screens.
- **Changing the local player during the session ends it.** The old local player's turn is deactivated, `WorldCongressFinished` fires and the next turn begins. The new local player gets no session.
- **So only one managed player really votes.** Left alone that would be the agent whose turn comes last. The server makes it the human instead (see "How the server uses this").

### Voting

- **`PlayerOperations.WORLD_CONGRESS_RESOLUTION_VOTE`** takes `PARAM_RESOLUTION_TYPE` (the hash in `res.Type`), `PARAM_RESOLUTION_OPTION` (1 = A, 2 = B), `PARAM_RESOLUTION_SELECTION` (0-based position in `res.PossibleTargets`) and `PARAM_WORLD_CONGRESS_VOTES`.
- **A vote registers at once.** The favor was charged by the next round-trip (31 to 19 for 3 votes), and the votes decided the outcome although `WORLD_CONGRESS_SUBMIT_TURN` was never sent (the session was ended by a local-player change).
- **The operation is silently ignored for a non-local player.** Sent for P1 while P0 was local, it raised no error and P1's favor did not move. GameCore has no World Congress API (`Game.GetWorldCongress` is nil there), so there is no other way to vote for a second managed player.
- **Prices.** `GetVotesandFavorCost()` returned `{[0]=0, 4, 12, 24, 40, MaxVotes=4}`; index `v - 1` is the total favor for v votes on one resolution, and each resolution is priced separately (4 votes and 2 votes cost 24 + 4).
- **The session is not the same on every reload of one save.** Three runs gave World Religion and Sovereignty; two later runs, in which the turn's blockers were resolved before ending it, gave Sovereignty and Patronage with `MaxVotes` 2 and prices `0, 4, 12`, at the same 31 favor. What sets the cap is not known. The built-in AI's votes differed as well (Inca cast 6 votes on Patronage, 1 per resolution before).
- **The engine accepts ordinary commands during the session.** The seat's turn is active again, so a `set_research` sent while the session was open changed the research (read back from `GetResearchingTech`). The native game only prevents this by covering the screen. Anything that leaves a session open for an agent seat must therefore block its commands; the current design never does, because `end_turn` closes such a session before it returns.
- **`PossibleTargets`** holds text keys (`LOC_RELIGION_ORTHODOXY`) or, for `TargetType == "PlayerType"`, player ids.

### After the session

- `GetResolutions()` lists the passed resolutions with `ChosenLabel` ("A" or "B"), `ChosenOption`, `ChosenThing` and the rejected option's label and text.
- **`Winner` is not the winning option.** Patronage passed as A (`ChosenLabel` "A", `ChosenOption` the double-points text, and the game's results screen agreed) with `Winner` 1; reading 1 as "B" made the state report the wrong outcome. In the earlier runs `Winner` happened to match (0 with A, 1 with B). What it does mean is not known; it is not the player with the most votes either. `congress_status.lua` takes the outcome from `ChosenLabel`. `GetReview` carries the same `Winner` value.
- `GetReview(playerID)` has `Resolutions[n].PlayerSelections`, one entry per player with `PlayerID`, `Votes`, `OptionChosen`, `OptionChosenLabel` and `ResolutionTarget`. Its `Type` is the `GameInfo.Resolutions` index, where `GetResolutions()` gives the hash; `GameInfo.Resolutions[x]` accepts both.
- `GetPreviousVotesOnResolution` returned nil with the (player, hash) arguments tried; the game calls it with the resolution type only.
- **The "Begin voting" screen stays up.** `WorldCongressIntro` opens for the local player when the session starts. When the session was ended without anyone clicking it, the human found it at the start of their next turn and clicking it only closed it. `congress_submit.lua` hides it together with `WorldCongressPopup`; after a submit through it both controls were hidden on the human's turn.
- **A second vote on a resolution replaces the first and is charged again.** 4 votes (24 favor) followed by 2 votes on the same resolution cost another 4 favor, and the review showed 2 votes. Nothing is refunded, so anything that votes must do so once per resolution.

### How the server uses this

Agents do not vote. Only the local player can, so with several agents one of them would vote and the others not. The human votes instead: the handoff's second listener (`handoff_return_to_human.lua`, see "The human is local while the built-in AI players move") has made the human the local player by the time the session opens, so the session opens in the human's UI with the native screens. Every agent gets the built-in AI's votes.

What the agent sees:

- The World Congress section of the game state gives the turns until the next session, says on the session turn that the agent cannot vote and that the built-in AI may spend its favor, and afterwards lists the resolutions in effect with every player's votes.
- `end_turn` notes the session turn (`_note_congress_due`), and the change tracker's first read once the session has been held says so and what passed (`congress_outcome_notes`).

The fallback: if a session opens for an agent seat all the same (the listener missing, or a session of a kind not seen yet), `end_turn` notices it the way it used to — the InGame probe sees an active turn with no request in flight, and during the GameCore-only wait `seat_turn_active.lua` sees the re-activated turn, which is the cue for the one InGame session check. It then casts one free vote for option A on the first target of each resolution, submits with `congress_submit.lua`, logs a warning and notes the votes for the seat's next change report (`GameState._change_notes`). This path ran live on 2026-12-05 when agents still voted themselves (default vote on Sovereignty, submit, play passed to P0 on T56).

An earlier design let the agent vote: `end_turn` returned the open session, the agent voted with a `vote_world_congress` command and the next `end_turn` submitted. It worked for one agent and was removed when a second agent made it unfair.

Run through the tools on 2026-12-06 (Sumeria as the only agent, T55 to T57, the listener added to a running game by the keeper):

- **T55, the session turn.** Sumeria's `end_turn` returned "Turn 55 ended" at once, and `get_seats` showed turn 55 with P0 on the clock. The session opened in the human's UI, and the human voted and submitted there.
- **T56 report and state.** The rollover report (the turn report of the time) began with "the session was held" and one line per resolution (Sovereignty and Patronage, both as option A), and the World Congress section read "next session in 20 turns" with every player's votes.
- **T56, an ordinary turn.** After Sumeria's `end_turn`, `get_seats` showed turn 56 with P0 on the clock, and a moment later turn 57.
- **The command is gone.** `vote_world_congress` was refused as an unknown action.

**The built-in AI casts more than the free vote for a managed civ, and a losing vote is refunded.** In that run it cast 4 votes on Patronage for Sumeria (option B, Great Writer), which lost to option A. Sumeria's favor went from 31 to 33, its income for the turn, because the game refunds the favor of a vote that does not go through (the human's explanation, 2026-12-06; the numbers agree with it). So this run does not show what a winning AI vote costs a managed civ: assume it is charged like a human's. The AI also cast more votes than the cap the session showed a human (`MaxVotes` 2; Inca cast 6).

Not yet verified: what a winning vote cast by the built-in AI costs a managed civ, a session with discussion proposals or an emergency (a second stage), a special session, a game with more than one agent, and AI-initiated diplomacy arriving for the human during the AI phase.

## FireTuner connection

### Every print carries a command id

The tuner socket carries every Lua `print()` in the game on one stream: the output of our commands, of our listeners, and of the game's own UI and mods. Two bugs came from reading everything up to the sentinel as the command's output:

- **A lost event** (seen live 2026-08-21). The human's first "Declare friendship" click closed the leader screen, but the mailbox never received the proposal: the shim's print had been appended to the result of a command that was running. The notify loops poll every 5 s, which makes that likely on any UI click.
- **A leak** (T65, found 2026-12-25). An agent's `get_dedications` began with `Updated route Västerås-Stockholm with turns remaining -1` and other civs' routes. The Better Trade Screen mod (workshop id 873246701, `TradeSupport.lua`) prints these from the `TradeOverview` context when the local player's turn is activated. It keeps one list of the "local player's" routes, so with the handoff the list appears to collect the routes of several civs. Any command running at that moment could get the lines.

`lua_print_prefix` in `connection.py` therefore puts `@mcp:<id>@` in front of every line a script prints, with a new id for each command sent. What follows from that:

- **The result of a command is the lines with its own id**, sentinel included. Late output of a command that timed out cannot end or fill the next one.
- **A listener keeps the id of the command that installed it**, because the wrapper is a local of that script. Its prints are never part of a result; they are only read as events (`MCPDEAL`, `MCPDIPLO`, `MCP_TRACE` and so on). A new shim that prints event lines needs no extra plumbing.
- **A script that calls a function an earlier command installed does not get that function's prints in its result.** Return a value instead. No server code depended on it when this was added.
- **A print without an id is neither output nor an event.** It is logged at debug level, and in a warning when the command it arrived under got no sentinel.
- **Ids start with a random part per server process**, since listeners outlive a server restart.
- **`ERR:` messages have no id.** They are not prints, and fail whichever command is running. Whether an error in a mod's code can arrive that way is not known.
- The ids also show in `Lua.log`.

Regression tests are in `tests/test_connection_unsolicited.py`. Still, never assume a print reached Python just because the Lua side ran.

Live-verified at T65 to T66 on 2026-12-25 (America P3 managed, Sweden P0 human), with the Better Trade Screen mod enabled:

- **A mod's prints in the middle of a command.** A `run_lua` script in InGame printed `before`, fired `LuaEvents.BTS_SettingsUpdate()`, which makes the mod print, and printed `after`. `Lua.log` has the mod's three lines between ours; the result was `before` and `after` only.
- **A turn start.** The mod printed its `Updated route` line as P3's turn began, and `get_dedications`, called right after `wait_for_turn`, was clean. The line came before that command was sent, so this alone does not test the filter.
- **A listener's event.** A chat message typed by the human was printed by the chat shim with the id of the command that had installed it (302, while the server was at 317), and reached the message mailbox for P3.

- **A deal and the main tools** (T66, Cree P2). A four-item deal the human proposed on the native trade screen reached P2's deal mailbox complete, and accepting it moved the goods. `get_full_game_state` had every section and no ids or foreign lines, and two `execute_commands` batches (research, civic, production, moves, map tacks, a message, a melee attack, a fortify) reported as before.

Not yet seen live: a diplomacy event (friendship, delegation, embassy) since this change, late output of a command that timed out, and the warning for a command without a sentinel.

### Drain timeouts set the cost of every round trip

`_locked_execute` drains the socket before sending and again after the sentinel. A drain only returns once a read times out, so both timeouts are paid in full on every command. They were 0.1 s and 0.2 s, which made every round trip take 0.3 s whatever it did; `end_turn` makes about 40 round trips. They are now `_STALE_DRAIN_SECONDS` (0.005) and `_TRAILING_DRAIN_SECONDS` (0.02) in `connection.py`. The same T85 `end_turn` went from about 18 s to about 9 s (2026-11-29), of which about 5 s is polling sleep.

`recv_message_timeout` applies its timeout only to waiting for a header. Once a header is read the body is always read, so a short timeout cannot drop a header and misalign the stream. Keep that property if the receive path changes.

## Concurrent tool calls

Several agents call one server, and one agent can send several tool calls at once. From a code review on 2026-12-06; the failure cases below were not reproduced live.

- **The connection lock serializes single Lua commands only.** Most tools run a sequence of commands, and another call's commands can land between any two of them. Anything that must not be interleaved needs its own lock.
- **Calls with one seat token are serialized by the seat lock.** `seat_tool` in `server.py` holds `Seat.lock` for the whole call and checks the turn gate once it has the lock: a command batch cannot be running when the same seat's `end_turn` hands the turn on, and a read sent alongside `end_turn` is refused instead of landing in the other players' turns. Both are on by default since 2026-12-29 (`gated`, `serialized`); before, each tool checked the gate itself and the small getters had neither. The exceptions are listed in [human-vs-agent.md](human-vs-agent.md) under "Turn-ownership gating", and tests in `test_seats.py` and `test_concurrency.py` fail for a tool that opts out without being listed there.
- **A seat is not released while its lock is held** (`SeatBusyError`), by the agent or by the operator. A running call looks its seat up by token several times, and would carry on as the human's seat.
- **Gate, lock and release live-verified** at T85 on 2026-12-29 (Maya P1, Rome P2, human Cree P0), with overlapping calls:
  - During a command batch `release_seat` was refused and `get_turn_status` answered at once, while a getter and a Civilopedia search waited for the batch.
  - A getter sent during `end_turn` was refused once it had finished, for Maya with Rome playing and for Rome with the built-in AI players moving. A `wait_for_turn` sent during `end_turn` did not report the ended turn.
  - Rome's seat was released during its `wait_for_turn`. When Rome's turn started the call answered that no seat is held.
  - `update_diary` filed under the right civ while another agent played and while the AI players moved, so `PlayerConfigurations[me]:GetCivilizationTypeName()` works in GameCore.
  - Not yet seen: the operator's Release button and the return to the built-in AI while a call runs.
- **To test overlapping calls, use a small MCP client script.** Two calls sent in one message by a Claude Code agent (`get_full_game_state`, then `release_seat`) did not overlap: the release went through. Claude Code is assumed to run only tools marked `readOnlyHint` in parallel.
- **Different seats are kept apart by the turn gate**, not by a lock: only the seat on the clock may read or play the game. "On the clock" means holding the slot with the turn active (`TurnOwnership.on_turn`); a seat still holds the slot between its end-turn request and the next player's turn start. A status reply without the `ACTIVE|` line counts as active, so it cannot lock a seat out.
- **Agents send `wait_for_turn` and `get_full_game_state` in one message.** Both agents of a two-agent game did this every few turns (2026-12-10) and reported it as "wait_for_turn said Your turn, then get_full_game_state was refused". The tool-call logs (`log_*.jsonl` in `~/.civ6-mcp`, written at completion) show the refusal answered first every time, up to 156 s before the "Your turn". The server was right. `Seat.waiting_for_turn` counts the blocking waits, and a refusal given meanwhile says that the call was sent alongside the wait. `INSTRUCTIONS.md` and both tool descriptions say to send them one after the other.
- **Replacing the socket takes the connection lock.** `ensure_connected`, `reconnect`, `_ensure_game_states` and `state_index_for` in `connection.py` used to reconnect without it. That closed the socket under a command in flight, and the command then reconnected and sent its Lua again, so a write could run twice. Code that already holds the lock calls `_reconnect_locked`.
- **A mailbox deal is taken before it is executed.** `DealMailbox.begin_execution` removes the proposal before the first `await`, so a second accept finds nothing to execute. `abort_execution` puts it back if the Lua call fails.
- **No game management.** The server never launches, saves, loads or kills the game; the human does that through the game's UI. The tools that did (`load_game_save`, `restart_and_load`, `kill_game`, ...), the per-turn `0_MCP_NNNN` autosave and the automatic restart after a hang were removed. `end_turn` reports a hang through `_hang_message`. A save the human loads is still detected (`HandoffKeeper` reload callbacks), and the seats and the game store forget the turns after it.

Known and left as it is:

- **How good the evidence is that InGame queries stall the AI players.** Comments in `end_turn.py` say that InGame queries while the built-in AI civs process their turns caused endless hangs "in Games 1-5" (February 2026 or earlier), naming diplomacy sessions, `UI.CanEndTurn` and popup dismissal. No isolated test is recorded. `game_lifecycle.py` blames hangs in the same games on force-closing diplomacy sessions, and the AI turn timeout was later raised from 40 seconds to 10 minutes because slow AI turns had been taken for hangs. The rule is kept because following it costs little.
- **Nothing is recorded about queries to other UI states in that window**, good or bad. The Civilopedia tools use the `CivilopediaScreen` state and can be called off the clock.
- **Background tasks other than the popup watcher ignore `end_turn_lock`**: the handoff keeper's re-arm hooks, the deal, diplo and chat notify loops.

## Map tacks and the Detailed Map Tacks mod

Verified from InGame at T85 on 2026-11-30. Used by `place_map_tack`, `remove_map_tack` and the "Map Tacks" section of the full game state (`lua/map_tacks.py` and the `map_tack*.lua` templates).

The base game's map pins only have a position, an icon and a name. The adjacency bonuses and "cannot place" reasons a human sees come from the Detailed Map Tacks mod (Steam workshop id 2428969051, files under `steamapps/workshop/content/289070/2428969051`). The feature depends on that mod being enabled.

### Where the mod keeps its results

For each tack the mod stores a "subject" in the owning player's configuration: `PlayerConfigurations[p]:GetValue("DMT_MapPinSubjects")` is a Lua source string, `return { ["x_y"] = {...}, ... }`, read with `loadstring(raw)()`. A subject has `Key` (for example `DISTRICT_HARBOR`), `Type`, `YieldString` (the total, with icon and colour markup), `YieldToolTip` (the breakdown), `CanPlace` and `CanPlaceToolTip`.

Every player's subjects are readable from any seat, so our scripts only read the local player's.

### Placing and removing a tack from Lua

- **Create and type in separate round-trips.** `cfg:GetMapPin(x, y)` creates the pin if the tile has none. Anything changed on the pin in that same script (icon, the mod's subject) is reverted to the freshly created state by the next round-trip; a `Network.BroadcastPlayerInfo()` in the script does not prevent it. Setting the icon in a later script, on the pin fetched with `cfg:GetMapPinID(id)`, sticks. The native popup has the same two steps.
- **Typing a tack.** `pin:SetIconName("ICON_DISTRICT_CAMPUS")`, `pin:SetVisibility(playerID)`, `Network.BroadcastPlayerInfo()`, then `LuaEvents.DMT_MapPinAdded(pin)`. The mod handles the event synchronously: the subject for the tack and for its adjacent tacks is updated when the call returns. Unique districts work (`ICON_DISTRICT_OBSERVATORY`).
- **Removing.** `LuaEvents.DMT_MapPinRemoved(pin)`, then `cfg:DeleteMapPin(id)` and a broadcast.
- **Never look a tack up with `GetMapPin(x, y)`**, since it creates one. Iterate `cfg:GetMapPins()`.
- **Visibility** is a chat target. A plain player id means "only that player", which is what the native UI sets in single player.
- **`GetValue` on an unset key returns no value, not nil.** `tostring(cfg:GetValue(k))` raises "bad argument #1 to 'tostring' (value expected)". Wrap the call in parentheses.
- **Auto-delete popup.** When a district is built on a tacked tile the mod opens a dialog asking whether to delete the tack, unless `DMT_AUTO_DELETE` is saved in the player configuration (1 = delete, 0 = keep). `map_tack_set.lua` saves 1 when it is unset.

### Limits of the mod's verdict

`CanPlace` covers terrain, features, resources, existing districts and wonders, distance to city centres, and aqueduct and dam rules. It does not check which city the tile is allocated to or the population limit on districts. The engine's answer comes from `set_city_production`.

## Civilopedia

Read from the game's `Base/Assets/UI/Civilopedia/CivilopediaSupport.lua` and the `CivilopediaPage_*.lua` layout files (more in `DLC/Expansion1` and `DLC/Expansion2` under `UI/Civilopedia`), and verified live at T85 on 2026-12-04. Used by the `civilopedia_search` and `civilopedia_page` tools (`lua/civilopedia.py` and the `civilopedia_*.lua` templates).

- **The Civilopedia is its own Lua state, `CivilopediaScreen`**, reached with `execute_in_named_state`. It is loaded with the game, also when the screen has never been opened. It held 1775 pages in 18 sections.
- **The page index is in globals of that state**: `_Sections` (ordered, each with `SectionId` and `TabName`), `_PagesBySection[sectionId]` (ordered, each page with `PageId`, `PageGroupId`, `PageLayoutId` and a localized `Title`), `_PageGroupsBySection` (nil for a section without groups) and `GetPage(sectionId, pageId)`.
- **Page ids of game items are their type names** (`UNIT_ARCHER`, `TECH_WRITING`, `DISTRICT_CAMPUS`). Concept pages have ids like `MOVEMENT_3`. An id is only unique within a section: almost every section has an `INTRO` page. All ids seen were upper case.
- **Search.** `Search.Search("Civilopedia", query)` returns a list of `{ "SECTION|PAGE", highlightedTitle, "" }`, or nil when nothing matches. The index only holds page titles and curated search terms, not page text. It matches whole words with some stemming: "amenities" found "Amenity Sources", "amenit" and "amenit*" found nothing. Odd characters (quotes, brackets, `*`) gave nil and no error. Our search adds a substring match on titles and page ids.
- **Turning a page into text.** A layout function (`PageLayouts[_PageLayoutScriptTemplates[page.PageLayoutId]]`) computes the page content and hands it to global functions such as `AddChapter`, `AddHeaderBody` and `AddRightColumnStatBox`, which create the controls. `civilopedia_page.lua` replaces those globals with text collectors, calls the layout function and restores them within one script. The screen is not touched, and the content is exactly the game's, including DLC and mod pages. A layout that called a function we do not replace would draw into the hidden screen.
- **This state has no `_G`, `getfenv` or `setfenv`.** `loadstring` exists and its chunks see the globals, so a global is read by name with `loadstring("return " .. name)()` and assigned with `loadstring(name .. " = ...")(value)`.
- **Verified through the tools** on 2026-12-04 for the Unit, Simple, FrontPage, Civilization, Governor and Government layouts. Afterwards the game's own `NavigateTo` still drew a page with its header and both columns, so the originals were restored.
- **Icons precede the term they illustrate** (`[ICON_Strength] Combat Strength`, `[ICON_GreatPerson] Great People`). The shared cleaner handles them (see "Game text carries markup"); `civilopedia.py` only adds line breaks for `[NEWLINE]` and dashes for bullets.
- **Links.** Icons are passed as `{icon, tooltip, searchTerm}`; the third element is the page id the native screen navigates to on a click. We print it in braces after the name.
- **Historical Context chapters** have the header key `LOC_PEDIA_PAGE_CHAPTER_HISTORY_TITLE` (chapter id `HISTORY`). They and the quotes are left out as flavour text.
- Text arguments are either text keys or already localized text. `Locale.Lookup` returns the latter unchanged, as the game's `LocalizeAndSetText` does.

## MCP tool output size

Claude Code moves MCP tool results larger than about 50 KB to a file and inlines only a 2 KB preview. `MAX_MCP_OUTPUT_TOKENS` does not change this; it caps the token stream, which is a separate mechanism. Setting it to 100000 had no effect.

The fix is a per-tool annotation, with a hard ceiling of 500,000 characters:

```python
@mcp.tool(
    annotations={"readOnlyHint": True},
    meta={"anthropic/maxResultSizeChars": 500000},
)
```

`meta=` maps to `Tool._meta` in the `tools/list` response. It is applied to `get_full_game_state` and `get_agent_reference` in `src/civ_mcp/server.py`. The tool list is built at startup, so a change needs a server restart.

## GameInfo data sources

### City growth turns use -1 as "does not apply"

`city:GetGrowth():GetTurnsUntilGrowth()` returns -1 when the city is not growing, and `GetTurnsUntilStarvation()` returns -1 when it is not starving. Both can be -1 at once: the city is stagnant. The native UI (`CitySupport.lua`) combines them into one number: turns to growth when growing, minus the turns to starvation when starving, otherwise 0. It never shows the raw -1. An occupied city (`city:IsOccupied()`) shows an "occupied" label instead.

`GetFoodSurplus()` is the raw surplus. `GetHousingGrowthModifier()` is the multiplier housing applies to it, so a city with a positive surplus can still report -1 turns to growth. The city list (`cities.lua`) prints the status and the multiplier this way. (The end-turn growth alerts that read the same fields were removed on 2026-12-18 with the turn report; the city list is where the agent sees growth.)

### Which city a tile is allocated to

`Cities.GetPlotPurchaseCity(plot)` returns the city a tile belongs to, or nil for an unowned tile. The native plot tooltip uses it (`PlotToolTip.lua`). Verified from InGame at T85 on 2026-11-30 for our own tiles and for foreign tiles, including cities still in fog. Only that city can place a district on the tile. Distance to the nearest city centre is not a substitute: the horses at (17,17) are nearer Coba's scan but belong to Uxmal. The map lines (`tile_describe.lua`) and the builder tasks query (`units.py`) both use this call.

### Builder improvement recommendations

Verified at T86 on 2026-12-06 (InGame). `city:GetCityAI():GetImprovementRecommendationsForBuilder(unit:GetComponentID())` returns the recommendations the game shows as map icons when a builder is selected (`WorldViewIconsManager.lua`, `AddImprovementRecommendationsForCity`). Each entry is `{ImprovementLocation = plot index, ImprovementHash, ImprovementScore}`; the UI tooltip is `Locale.Lookup("LOC_TOOLTIP_IMPROVEMENT_RECOMMENDATION", improvementInfo.Name)`.

- Three entries per city. The UI only asks for the city whose territory the builder stands in, but the call answers for any of our cities, and two builders in different places got identical lists, so the builder's position does not matter. The call does need a builder unit.
- The entries respect tech requirements and resource visibility. The earlier hand-written scan suggested Lumber Mills before Construction and named an unrevealed Niter tile; the engine did neither.
- The list does not include repairs. Verified at T91 to T93: a pillaged Farm and a pillaged Quarry in Coba's territory were never listed, with an enemy unit on the tile, with enemies two tiles away and with the nearest enemy three tiles from the city, and with a builder standing in the city. The native UI showed no repair icon either.
- A volcanic eruption changed a recommendation from Farm to Mine on a flat volcanic-soil tile, so the list follows the current tile state.

The Builder Tasks section (`builder_tasks.lua`) is built from this call. The score is not shown, as the game's UI does not show it either. Pillaged improvements are found separately by reading `plot:IsImprovementPillaged()` on our own plots, and are listed whether or not we have a builder.

### Natural disasters and their tiles

Read from the game's `PlotTooltip_Expansion2.lua`, `NaturalDisasterPopup.lua` and random event data on 2026-12-25. Used by `disasters.lua` (the Active Disasters section) and `builder_tasks.lua`. What was verified live is listed at the end of the section.

- **Droughts and storms are not map features.** The tooltip reads `GameClimate.GetActiveStormTypeAtPlot(plot)` and `GetActiveDroughtTypeAtPlot(plot)` (a `GameInfo.RandomEvents` index, -1 for none) and `GetDroughtTurnsAtPlot(plot)`, for any revealed tile, also in fog. The popup reads the event's id with `GetActiveStormIDAtPlot(x, y)` and `GetActiveDroughtIDAtPlot(x, y)`; we group the tiles by it.
- **Fires are features**: `FEATURE_BURNING_FOREST` and `FEATURE_BURNING_JUNGLE`, so the map lines should show them as well. `FEATURE_BURNT_*` is the harmless stage afterwards.
- **Floods and eruptions** are over at once, so they are not listed.
- **A drought blocks building and repairing some improvements.** Seen in an agent's log (America, T63 on 2026-12-23): "This improvement cannot be repaired while a drought is in progress." for a Farm. Builder Tasks marks the improvements that `RandomEvent_PillagedImprovements` lists for the drought. That the engine blocks exactly those is an assumption, checked for a Farm and a Mine only (below).
- **The notification cannot be relied on.** In the same game the farms were pillaged and their tiles lost 1 food between T55 and T56, and no state or change report mentioned a drought. Why is not known.
- **The game's UI goes by `IsRevealed`, not `IsVisible`**, wherever it shows a disaster: the plot tooltip, the map search, the climate screen and the popup. Whether the engine draws the storm or drought itself in fog, and whether the `GameClimate` calls answer for a tile in fog, is not known.

Live-verified at T60 to T63 on 2026-12-25 (America P3, a replay of that game), through `get_full_game_state` and `execute_commands`:

- **The section.** "Withering Drought (5 more turns): (7,9) Chicago [your WARRIOR], (8,9) Chicago, ..." with 7 tiles, two of them unowned. On T63 it read 2 more turns. The Notifications section did not mention the drought on either turn.
- **A Farm is blocked.** Building one on (7,11) and repairing one on (7,10) were refused with the drought as the reason. All three pillaged Farms were marked BLOCKED in Builder Tasks.
- **A Mine is not.** On the hill (8,11), in the same drought, the Mine was built, and Builder Tasks had recommended it without a mark.

Not yet seen: a storm, a fire, two droughts at once, a disaster on a tile in fog, a recommendation (not a repair) marked as blocked, and the line for no disaster.

### Religions and their beliefs

Verified from InGame at T85 on 2026-12-02. `Game.GetReligion():GetReligions()` returns one entry per founded religion with `Religion` (a `GameInfo.Religions` index), `Founder` (player id) and `Beliefs` (a list of `GameInfo.Beliefs` indices). The game's `ReligionScreen.lua` reads the same table. Pantheons were not in the list, although that screen guards against them with `GameInfo.Religions[...].Pantheon`; a player's pantheon comes from `Players[p]:GetReligion():GetPantheon()`.

The shared helpers in `lua/religion_beliefs.lua` build the belief lines and the set of taken beliefs for both religion queries. Faith income per turn is `Players[p]:GetReligion():GetFaithYield()`.

### Which production items can be started

Read from the game's `ProductionPanel.lua` (`GetData`) and `AdjacencyBonusSupport.lua` on 2026-12-12, and verified live the same day (Maya, T85) through `get_full_game_state` and `set_city_production`. Reasons seen from the strict test:

- A population 3 city with one district: "Requires Population of 4 or greater." on every district. The district under construction in another city and the districts of cities below their limit had no reason.
- Horseman without horses: "Insufficient Resources. This unit requires 20 Horses in order to produce."
- Trader with the route capacity full: "Your Civilization needs more Trade Route capacity." So the strict test does report this, and our own Trader count is only a fallback.
- Wonder with no tile: "No suitable location to construct this." Wonders with only a purchasable tile got the `NEEDS TILE PURCHASE` note.
- A district on an invalid tile (a mountain) passed the start check and failed `CanStartOperation` with the tile, with no reasons in its results; the queue stayed empty.

- **Two tests.** `bq:CanProduce(hash, true)` is the exclusion test and decides whether the panel lists an item at all. `bq:CanProduce(hash, false, true)` is the strict test: it returns `canStart, results`, and an item that fails is greyed out with `results[CityCommandResults.FAILURE_REASONS]` in its tooltip. The exclusion test does not check the population limit on districts, so a city at its limit still passes it for every district. For a unit the panel passes `{UnitType = hash, MilitaryFormationType = ...}` instead of the hash.
- **Districts.** The panel counts the tiles the district could go on: owned ones from `CityManager.GetOperationTargets(city, CityOperationTypes.BUILD, {PARAM_DISTRICT_TYPE})[CityOperationResults.PLOTS]`, plus tiles the city can buy (`CityManager.GetCommandTargets(city, CityCommandTypes.PURCHASE, ...)[CityCommandResults.PLOTS]`) that pass `plot:CanHaveDistrict(index, owner, cityId)`. With no tile at all the district is disabled unless it is already on the map. With a tile, a strict failure whose only reason is `LOC_DISTRICT_ZONE_NO_SUITABLE_LOCATION` is ignored, because the placement screen can buy the tile. The panel also skips `InternalOnly` districts.
- **Wonders.** A strict failure with `results[CityOperationResults.NO_SUITABLE_LOCATION] == true` is ignored when a purchasable tile passes `plot:CanHaveWonder(index, owner, cityId)`.
- **`CityManager.CanStartOperation(city, op, params, true)` returns `canStart, results`** as well (`StrategicView_MapPlacement.lua`).

`production_check.lua` (`mcpProductionStartCheck`) implements this for the production tables in `cities.lua` and for `set_city_production` (`produce_item.lua`). The tables list every item that passes the exclusion test and add a last column, `CANNOT START: <reasons>` or `NEEDS TILE PURCHASE: ...`, when it cannot be started now. `set_city_production` refuses such an item with `ERR:CANNOT_START` and the same text, without sending the request. Differences from the panel:

- The purchasable-tile count leaves out the panel's `IsShownIfPlotPurchaseable` filter, which only hides tiles without an adjacency bonus.
- Units and plain buildings are also tested with `CanStartOperation(BUILD)`, which earlier code relied on for a building whose district is pillaged. Districts, wonders and projects are not, as the operation needs a tile for the first two.
- A Trader beyond the trade route capacity is marked unstartable by our own count, as the engine accepts it and then silently drops it.

Since 2027-01-02 `set_city_production` sends nothing when `CanStartOperation` with the request's own parameters fails. Before, it sent the order anyway, and a dropped item left the city with an empty queue. Not yet seen live: whether that check ever refuses something the game would build.

Before this change the tables dropped units and buildings that failed `CanStartOperation` and did not test districts and projects at all.

#### Placement tiles

Added 2026-12-12 and verified live the same day (Maya, T85). The DISTRICTS and BUILDINGS tables have a "placement tiles" column built from the same two tile lists (`mcpPlacementTileList`): at most 5 tiles, then "+N more", with tiles that must be bought first marked `buy`. `set_city_production` lists the same tiles when the engine refuses the given tile.

- **Districts are ranked by adjacency bonus.** The placement screen gets the number it shows on a tile from `plot:GetAdjacencyYield(playerId, cityId, districtIndex, yieldIndex)`, once per yield (`GetAdjacentYieldBonusString` in `AdjacencyBonusSupport.lua`); we sum it over the yields. It is the bonus on the map as it is now and, unlike a map tack, does not count planned districts.
- **Wonders have no adjacency bonus of their own**, so their tiles, tied district tiles and the tiles of districts without rows in `GameInfo.District_Adjacencies` are ordered owned before buyable, then nearest the city centre.
- Seen live: Commercial Hub tiles on a river "+2 gold" and "+3 gold", Observatory tiles next to Plantations "+4 science". An invalid tile given to `set_city_production` was answered with the list.
- **A city at its population limit gets no operation targets.** `GetOperationTargets` returned 0 plots for every district in the population 3 city, while its purchasable tiles still passed `CanHaveDistrict`, so the first version listed only tiles to buy. For a blocked district with no targets the list is now built from `Map.GetCityPlots():GetPurchasedPlots(city)` filtered with `CanHaveDistrict`; that gave 5 owned tiles for the Encampment and 10 for the Commercial Hub in that city, and its Commercial Hub line then led with owned tiles ("20,22 (+3 gold), 21,21 (+2 gold), ..."). Wonders in the same city did get targets.
- A one-per-city district that is already on the map shows "placed at x,y" (seen for a Government Plaza under construction).
- Wonder tiles are now looked up for every listed wonder, not only blocked ones, which adds one `GetOperationTargets` and one `GetCommandTargets` call per wonder and city.

#### Continuing a wonder or district that is already placed

Added 2026-12-27 from the game's `ProductionPanel.lua` (`BuildBuilding`, `ZoneDistrict`), and verified live the same day (Cree, T88, the turn of the failure below) through `get_full_game_state` and `set_city_production`.

- **The panel sends no tile for a placed item.** When `city:GetBuildQueue():HasBeenPlaced(hash)` passes it skips the placement screen and requests `BUILD` without `PARAM_X` and `PARAM_Y`. `ZoneDistrict` does the same for districts.
- **With the tile, the request is dropped.** Seen in an agent's log (Cree, T88 and T89): Petra was partly built at (18,25), and `set_city_production` with that tile passed `CanStartOperation`, but the queue read back empty every time. The city's previous production was gone too, which fits the `VALUE_EXCLUSIVE` insert mode clearing the queue first. On the same turn the request without the tile was accepted and stayed in the queue, so the tile was the cause.
- **The progress is kept.** Petra was listed with 7 turns where the city's other wonders of the same cost had 11.
- **A started wonder's own tile is not among its operation targets**, so the table listed only tiles to buy.

`mcpPlacedTiles` (`production_check.lua`) makes this test and finds the tile: for a wonder the city's district whose plot has that `GetWonderType()`, for a district the unfinished or pillaged one of that type. The tables show "placed at x,y", and `set_city_production` drops the tile from the request, needs no coordinates, and refuses a different tile with `ERR:ALREADY_PLACED`.

- **Seen live:** Petra and a half-built Campus were continued without a tile and with their own tile, and a wrong tile was refused with the queue left as it was. A new Commercial Hub and a new Oracle were placed, switched away from and continued in one batch, so `HasBeenPlaced` is up to date right after a placement.
- **Placing one can lower the city's production at once.** The Oracle went on a worked pasture, so its citizen moved to a tile without production, and Petra went from 7 to 9 turns.
- Not yet seen: repairing a pillaged district this way, and whether a district request with its own tile was also dropped before this change.

#### Purchasable tiles

Added 2026-12-23 from the game's `PlotInfo.lua` (`ShowPurchases`). Each city in `cities.lua` has a "Purchasable tiles" line with every tile it can buy and its gold cost, cheapest first. The tiles come from the same `GetCommandTargets(PURCHASE)` lookup as the buyable placement tiles (`mcpBuyablePlots`), and the cost from `city:GetGold():GetPlotPurchaseCost(plotIndex)`. The game's purchase buttons include tiles the player cannot afford (disabled), so the line should too.

Live-verified at T32 on 2026-12-23 (Zulu, three cities), through `get_full_game_state` and `purchase_tile`:

- Each line held exactly the unowned tiles within 3 of the city that touch its territory. Tiles at distance 2 cost 40 and at distance 3 cost 60, so a tile two cities can buy can have a different cost in each line.
- Buying (36,27), listed at 60, was reported as `cost:60` and took the gold from 121 to 61. `purchase_tile` reads the cost with `GetPlotPurchaseCost(x, y)`, so that form gave the right cost too.
- On the next read the tile was gone from the line and (35,27), which borders it, had been added.
- Not yet seen: a listed tile that costs more than the gold we have, and a city with no tiles to buy.

### Item tooltips

Read from the game's `ToolTipHelper.lua` and `ToolTipLoader_Expansion2.lua` on 2026-12-25, with a probe through `run_lua` in InGame. The Cities section (`cities.lua`) starts with the tooltip of every item in the cities' production options, once per type.

- **A `Description` can be missing or say little.** Granary and Library have none; the Campus has "A district in your city for scientific endeavors." The tooltip adds yields, housing, citizen slots, Great Person points, adjacency bonuses and requirements. The expansions also set descriptions that the base game's XML leaves out (Monument), so read them from `GameInfo`, not from one XML file.
- **`ToolTipHelper` is not loaded in InGame**, but `include("ToolTipHelper")` works there and brings the expansion's additions. It defines globals (`ToolTipHelper`, `g_ToolTipGenerators`, `Add*Tooltip`, `BASE_*`, and those of `TechAndCivicUnlockables.lua`); none existed there before. `cities.lua` leaves them loaded.
- **`ToolTipHelper.GetToolTip(typeName, playerId)` covers every kind** and picks the function from `GameInfo.Types`. No city or build queue is passed, so its values are the base ones.
- **Give the type name, not the hash.** `GetDistrictToolTip` with the Encampment's hash left out the Great General point and the citizen yields, as it compares the argument with the `DistrictType` column.
- **The first two lines** are the name and the kind. The kind line also says what a unique item replaces ("District (replaces ...)"), so only the plain words are cut.
- **`_G` is nil in InGame.** To test or clear a global by name, use `loadstring`.

Live-verified at T53 on 2026-12-25 (Sumeria, seven cities), through `get_full_game_state`:

- The lookup had 53 types of all four kinds, each once, and matched the types in the cities' tables both ways. No tooltip failed or was empty.
- **Base costs differ from the real ones, strategic resources included.** The Swordsman's tooltip said 90 Production and 20 Iron; the city tables had 45 Production and "requires 10 Iron". The lookup's header therefore points to the tables for costs.
- The lookup was roughly 15,000 characters (estimated), about a quarter of the Cities section. The Campus was the longest line, at about 760.
- Not yet seen: a unique item that replaces another (the War-Cart replaces nothing), a type that is only in a repair table, the description fallback, and `found_city`'s result with the lookup.

### Tiles worked by citizens

Added 2026-12-25 from the game's `PlotToolTip.lua`. Each city in `cities.lua` has a "Tiles worked by citizens" line. It goes through `Map.GetCityPlots():GetPurchasedPlots(city)` and lists the tiles where `plot:GetWorkerCount()` is above 0. The tooltip shows the same number as the citizens working a tile; on a district tile it is taken to be the number of specialists.

The city center is left out, as it is worked without a citizen. The line gives the citizens found and the population ("5 of 6 citizens"), so a wrong assumption here, or a citizen without a tile, shows as a difference.

Live-verified at T67 on 2026-12-25 (Cree, six cities), through `get_full_game_state`:

- The citizens found equalled the population in all six cities (2 to 7), and every listed tile belonged to the city that listed it.
- The one specialist the project owner had assigned was listed as `27,23 (1 specialist in DISTRICT_CAMPUS)`, on the city's Campus.
- The line follows a reassignment (T68, see "City yield focus"), including a specialist that was added and removed again.
- Not yet seen: two or more specialists in a district, and a citizen without a tile. The tiles were not compared one by one with the game's citizen view.

### City yield focus

Read from the game's `CityPanel.lua` (`SetYieldFocus`, `SetYieldIgnore`) on 2026-12-25. Used by `city_focus.lua` (`set_city_focus`) and, through the shared `city_citizens.lua`, by the "Citizen focus" line of each city in `cities.lua`.

- **`CityCommandTypes.SET_FOCUS` takes three parameters and is not a toggle.** `PARAM_YIELD_TYPE` is the yield's index, `PARAM_FLAGS` picks the list (0 favored, 1 ignored) and `PARAM_DATA0` puts the yield on that list (1) or takes it off (0).
- **What went wrong before.** The command sent flags 1 for a favored yield and no `PARAM_DATA0`. At T67 it answered `FOCUS_SET` for four cities, while the game's UI showed no focus on any of them and no worked tile changed.
- **The focus is read back** with `city:GetCitizens():IsFavoredYield(index)` and `IsDisfavoredYield(index)`, and the command answers `FOCUS_NOT_APPLIED` when it is not the requested one.
- **The command sets the whole focus.** Its `yields` param gives any yields the state focused, normal or ignored, and a yield that is not listed becomes normal. The panel handles each yield on its own, so several can be focused or ignored at once.
- **The result shows what the focus did**: the city's yields before and after, its growth and the tiles it works, from the same functions as the city list (`city_citizens.lua`). Since 2027-01-02 it reads the city once, after the echo. Live-verified at T70 on 2026-12-25, when it read until two reads in a row agreed: four commands in one batch, two of them on the same city, reported their yields, growth and tiles without a warning, and a `get_full_game_state` afterwards had the same values for all three cities. Whether the citizens ever move later than the focus was not measured, so compare the result with the game state when testing this.

Live-verified at T68 on 2026-12-25 (Cree, six cities), through `execute_commands` and `get_full_game_state`, with an earlier form of the command that set a single favored yield:

- **Citizens are reassigned at once**, in the same turn. Food moved a city from two mines to two tiles with 3 food (food 15 to 19, production 25.2 to 16.8), science put a specialist in a Campus, and production took two farmland tiles off for hills. The city yields changed with the tiles. The three cities without a focus did not change.
- **Switching** from food to production, and **clearing**, worked. Both cleared cities went back to exactly the tiles they worked before.
- An unknown yield was refused with `YIELD_NOT_FOUND`.

Live-verified at T69 the same day (same game), with the `yields` param:

- **Several at once.** Food and production focused with gold ignored, science focused with food ignored, and food and gold focused with production ignored were each applied and shown in the city's "Citizen focus" line, e.g. `FOOD,PRODUCTION (ignoring GOLD)`.
- **A focus can leave the tiles as they are.** The city on food and production did not change; it already worked its best tiles for the two together.
- **Straight from focused to ignored and back** (food and gold swapped) worked in one command, and `{}` cleared both focused and ignored yields. The two cleared cities went back to the tiles they worked before.
- **A focus outweighs normal yields heavily.** With gold focused, food ignored and production normal, a city left an iron mine (4 production) for coast tiles with 1 gold: gold 7.8 to 15.6, production 20.8 to 9.1.
- **No city starved, but one stagnated.** The food surplus stayed at 0 or more in every case seen on both turns. It was exactly 0 for the city that focused science and ignored food.
- **Refusals** that sent nothing: an unknown state, a yield listed twice, an unknown yield next to a valid one, and the former `focus` param.
- Not yet seen: `FOCUS_NOT_APPLIED`.

### Faith purchase costs

Read from the game's `ProductionPanel.lua` on 2026-12-01 (`ComposeUnitForPurchase`, `ComposeBldgForPurchase`, `ComposeDistrictForPurchase`). An item is offered for faith when its `PurchaseYield` is `YIELD_FAITH` or `city:GetGold():IsUnitFaithPurchaseEnabled(hash)` / `IsBuildingFaithPurchaseEnabled(hash)` is true, and `CityManager.CanStartCommand(city, CityCommandTypes.PURCHASE, true, params, false)` passes. The cost is `city:GetGold():GetPurchaseCost(yieldIndex, hash, formation)` for units and without the formation for buildings and districts. `cities.lua` follows this.

Verified live on 2026-12-02 (Sumeria, T42, with faith purchase of civilians enabled): the listed faith costs appeared (Settler 180, Builder 55, Missionary 70), and buying a Builder with `purchase_item` and `YIELD_FAITH` charged exactly the listed 55.

Two more rules from the same panel, found when that game listed the Missionary as a producible unit with a gold cost:

- `bq:CanProduce` returns true for `MustPurchase` items (Missionary and the other religious units, worship buildings). The panel leaves them out of its build lists with `not row.MustPurchase`, so we do too and list them under "FAITH PURCHASE ONLY".
- `GetPurchaseCost(goldIndex, hash)` returns a number for any item. The panel only offers a gold price when `row.PurchaseYield == "YIELD_GOLD"`.

The exclusion test (`CanStartCommand(..., true, params, false)`) decides whether an item is shown at all; it passed for a Trader with the trade route capacity full and for a Settler in a population 1 city. The strict test (`CanStartCommand(..., false, params, true)`) decides whether it can be bought now, with reasons in `results[CityCommandResults.FAILURE_REASONS]`. The faith-only table shows those reasons. Seen live on 2026-12-02: "Your Civilization needs more Trade Route capacity." for the Trader and "This city needs at least 2 Population." for the Settler. An item that is only unaffordable fails the strict test with no reason, so `cities.lua` compares the cost with the faith balance itself.

The `PurchaseYield` rule also removed the gold cost we used to show for Ancient Walls (160): `BUILDING_WALLS` has no gold purchase yield, so it cannot be bought with gold.

### Civ and leader unique abilities

Fetched inside `build_diplomacy_query` in `src/civ_mcp/lua/diplomacy.py` and shown in the "Known Civilizations" section of the full game state. Our own civ's abilities come from `build_own_abilities_query` and appear under "Our Civilization".

Per civ, the Lua resolves:

- `GameInfo.CivilizationTraits` (`CivilizationType`, `TraitType`) and `GameInfo.LeaderTraits` (`LeaderType`, `TraitType`), then `GameInfo.Traits[traitType]` (`Name`, `Description`).
- Unique units, buildings, districts and improvements through the `TraitType` column on `GameInfo.Units`, `Buildings`, `Districts` and `Improvements`.

These column names were verified in a live game at T60. Cree, Rome and Brazil each resolved their abilities and uniques.

Notes:

- Marker traits are filtered out by requiring a non-empty `Traits.Description`.
- All lookups, agendas included, go through `_loc`, the nil-safe `mcpLocText`. Markup is cleaned by the server (see "Game text carries markup").

### Tech and civic ability text

The abilities shown in the tech and civic trees come from the sources below. See `descStrFor`, `buildUnlocks` and `awardsByCivic` in `src/civ_mcp/lua/tech_civics.lua`.

1. **The `Description` field** on `GameInfo.Technologies` and `GameInfo.Civics` rows. This is the authored prose and covers almost all ability text, for example "Allows Builders to embark." (Sailing) and "Allows clearing of Marsh, and harvesting of Bananas." (Irrigation). Do not hand-build clear and harvest text from `Features.RemoveTech` and `Resource_Harvests.PrereqTech`; `Description` already contains it. Its markup is cleaned by the server.
2. **Unlockable items.** The canonical API is `GetUnlockablesForTech` and `GetUnlockablesForCivic` in `Base/Assets/UI/TechAndCivicUnlockables.lua`. That file has no `include()` calls, so it is usable from InGame. It matches `PrereqTech`/`PrereqCivic` or `InitiatorPrereqTech`/`InitiatorPrereqCivic`, and covers governments, policies, buildings, districts, units, improvements, projects, resources and diplomatic actions. Diplomatic actions use `InitiatorPrereqCivic`, for example Joint War from Foreign Trade and Alliance from Civil Service. Skip `DiplomaticActions` rows with a nil `Name`; they are alliance subtypes.
3. **Envoy awards.** `GameInfo.CivicModifiers` joined to `GameInfo.Modifiers` where `ModifierType == "MODIFIER_PLAYER_GRANT_INFLUENCE_TOKEN"`. The count is the `Amount` argument in `GameInfo.ModifierArguments`. This is the only modifier type the civic tree draws as its own icon.
4. **Governor titles.** The same join with `ModifierType == "MODIFIER_PLAYER_ADJUST_GOVERNOR_POINTS"` and the `Delta` argument. The tree shows no icon for these, but we surface them. Thirteen civics grant one.

Governments and policies are unlocked only by civics, never by techs.

### Future-era civics and techs have no static prerequisites

Verified from InGame at T85 on 2026-11-30. Five of the six future-era civics have no rows in `GameInfo.CivicPrereqs` (only `CIVIC_FUTURE_CIVIC` does), because their prerequisites are randomized per game. A static prerequisite check therefore reads them as available from turn 1. Ask the engine instead: `GetCulture():CanProgress(index)` and `GetTechs():CanResearch(index)` return false for them, and `IsCivicRevealed(index)` / `IsTechRevealed(index)` return false until the engine reveals them. `tech_civics.lua` uses these.

Relevant game UI source files, under `Base/Assets/UI`: `TechAndCivicSupport.lua`, `TechAndCivicUnlockables.lua`, `Screens/TechTree.lua` and `Screens/CivicsTree.lua`.

## Before the first city

Seen in the game state output of a turn-1 game before the settler had settled (reported 2026-12-07). The fixes below were verified live the same day through `get_full_game_state` (Spain, T1, settler not settled). On a later save (Maya, T85) the Policies section was unchanged with both slots filled, and `change_government` to Classical Republic reported "!! 3 slot(s) EMPTY" for its three new slots.

- **Turns to research are -1.** `GetTurnsToResearch`, `GetTurnsLeft` and `GetTurnsToProgressCivic` give -1 while there is no science or culture income. `tech_civics.lua` prints "no science yet" / "no culture yet" for a negative value and does not flag such an entry with "GRAB THIS".
- **The starting government has two slots and no cards.** The first policy cards come with Code of Laws, so `policies.lua` only warns about empty slots once `HasCivic(CIVIC_CODE_OF_LAWS)` is true. This assumes that no slot is un-fillable after that civic.
- **`GetCapitalCity()` is nil.** The Domination block of the Victory Progress section does not use it: it looks for original capitals among each player's cities, and shows "no city" for a player that has none.

## Victory progress

Read on 2026-12-23 from the game's `WorldRankings.lua`, `WorldRankings_Expansion2.lua`, `Expansion2_Victories.xml` and `Expansion2_Projects.xml`. Used by `lua/victory_progress.lua`.

Run live at T48 on 2026-12-23 (Cree, Quick speed, five major civs, one of them unmet) through `get_full_game_state`: every block printed without an error, with 33.5 light years, a turn limit of 330, the four Gathering Storm projects with their missing techs, and the disabled Diplomatic victory left out. The numbers have not been compared with the World Rankings screen. Not yet seen: a finished, running or startable space project, light years travelled, captured capitals, a founded religion, cultural dominance, any visiting tourists, and the Diplomatic block.

- **The science victory points are light years.** `GetScienceVictoryPoints()` stays 0 until the Exoplanet Expedition is launched, then grows by `GetScienceVictoryPointsPerTurn()`: 1 for the expedition and 1 for each completed laser project. So it does not tell which projects are done; `GetStats():GetNumProjectsAdvanced(projectIndex)` does.
- **The light years needed are not always a whole number.** `GetScienceVictoryPointsTotalNeeded()` gave 33.5 in an agent's game. That fits 50 (`SCIENCE_VICTORY_POINTS_REQUIRED`) times the 67% cost multiplier of Quick speed. Parse it as a float.
- **Gathering Storm has four space projects**: Earth Satellite, Moon Landing, `PROJECT_LAUNCH_MARS_BASE` and Exoplanet Expedition. It deletes the three Mars projects of the base game.
- **The culture target** on the screen is each civ's `GetTouristsTo()` against the highest `GetStaycationers()` of the civs outside its team, plus one. `IsDominantOver` compares only the tourists from one civ with that civ's domestic tourists.
- **The screen loops with `ipairs(Players)`** for the culture target and the converted civs. Whether that includes player 0 is not known. If it does not, the screen's numbers leave out the human and differ from ours, which count every major civ.
- **The turn limit** is `Game.GetMaxGameTurns()`, 330 by default on Quick speed.
- **Military strength** is `GetMilitaryStrengthWithoutTreasury()` on the screen and in the diplomacy ribbon. The Victory Progress and Known Civilizations sections use it too, and gave the same numbers live at T49. `GetMilitaryStrength()` was higher for every civ at T48 (Cree with 213 gold 101 against 84, Sweden 84 against 81, Brazil 111 against 108, Kongo 30 against 29). By its name the difference comes from the gold in the treasury; how it is calculated is not known.
- **Unmet civs are on the screen** without a name but with their numbers, so the section lists them as "Unmet civ".
- **There is no demographics panel** in the game's UI files. The Demographics block was removed, as it showed totals that included unmet civs.
