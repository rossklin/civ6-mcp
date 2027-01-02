# Command refactoring plan

Plan for moving every command of `execute_commands` onto one shared runner. Written 2027-01-02, after the runner and `move_unit` were finished (commit `a5a66a3`). It is meant to be enough to continue from in a new session.

Before you start, read: "Which context has fresh state" in [engine-and-project-notes.md](engine-and-project-notes.md), with the measurements behind this design.

## Status

| Stage | State |
|---|---|
| Probes of the sync mechanism | Done |
| Runner, and `move_unit` on it | Done, tested live, committed |
| Steps 1 to 7, and the code clean-up of step 8 | Implemented, unit tests pass, committed (`89e607b`) |
| Live test of everything | Under way, see "Results so far" |
| The rest of step 8 | After the live test |

## Live test list

Settled by the implementation: the executor syncs after the commands of step 6 and `skip_unit` (`@command(sync_after=True)`); `skip_unit` keeps its behaviour; map tacks need no sync.

Added on request of the project owner: every command, the mailbox ones included, is a `GameState` method marked with `@command`. They reach the mailboxes through `SharedState`. Params are checked by their type annotations (`commands.py`), one bad command refuses the whole batch, and each command closes its own leader screen as soon as it is up.

| Try | Look for |
|---|---|
| A few turn starts, one with a wonder popup | `UI sync: the contexts agree` in the server log. If it never says they differ, delete `_check_echo`, `sync_snapshot.*` and `snapshot_differences` |
| Two attacks on one target in a batch; ranged and melee; a city strike | Right HP, `NO_ENEMY` after a kill |
| A melee attack without enough movement, then another command for the same unit | The order is cancelled, the unit keeps its moves |
| Attack a city and `resolve_city_capture` in one batch | If it works, drop the sentence in `INSTRUCTIONS.md` that says it does not |
| `set_city_production`: a unit, a district, a wonder, a repair, an invalid tile | No refusal of something the game would build; the queue kept after a refusal |
| `set_research`, `set_civic`, also a locked one | Changed in the UI; `NOT_AVAILABLE` |
| `set_policies` with and without the money for it | `CANNOT_AFFORD_UNLOCK` and nothing charged |
| `found_city`, then commands for the new city in the same batch | The city is described; the screen is not left hidden |
| `purchase_item`, `purchase_tile`, `set_city_focus` | The result matches the next game state |
| `unit_action`: improvement, promotion, chop, fortify, upgrade, auto-explore, delete | No false `NOT_BUILT` or `NOT_PROMOTED` |
| `skip_unit` and then another command for that unit | The second one sees 0 moves |
| War, a denouncement and a trade with a built-in AI civ | The leader screen closes by itself and does not come back; `No leader screen came up` in the log means it took over 2 s or never came |
| Friendship, delegation and a trade between two managed civs, and with the human | Filed in the mailbox, answered and executed as before |
| `send_message` to the human and to an agent | Delivered as before |
| A batch with a misspelled param | Nothing executed, the param is named |
| Governors, envoys, levy, government, pantheon, religion, great people, trade route, great works | No false failure |
| A batch that mixes messages, trades and orders | Output in the order given |
| The server log after a batch | Whether anything still arrives under "After the batch:". If not, remove `_FEEDBACK_SETTLE_SECONDS` |

### Results so far

Played on 2027-01-02, T122 to T126 of the Maya save, with the human as the Cree.

**Worked:** city strikes, ranged and melee attacks, a kill with a capture, `NO_ENEMY`; an attack on a target out of reach; research and civics; policies (refused, paid and free); production (unit, building, wonder, district, project, continued items); tile and unit purchases; citizen focus; farm, repair, promotion, formations, fortify, auto-explore, delete; recruiting a Great Person; moving a governor; a trade route; trade, counter-offer, friendship refusal, denouncement and surprise war with built-in AI civs; peace, trades, delegations and friendship with the human in both directions; messages; a refused batch.

**From the server log:** the two contexts agreed at all 9 checks, 3 of them after a popup was closed (none was a wonder popup). No command timed out, and `No leader screen came up` never appeared. No batch had an "After the batch:" section.

