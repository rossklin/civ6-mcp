# Agent instructions
## About the project
This is an mcp server that allows agents to connect to a live game of Civ 6 through the debugging interface in order to play the game. The main entry point is src/civ_mcp/server.py.
## Testing
To run the full test suite, target the tests directory, otherwise it will run other files with test in name that are not intended to be tests.
Powershell: uv run python -m pytest .\tests -q 2>&1
Or bash equivalent.
Do not run the tests again after changes that only touch documentation, they are not tested.
## Live testing
After implementing the solution and running the test suite, we should also live test the code. We always do this by restarting the server and testing the actual tools as written, rather than printing lua snippets into run_lua. The human is responsible for starting the game and mcp server, ask them if the mcp tools are not connected in your session. When live testing you can ignore the turn timer, it won't actually do anything. You do not need to follow the manager + turn agent structure, you can claim a seat and call tools yourself. However when calling get_full_game_state you should always use a sub agent to avoid filling up your context, unless explicitly asked to do otherwise. Also you can safely assume that the game state is disposable when asked to live test, unless explicitly told otherwise.
## User interaction
Do not use the AskUserQuestion tool, just ask the question in plain text. Its popup blocks the user from reading the chat.
## Editing files
Edit files with the built-in Edit/Write tools, even for large block replacements. Never use a Bash, PowerShell or Python script that performs the replacement: a script triggers a permission prompt where the user has to read code, while an Edit shows as a reviewable diff. Keep shell use for running things (tests, git).
## Changing files outside the workspace
Always type the complete literal absolute path. Never use env-var expansion (`$env:TEMP`), `~` or wildcards, because the user cannot see what they expand to. First show a read-only listing with literal paths, then change by spelled-out name.
## Memory and documentation
Do not use Claude auto-memory in this project; it is disabled because it is not transparent to the user. Record working instructions in this file, and durable facts about the project or game engine in docs/engine-and-project-notes.md.
## Engine and project notes
Read docs/engine-and-project-notes.md before working on Lua, diplomacy, combat outcomes, end-turn logic or the tuner connection. It records live-verified engine behavior, such as which Lua context has fresh state, the diplomacy session recipe and nil-returning APIs.
## General direction
This project previously had different modes but is now only focused on the handoff mode. The human starts, saves and loads games through the game's own UI; the server and agents never launch, save, load or kill the game.
## Code design patterns
The project has a legace of some bad design patterns, notably:
- duplicate definitions, especially between blocks of inlined Lua code
- defining a output / parser / model / narrator for all lua calls even when the model is not used and a simple formatted output would solve the problem
- home made implementations attempting to recreate game mechanics, when there actually exists a game engine function we can call to get the correct result.
When updating or adding functionality, prefer solutions that simplify and use better design patterns, even if this requires some restructuring. 
## Developing Lua code in this project
All new Lua code should use the Lua template file structure, never Lua inlined as a Python f-string (the older inline builders are legacy):
- Add a Lua template file in src/civ_mcp/lua
- In a python file in src/civ_mcp/lua add a builder function that loads the lua using load_lua_template from civ_mcp.lua._helpers
- The python function can call replace to set values of template parameters for the Lua code
- It is OK that template parameters in the Lua code trigger an IDE diagnostics error
## Adding or changing a game command
A command of execute_commands is a method of GameState marked with @command (src/civ_mcp/commands.py). The executor treats them all alike, so a command that needs a mailbox or the managed civs takes them from self.shared rather than being handled in server.py. The game carries an order out a few frames after the script that sends it, so a command must never check its own order in that same script, and never poll for the result itself:
- Write the command as one Lua template with two local functions: start() checks the command and sends the order last, report(before) describes the result. src/civ_mcp/lua/command_start.lua documents the contract, set_research.lua is a short example.
- The GameState method is normally one call to run_command (src/civ_mcp/command_runner.py), which waits until the game shows the result before it runs report().
- Look up units and cities with mcpOwnUnit and mcpOwnCity from command_common.lua, which check the id.
- Report failure when the order had no effect. Do not report success just because it was sent.
- A command that cannot work this way, because it waits for another player's answer, is marked with @command(sync_after=True) so that the executor waits after it.
- Add the command to the table in tests/test_commands.py and describe it in src/civ_mcp/INSTRUCTIONS.md, with an example: a test checks that the examples there are valid commands.
## Agent input and Lua injection
Everything an agent sends is untrusted, and anything interpolated into Lua source can become code. Keep these rules when adding or changing a command:
- Params of execute_commands are checked against the type annotations of the command method (src/civ_mcp/commands.py), and a str may only contain letters, digits and underscores. So annotate every parameter of a new command method.
- Annotate a param that needs free text as FreeText (civ_mcp.lua._helpers). Its value then arrives as a FreeText object, not a str: call .quoted() to embed it in Lua and .raw() for anything that is not Lua. Lua builders that take free text should require a FreeText argument.
- A tool that takes a string outside execute_commands must also embed it with lua_quote.
- run_lua only works while it is switched on in the server window (off at every start). Ask the human to switch it on if you need it.
## How to read files
Bash and PowerShell tools for reading are disabled so use the file read tools like glob, grep and read instead.
## Reading the Civ 6 source code Lua files
To develop code that interacts with the game engine you may need to look at the game's actual source code. The Civ 6 files are in: 
C:\Program Files (x86)\Steam\steamapps\common\Sid Meier's Civilization VI\
with the Lua UI files in
C:\Program Files (x86)\Steam\steamapps\common\Sid Meier's Civilization VI\Base\Assets\UI
## Note on error handling
The previous owner of this project had a tendency to ignore errors and unexpected code behavior. Going forward we should try to always log errors and warnings instead.
## Ask before implementing
Generally when the user asks a question or indicates an issue, you should present a plan and check in with the user before you start implementing.
