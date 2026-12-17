# Observability: Tool Logging and Spatial Tracking

The MCP server writes two JSONL logs per agent seat to `~/.civ6-mcp/` (one JSON object per line), recording *what the agent did* and *where the agent looked*. They are for debugging and analysis; nothing reads them back into the game.

```
~/.civ6-mcp/
  log_korea_-879712000_20261217_143502_a1b2c3.jsonl      # every tool call with timing and results
  spatial_korea_-879712000_20261217_143502_a1b2c3.jsonl  # tile-level attention tracking
```

Files are named `{type}_{civ}_{seed}_{run_id}.jsonl`. `{civ}_{seed}` comes from the civilization type and the game's random seed. The run id is new for each server process (start time plus a random suffix); each agent seat gets its own, with `_p{player_id}` appended, so two agents in one game never write to the same file.

The agents' diaries and the chat messages are not part of these logs: they live in the game store, `~/.civ6-mcp/game_{game_id}.json` (see `game_store.py`).

---

## Tool Log

**File:** `log_{civ}_{seed}_{run_id}.jsonl`

Every MCP tool call is logged with full timing, parameters, and results.

Each entry has:
- Tool name and category (`query` / `action` / `turn`)
- Input parameters
- Full narrated result text, and a summary (the first 200 characters)
- Success/failure flag
- Wall-clock duration in milliseconds
- Turn number, timestamp, per-file sequence number
- Session ID (the run id)

Game-over entries include an `outcome` object with the winner, the victory type, and whether the player survived.

```json
{
  "game": "korea_-879712000",
  "civ": "korea",
  "seed": -879712000,
  "session": "20261217_143502_a1b2c3_p1",
  "ts": 1708981845.123,
  "turn": 145,
  "type": "tool_call",
  "tool": "get_full_game_state",
  "category": "query",
  "params": {},
  "result_summary": "...",
  "result": "...",
  "duration_ms": 342,
  "success": true,
  "seq": 2847
}
```

---

## Spatial Attention Tracker

**File:** `spatial_{civ}_{seed}_{run_id}.jsonl`

Records which map tiles the agent observes through each tool call. This does not feed back to the agent; it measures the gap between what a human player passively sees and what the agent explicitly queries.

### How tiles are extracted

Two sources per tool call:

1. **Result text** — a regex `\((\d+),(\d+)\)` extracts all coordinate pairs from the narrated output.
2. **Input parameters** — `target_x`/`target_y`, `x`/`y`, or computed from `center_x`/`center_y`/`radius`.

Each observation is classified by how the agent came to see those tiles (`deliberate_scan`, `deliberate_action`, `survey`, `peripheral`, `reactive`; see `spatial.py`). Tools with no spatial data are skipped.

```json
{
  "game": "korea_-879712000",
  "turn": 208,
  "tool": "get_map_area",
  "type": "deliberate_scan",
  "tiles": [[42,5],[42,6],[42,7]],
  "n_tiles": 3,
  "ts": 1772134312.095,
  "ms": 364
}
```

---

## How it is wired

**Buffer until bound.** The logs start unbound: the game identity is not known until `get_full_game_state` first runs and calls `get_game_identity()`. Entries are buffered in memory until then and written once the identity is bound.

**Turn tracking.** The logger and the spatial tracker keep a turn number, updated by `get_full_game_state`, by `end_turn` before the turn is ended, and from the `"Turn X -> Y"` line of the `end_turn` result.

**Hook point.** All tool calls pass through `_logged()` in `server.py`, which times the call, catches errors, calls `logger.log_tool_call()` and `spatial.record()`, and returns the result to the agent.