Played on 2027-01-02, T111 to T112 of a save with two agents (Cree P2, America P3) and the human as Sweden.

**Worked:** a melee attack with too few moves left (order cancelled, the unit attacked another target with the move it kept); an attack on a city, its capture and `resolve_city_capture` in one batch; `found_city` and commands for the new city in the same batch; chop; upgrades; spreading religion; moving and swapping great works, and a trade of one; recruiting and buying Great People, and activating an Admiral, an Engineer and a Scientist; envoys, two levies and war on a city-state; a governor sent to a city-state; appointing and promoting a governor; changing government; an embassy with a built-in AI civ, and with the human; deals, refusals, messages and an embassy between two agents. For the city capture, Kwila's HP and the attacker's moves were set with `run_lua` first, and the governor points were given the same way.

**From the server log:** a wonder finished in the middle of a batch. Its popup held the event queue, the runner closed it after 4 s, and the command reported after 6.1 s. The commands behind it ran normally.

**Not tried:** a turn start with a wonder popup; pantheon and founding a religion; `choose_artifact`.

**To fix when the testing is done:**

1. War declarations (`build_send_war_declaration.lua`) check only `CanDeclareWarOn`, which ignores the war type, and print "now at war" without looking. `DECLARE_FORMAL_WAR` right after a denouncement reported a war that did not exist. Check the type with `IsDiplomaticActionValid`, as the game's `DiplomacyStatementSupport.lua` does, and report from `IsAtWarWith`.
2. `INVALID|unknown` from the diplomacy validity check: name the obvious causes (at war, already has a delegation).
3. Optional: `bind_params` reports only the first problem of each command.
4. An embassy accepted right after a deal in the same batch fails with `prime failed: NO_SESSION` (reproduced twice; it works on its own). A carried out deal leaves a session open, and `build_diplo_open_step` closes it and opens the new one in the same script, so the new one is lost too. Close the old session in its own step and wait until it is gone. Friendship and delegation use the same code.
5. Once we see a turn start with a wonder popup, remove _check_echo.
6. Check proposals to an agent when they are sent too, not only when they are accepted: a friendship proposal to an ally was filed. The same for alliances: a second Cultural alliance was filed and only found impossible when the human opened it.
7. `found_city` answers with the tooltips of every production option, which fill the result limit, so the new city's own options are cut off. Leave the tooltips out.
8. Remove the wait and the second feedback read after a batch (`_FEEDBACK_SETTLE_SECONDS`), agreed with the project owner.
9. Drop the sentence in `INSTRUCTIONS.md` that `resolve_city_capture` cannot be in the same batch as the attack.
10. `HandoffKeeper` takes a status query without a reply as "the hook is missing" and installs everything again. When the game froze for 70 s at the end of the human's turn, this sent 36 scripts into a game that did not answer. Treat no reply as unknown and try again later. The freeze itself was not caused by a command: the game ran none of ours from its start (Lua.log has no output of the commands 5367 to 5402).

## The problem

Commands request changes in InGame, GameCore carries them out a few frames later, and InGame shows the result later still (up to 1.3 s after an attack). Each command had its own way to check, order, wait, clean up and report, and many get a step wrong. In a batch, a command could also check its conditions, or pick its target tile, from the state before the previous command.

## The design

A command is one Lua file with two local functions, both run in InGame:

- `start()` checks the command and sends the order last. It returns a table describing the state before the order, or `nil, "CODE|message"` when it refuses.
- `report(before)` runs once the order is done and InGame is up to date. It returns the text for the agent, or `nil, "CODE|message"` when the order failed.

Neither prints. `run_command` in `command_runner.py` does the rest:

1. It runs `start()` and, in the same script, sends a numbered **marker** request. GameCore handles requests in the order they were sent, so when it reaches the marker the order is done.
2. GameCore's marker listener sends an **echo** to InGame, through the same event queue as the changes. When the echo arrives, InGame shows them.
3. It polls until the echo is there, then runs `report()`.
4. With no echo after 4 s it closes popups and diplomacy sessions once and waits up to 6 s more. If that fails it raises `CommandSyncError`, and `execute_commands` stops the batch and lists the other commands as `NOT RUN`.

