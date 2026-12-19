# civ6-mcp

An MCP server that lets LLM agents play full games of Civilization VI.

Connect any MCP-compatible client — Claude Code, Codex, Gemini CLI, or your own — to a running Civ 6 game. The agent reads game state, moves units, manages cities, conducts diplomacy, and ends turns, all through the game's own rule-enforcing APIs. No cheats, no vision model required.

<!-- TODO: Add screenshot or GIF of agent playing -->

## Capabilities

76 tools covering the full gameplay loop:

- **Units** — list, move, attack, fortify, found cities, build improvements, promote, upgrade
- **Cities** — inspect, set production, purchase units/buildings with gold, manage focus
- **Map** — explore terrain, resources, fog of war; get settle and district placement advice
- **Research** — browse tech and civic trees, set research targets
- **Diplomacy** — relationships, modifiers, delegations, embassies, alliances, peace deals
- **Trade** — propose and respond to deals, manage trade routes and destinations
- **Government** — swap policy cards, change governments, choose era dedications
- **Governors** — appoint, assign to cities, promote
- **Religion** — found pantheons and religions, select beliefs, track spread
- **Great People** — recruit, patronize, reject
- **World Congress** — vote on resolutions, manage diplomatic favor
- **Victory** — track progress across all victory conditions

Starting, saving and loading games is left to the human, through the game's own menus.

Every turn, `end_turn` takes before/after snapshots and reports what happened: units damaged, cities grew, production completed, threats spotted near your cities.

## Quick start

### 1. Configure Civ 6

Enable the FireTuner debug interface and configure recommended settings:

| Setting | Value | Why |
|---------|-------|-----|
| **Tuner** | Enabled | Required — opens the TCP debug port the MCP server connects to. Disables achievements. |
| **Auto End Turn** | Disabled | The agent controls when turns end. Auto-end interferes with the blocker resolution flow. |
| **Windowed mode** | Recommended | Lets you watch the game while the agent plays. |

**Windows:** All three settings are available in the in-game Options menu. The Tuner setting appears as "Tuner (disables achievements)" under gameplay options.

**macOS:** The Tuner setting is not exposed in the menu. Edit `AppOptions.txt` directly and set `EnableTuner 1`:

```
~/Library/Application Support/Sid Meier's Civilization VI/Firaxis Games/Sid Meier's Civilization VI/AppOptions.txt
```

**Linux:** Same as macOS — edit `AppOptions.txt` directly and set `EnableTuner 1`:

```
~/.local/share/aspyr-media/Sid Meier's Civilization VI/AppOptions.txt
```

<details>
<summary><strong>Windows: additional setup</strong></summary>

**Install the Civ 6 SDK** — the tuner server is part of the SDK, not the base game:
1. In Steam, go to Library → filter by Tools
2. Find and install "Sid Meier's Civilization VI SDK"

