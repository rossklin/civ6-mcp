-- Hand the local-player slot back to the human when the built-in AI players
-- start to move (GameCore context).
--
-- Template tokens (substituted by build_return_to_human_lua in handoff.py):
--   __MCP_SENTINEL_TAG__ -> the response sentinel (see _helpers.SENTINEL)
--   __MCP_HUMAN__        -> player id of the human
--
-- Must run with perspective=False: the listener needs the real local player.
-- Run it after the handoff hook itself is installed (handoff.install does):
-- it uses that hook's state table, __civmcp_handoff, with its roster of
-- managed players, its enabled flag and its log.
--
-- The handoff hook moves the slot to a managed player when that player's turn
-- starts, and to nobody else. Without this listener the last agent stays the
-- local player while the built-in AI players move, and the engine treats the
-- local player as the human. Two things follow from that (see "Handoff: only
-- the local player is human" and "World Congress" in
-- docs/engine-and-project-notes.md):
--   * Diplomacy that a built-in AI starts with that agent's civ opens a real
--     session, with a leader screen nobody answers.
--   * A World Congress session opens for that agent. Only the local player
--     can really vote, so the human and every other agent get the built-in
--     AI's votes.
-- With the human local during the AI players' turns, as in an ordinary
-- single-player game, the human answers the AI's diplomacy and votes in the
-- congress, and all agents are treated alike.
--
-- The swap happens when a player that is not managed starts its turn while an
-- agent holds the slot. That agent's turn is complete by then, so nothing of
-- it is handed to the built-in AI. Live-verified 2026-12-05 for the swap at
-- the first AI player's turn start on a World Congress turn.
--
-- Re-running replaces the listener, so it never stacks.
--
-- Emits RETURN_TO_HUMAN|installed, or RETURN_TO_HUMAN|no_handoff when the
-- handoff hook's state is missing.

local h = __civmcp_handoff
if not h then
    print("RETURN_TO_HUMAN|no_handoff")
    print("__MCP_SENTINEL_TAG__")
    return
end
h.human = __MCP_HUMAN__
if h.return_fn then
    pcall(function() GameEvents.PlayerTurnStarted.Remove(h.return_fn) end)
end
h.return_fn = function(pid)
    local s = __civmcp_handoff
    if not s or not s.enabled then return end
    -- A managed player's own turn start is the handoff hook's business.
    if s.players[pid] then return end
    local before = Game.GetLocalPlayer()
    if before == s.human or not s.players[before] then return end
    local ok, err = pcall(function()
        PlayerManager.SetLocalPlayerAndObserver(s.human)
    end)
    s.log[#s.log + 1] = table.concat({
        tostring(Game.GetCurrentGameTurn()), tostring(pid), tostring(before),
        tostring(Game.GetLocalPlayer()), ok and "ok" or tostring(err) }, "|")
    while #s.log > __MCP_LOG_LIMIT__ do table.remove(s.log, 1) end
end
GameEvents.PlayerTurnStarted.Add(h.return_fn)
print("RETURN_TO_HUMAN|installed")
print("__MCP_SENTINEL_TAG__")