| File | Role |
|---|---|
| `src/civ_mcp/command_runner.py` | `run_command`, `CommandSyncError`, timeouts |
| `src/civ_mcp/lua/command_start.lua` | Runs `start()` and sends the marker; documents the contract |
| `src/civ_mcp/lua/command_report.lua` | Polled; runs `report()` once the echo is there |
| `src/civ_mcp/lua/command_marker.lua`, `command_echo.lua` | The two listeners, installed by `handoff.install_command_sync` |
| `src/civ_mcp/lua/command_sync.py` | Builders for these scripts |
| `src/civ_mcp/lua/build_move_unit.lua` | The example to follow |
| `tests/test_command_runner.py` | Runner and batch tests with a fake connection |

### Decisions

- **Sync after every command, not once per batch.** The first idea was to send all orders and poll once. It was dropped because checks and target tiles would still come from old state, the engine drops bad orders without a reason, and results could not be told apart. A move costs about 0.2 to 0.4 s, a melee attack about 1.3 s.
- **On a sync timeout: clear popups once, then stop the batch.** Decided by the project owner, who also plans to install a mod that disables the blocking popups.
- **No comparison of the two contexts.** The echo waits behind every earlier change in the event queue, so it covers all of them, not only the values one thinks of comparing. `settle_ui`, which still compares, moves to the echo in step 1.
- **Python methods stay on `GameState`**, because `command_executor` validates parameters against their signatures. A converted method is normally one call to `run_command`.

## Steps

Kept as written before the implementation, as the reasons behind it. See "Status" for what is done.

### 1. A shared sync, used by `settle_ui` and unconverted commands

Write one function that sends only a marker and waits for its echo. It has two users.

**`settle_ui`** (`ui_sync.py`, used by `wait_for_turn` and `get_full_game_state`). Agreed with the project owner: replace the comparison of gold, moves, population and so on with the echo. It then does this:

1. Ask GameCore whether the seat is on turn, and do nothing if not. InGame must not be queried while other players move.
2. Call `dismiss_popup` once. It repeats by itself until no popup is left, so popups are not closed again later.
3. Send the marker and wait for the echo, up to the time limit.
4. With no echo, log it with the popups that were closed, and return that InGame is behind. `get_full_game_state` then puts its warning on top of the state. The warning can no longer list the values that differ.

Points to watch:

- **Missing listeners** (just after a save load) must lead to a log line and the warning, not to an error. `settle_ui` never raises.
- **The lock.** `settle_ui` holds `conn.end_turn_lock` throughout and `_clear_screens` in `command_runner.py` takes the same lock, so calling one from the other would deadlock. Keep the shared function free of both the lock and the popup handling.
- **Test at a turn start first.** The echo has only been tried in the middle of a turn. GameCore may still be making turn-start changes when it reaches the marker, and the echo does not cover what comes after it. Keep the comparison next to the echo for a few turn starts, at least one with a wonder popup, and log what still differs once the echo is there. If nothing does, delete the comparison: `sync_snapshot.lua`, `sync_snapshot.py`, `snapshot_differences` and their tests.

**Commands that are not converted yet.** Only converted commands wait, so a `move_unit` right after an unconverted command can still see old state. Proposal: `execute_commands` calls the sync after each unconverted command, and treats a timeout like one of a converted command. That closes the gap for all commands at once, and the commands in step 6 need it anyway. Presented to the project owner, not decided yet.

### 2. Let `report()` send a follow-up order

`move_unit` did not need this, `attack_unit` does: a refused melee attack stays queued and has to be cancelled, and the cancel has to be confirmed. Proposal: `report()` can send another order and return a result that says "call me again", together with a new `before` table. `command_report.lua` then sends the next marker, and the runner waits for its echo and calls `report()` again. Limit the number of rounds.

Do not add a "not ready, ask again" result unless a command proves to need it. After the echo InGame has been up to date in every case seen.