**Important notes:**
- Close `FireTuner.exe` (the SDK's GUI tool) before running civ6-mcp — the game only allows **one** tuner connection at a time
- Do **not** run from WSL — the network bridging between WSL2 and Windows is unreliable and the tuner server locks up after failed connections
- If the connection fails, **restart the game** — the tuner often hangs after a bad handshake and won't recover until the process is recycled
</details>

<details>
<summary><strong>Linux: additional notes</strong></summary>

- The **native Linux port** is required — the FireTuner debug interface is built into the native binary. Proton/Wine builds do not expose it.
- The game runs as a single `Civ6` process launched via Steam Linux Runtime (scout-on-soldier).
</details>

Restart Civ 6. The game will listen on TCP port 4318 for connections.

### 2. Install

```bash
git clone https://github.com/lmwilki/civ6-mcp.git
cd civ6-mcp
uv sync
```

### 3. Test the connection

With Civ 6 running and a game loaded:

```bash
uv run python scripts/test_connection.py
```

You should see a successful handshake and a list of Lua states (GameCore_Tuner, InGame, etc.).

### 4. Start the server

You keep playing yourself (as P0) and agents run rival civs in the same
single-player game. Start a game with one major civ per agent plus your own,
then open the server window:

```bash
uv run civ-mcp
```

Once the game is loaded, press **Connect**. The server installs its hooks in
the running game, and the window shows whether each one installed, and lists
the major civs. Select a built-in AI civ and press **Make managed** to give it
to an agent; **Return to built-in AI** does the reverse. Each managed civ shows
whether an agent has claimed its seat, and **Release seat** frees a seat whose
agent has lost its token. The **Allow run_lua** switch (off at start) lets
agents run arbitrary Lua, for development only. Closing the window gives the
game back to you.

This serves MCP over HTTP at `http://127.0.0.1:8765/mcp` (change it with
`CIV_MCP_HTTP_HOST` and `CIV_MCP_HTTP_PORT`). A shared game needs one server
process for all the agents, because the game's debug port accepts only a
single client — a second `civ-mcp` process is refused outright.

### 5. Connect your agents

Point each MCP client at the running server rather than letting it start one.
The repo's `.mcp.json` does this, as does [`docs/mcp-http.json`](docs/mcp-http.json),
which you can copy into each agent's working directory:

```json
{
  "mcpServers": {
    "civ6": { "type": "http", "url": "http://127.0.0.1:8765/mcp" }
  }
}
```

Don't configure a client to launch `civ-mcp` itself (`"command": "uv"`): each
agent would then spawn its own private server and fight over the game's debug
port, while the server you started sits idle.

Each agent calls `claim_seat(player_id=N)` to take its civ and gets a seat
token back, which it passes as `seat_token` in every other tool call. A manager
agent can claim several seats and give each token to a sub agent. An agent plays
only on its own turn — the server hands the human slot from civ to civ at each turn
boundary and refuses any write from a civ that is not on the clock. Between its
turns an agent can still read the map and plan, then call `wait_for_turn()` to
pick up its next turn with a report of what changed. You play normally in the
game window; it pauses on each agent's turn while it thinks.

Note that agents can see your empire — fog of war is not enforced
across seats. See [Human vs Agent](docs/human-vs-agent.md) for the design, the
configuration options, and what is still unverified.

## How it works

```
MCP clients (one per agent)
    |  HTTP :8765 (streamable-http)
    v
MCP Server (Python)    <- 70+ tools
    |
    |  Generates Lua code at runtime
    |  TCP :4318
    v
Civilization VI        <- Game is the TCP server
```

The server maintains a persistent TCP connection to Civ 6 via the FireTuner debug protocol. It generates Lua code, executes it inside the game's two Lua VMs (GameCore for reading state, InGame for issuing commands), parses the output, and returns narrated text to the LLM.

### Profiling slow tools

To find out whether a slow tool is slow in the game engine or on the Python side, start the server with `CIV_MCP_PROFILE=1` (requires `pip install civ6-mcp[profiling]`, or plain `pyinstrument`). Two things happen:

- Every tool call is profiled with [pyinstrument](https://pyinstrument.readthedocs.io/) (await-aware, so time blocked on the tuner socket is attributed to the tool that spent it) and written to `~/.civ6-mcp/profiles/<timestamp>-<n>-<tool>.html`. Set `CIV_MCP_PROFILE_DIR` to relocate.
- Every Lua command logs its latency at INFO — `engine=` is the send→sentinel round-trip inside the game, `total − engine` is fixed protocol overhead. Without the flag these lines log at DEBUG, and only slow commands (>1s engine time) surface at INFO.

The repo includes an [AGENTS.md](AGENTS.md) playbook (symlinked as `CLAUDE.md` for Claude Code) with detailed instructions for agents: turn loop, combat, diplomacy, common pitfalls. [docs/engine-and-project-notes.md](docs/engine-and-project-notes.md) records the FireTuner protocol and the engine API quirks discovered along the way.

## Requirements

- **macOS, Windows, or Linux** with Civilization VI (Steam version, Gathering Storm DLC)
- **Python 3.12+** with [uv](https://docs.astral.sh/uv/)
- An **MCP client** (Claude Code, Codex, Gemini CLI, or any MCP-compatible client)

## License

MIT