### 3. `attack_unit` and `city_attack`

- Take the HP before and after in Lua, in InGame, with the shared rules in `attack_rules.lua`. Report only the target that was engaged: what else stands on the tile may be hidden from the player.
- Look the target up by owner and unit id afterwards, and check the id that comes back (see "Unit lookups resolve an id by its low bits"). A dead unit can still be returned with x = -9999.
- Keep these outcomes: damage and kills on both sides, walls and garrison, captured city, captured civilian, displaced civilian, charge that stopped short, attack still queued (with the reason), nothing happened.
- Reuse the zone of control finding. An attack is still allowed from inside one.
- A melee attack across a river stayed queued in a probe although the unit showed 2/2 moves. The unit had been placed by script, so check this with a normal one.
- When both are converted, delete `attack_outcome_query.lua`, `capture_outcome_query.lua`, `pending_attack.lua`, `targetGoneError` with its `present_targets` parameter, and the Python that goes with them (`_read_combat_state`, `_await_combat`, `_cancel_pending_attack`, `_format_attack_outcome`, `_format_pending_attack`, `_extract_captured_type`).

### 4. Commands with known bugs

| Command | Problem | What to do |
|---|---|---|
| `set_research`, `set_civic` | The engine ignores our request: we send the row index without an insert mode. They only work through a fallback that writes GameCore directly. | Send the type's hash and `PARAM_INSERT_MODE = PlayerOperations.VALUE_EXCLUSIVE` (verified live). Remove the fallback. Keep the code that dismisses the "choose research" notification. |
| `set_policies` | Unlocking is charged even when we cannot pay: 195 gold with 11.71 in the treasury left -183.29. The result is never checked. | Refuse when `GetCostToUnlockPolicies()` is more than the treasury. Report from `GetSlotPolicy`, which showed the change in InGame in the probe. The commented-out check in `game_state.py` can go. |
| `send_envoy` | The check never runs: it looks for `OK:`, which `_action_result` has already removed. | Compare the envoy tokens before and after. |
| `found_city` | One early read. On a miss it sends the order a second time. | One order, then look for the city in `report()`. Review whether the raw `DiplomacyActionView_ShowIngameUI` event is still needed. |
| `set_city_production` | One early read can give a false `SILENT_FAILURE`. It sends the order even when the start check fails, and that clears the city's queue if the engine drops the item. | Read the queue in `report()` (`GetCurrentProductionTypeHash` in InGame; `CurrentlyBuilding` exists only in GameCore). Find out whether the start check can still be wrong after a sync. If not, refuse. A district on an invalid tile fails it for a good reason (see "Which production items can be started" in the engine notes). |

### 5. The other engine commands

**Report success without checking the result.** Each needs a real `report()`:

- `purchase_item` (gold or faith spent, unit or building there), `purchase_tile` (tile owner; it also has no engine check before the order)
- `make_trade_route`, `choose_pantheon`, `found_religion` (several requests in one script; they should run in order)
- `appoint_governor`, `recruit_great_person`, `patronize_great_person`, `reject_great_person`
- `resolve_city_capture` (the city may be gone afterwards)
- `unit_action` (see below), `skip_remaining_units`

**Poll by themselves today**, so mostly a matter of moving the check into `report()`: `promote_governor` (one early read), `assign_governor`, `change_government`, `set_city_focus`, `move_great_work`, `choose_artifact`, `levy_military`, and war and peace with a city-state.

Points to watch:

- **`unit_action`** covers many actions. Start with a general report (position, moves, charges, still on the map) and add specific ones only where they help. Its separate polling for auto-explore can go: the unit moved in one step in the probe.
- **`skip_unit`** writes GameCore directly with `FinishMoves` and uses up the movement. The native Skip Turn request leaves the movement. Whether the echo covers a direct GameCore change has not been tested. Decide which behaviour we want; the agent instructions describe the current one.
- **`found_city` and `change_government`** add the text of another query (the new city, the policy slots). Keep that as a second query in Python after `run_command`.
- **`resolve_city_capture`** may work in the same batch as the attack once both wait. `INSTRUCTIONS.md` says it does not; update it if that proves true.

### 6. Commands that wait for something else

These wait for an AI's answer, a screen or the player configuration, not only for GameCore. They keep their Python flow and end with the sync from step 1:

- `send_diplomatic_action`, `propose_trade`, `propose_peace` and `form_alliance` toward AI civs
- accepting a mailbox deal or a diplomacy proposal (`server.py`)
- `place_map_tack`, `remove_map_tack` (the pins are player configuration; they may need no sync)

`_cleanup_diplo_screen` and `_cleanup_war_diplomacy` close the leader screen in background tasks 2 s and 8 s later, possibly in the middle of other commands. Waiting for them instead would be cleaner. The 8 s let the human see the war animation, so ask before changing that.

### 7. Run batches in the order given

`server.py` runs messages, mailbox commands and trade checks before everything else in the batch. Handle them in the same loop as the other commands. A stopped batch must then also stop those. Update the line in `INSTRUCTIONS.md` that says their output is ordered separately.

### 8. Clean up

- Remove `_action_result` and the builders, parsers, models and constants nobody uses any more.
- Check whether the feedback log is complete when the echo arrives. If so, the 0.3 s wait at the end of a batch (`_FEEDBACK_SETTLE_SECONDS`) can go.
- Add the command pattern to "Developing Lua code in this project" in `AGENTS.md`, if the project owner agrees.
- Move what is still useful from this file to the engine notes and delete it.

## Converting one command

1. Move its Lua into a template file if it is still an f-string. Write `start()` and `report()`. Keep the texts agents see, unless they are wrong.
2. Send the order as the last thing in `start()`: an error after it would leave the order without a marker.
3. Use `Game.GetLocalPlayer()` as written, since the connection replaces it with the seat's player id. Embed strings with `lua_quote`.
4. Reduce the Python method to `run_command(self, lq.build_...)`. Delete its polling, parsing and follow-up query, and their tests.
5. Add tests for what Python still does. There is no Lua runtime in the tests, so the Lua is only proven live.
6. Run the test suite, then test live through `execute_commands`, including a refusal and two dependent commands in one batch.
7. Record what was verified, and what was not yet seen, in the engine notes. Update `INSTRUCTIONS.md` if the output changed.

## Live testing

- **Setup.** The human restarts the MCP server, switches on `run_lua` and then lets the agent session connect: the tool list is read on connect, so the order matters. Restarting ended the turn once, so the save may need a reload. Claim the seat again after every restart.
- **The save used so far:** T122, Maya (P1), at war with the human's Cree (P0). It has enemy Men-at-Arms next to Uxmal at (18,15) and (18,16), a barbarian at (21,23), two builders and 171 gold. It has no settler and no city-states, and all civs have met.
- **Still needed:** saves with a settler, city-states and envoys, governor points, a free trader, a Great Person, a pending pantheon or religion, and an unmet civ within a scout's reach.
- **Useful GameCore calls** through `run_lua`: `UnitManager.PlaceUnit(unit, x, y)`, `UnitManager.ChangeMovesRemaining(unit, n)`, `city:GetBuildQueue():FinishProgress()` (finishing a wonder opens a real popup), `player:GetTreasury():ChangeGoldBalance(n)`. Restoring moves does not clear the zone of control flag.
- **Forcing a sync timeout:** `LuaEvents.MCP_CommandEcho.Remove(__MCP_command.listener)` in InGame, and `.Add` with the same listener afterwards.
- **Timing:** the runner logs the time of every command in the server window.

## Not verified

- The marker and echo for founding a city, envoys, governors, a government change, trade routes, religion, great people, great works, diplomacy and deals. The order of requests was verified for unit, city and player operations, city and unit commands, and policy changes.
- The echo at the start of a turn, and whether it covers changes made directly in GameCore.
- Whether the leader screen of a first meeting delays the echo. The screen of a kudo session did not.
- `move_unit` capturing or displacing a civilian, and a unit that dies on the way.
