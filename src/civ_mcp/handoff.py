"""Turn-boundary local-player handoff — human + N external agents in one game.

Civ 6 single-player allows exactly one human player at a time, and
``PlayerManager.SetLocalPlayerAndObserver(N)`` *swaps* the human designation
rather than granting it.  Switching at a turn boundary — when the civ being
left behind is already turn-complete — is safe; switching mid-turn hands that
civ's remaining turn to the built-in AI.

So the whole mechanism is two persistent ``GameEvents.PlayerTurnStarted``
listeners registered in the **GameCore** Lua state over the existing FireTuner
connection.  When a managed player's turn starts, the local-player (human)
designation moves to it and the engine halts waiting for input.  The human
plays their turn in the UI; each agent plays its turn over MCP.  When a
built-in AI player's turn starts while an agent still holds the slot, the
second listener moves it to the human, so the human is local while the AI
players move: the human answers their diplomacy and votes in the World
Congress (lua/handoff_return_to_human.lua).

No mod is required — the event tables are reachable from the tuner states.

Handlers live in the tuner Lua state and are destroyed on game load, so
``install`` is idempotent and must be re-run after every save load.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from civ_mcp.connection import GameConnection
from civ_mcp.lua._helpers import (
    SENTINEL,
    FreeText,
    load_lua_template,
    lua_quote,
    lua_user_notification,
)
from civ_mcp.lua.diplomacy import (
    lua_agreement_duration_helper,
    lua_deal_validity_gate,
    lua_deal_validity_helper,
    lua_resource_deal_item,
)

log = logging.getLogger(__name__)

# Bounded diagnostic ring buffer kept in the Lua state.
_LOG_LIMIT = 64


@dataclass
class HandoffConfig:
    """Which player is the human and which players external agents drive.

    The operator changes the agent set while the server runs (the server
    window, gui.py), so there is one shared instance and everything that
    needs the set holds a reference to it rather than a copy. The installed
    Lua keeps its own copy of the set (the hook's player table and the shims'
    ``__MCP_managed_ids``), so after a change :func:`install_all` must run
    again.
    """

    human_id: int = 0
    agent_ids: tuple[int, ...] = ()

    @property
    def managed_ids(self) -> tuple[int, ...]:
        """Every player the handoff handler switches the human slot to."""
        return (self.human_id,) + self.agent_ids

    def __post_init__(self) -> None:
        self._validate(self.agent_ids)

    def _validate(self, agent_ids: tuple[int, ...]) -> None:
        if self.human_id in agent_ids:
            raise ValueError(
                f"human_id {self.human_id} also listed as an agent player: "
                f"{agent_ids}"
            )
        if len(set(agent_ids)) != len(agent_ids):
            raise ValueError(f"duplicate agent player ids: {agent_ids}")
        for pid in (self.human_id, *agent_ids):
            if not 0 <= pid <= 61:
                raise ValueError(f"player id out of range for a major civ: {pid}")

    def add_agent(self, player_id: int) -> None:
        """Make ``player_id`` an agent player. Raises ValueError if it cannot be."""
        agent_ids = tuple(sorted((*self.agent_ids, player_id)))
        self._validate(agent_ids)
        self.agent_ids = agent_ids

    def remove_agent(self, player_id: int) -> None:
        """Hand ``player_id`` back to the built-in AI."""
        if player_id not in self.agent_ids:
            raise ValueError(f"P{player_id} is not an agent player")
        self.agent_ids = tuple(p for p in self.agent_ids if p != player_id)


@dataclass
class TurnOwnership:
    """Snapshot of who currently holds the human (local player) slot."""

    turn: int | None
    local_player: int | None
    handler_installed: bool = False
    managed: tuple[int, ...] = field(default_factory=tuple)
    # Whether the local player's turn is active; None when the game did not
    # report it. Holding the slot is not the same as being on turn: the human
    # holds it while the built-in AI players move, and a seat still holds it
    # between its end-turn request and the next player's turn start.
    local_turn_active: bool | None = None

    def on_turn(self, player_id: int) -> bool:
        """True when ``player_id`` holds the slot and its turn is not known
        to be inactive. An unreported state counts as on turn, so a status
        reply without the flag never locks a seat out."""
        return self.local_player == player_id and self.local_turn_active is not False


def build_install_lua(cfg: HandoffConfig, force: bool = False) -> str:
    """GameCore Lua that (re)registers the turn-boundary handoff handler.

    Idempotent: re-running updates the managed player set without stacking
    duplicate listeners.  ``force`` removes an existing listener first — use
    it after a save load, when the Lua state may have been recycled.

    Never uses ``RemoveAll()`` — that would strip the game's own listeners.
    """
    players = " ".join(f"h.players[{pid}] = true" for pid in cfg.managed_ids)
    force_lua = (
        "if h.fn then "
        "pcall(function() GameEvents.PlayerTurnStarted.Remove(h.fn) end) "
        "h.fn = nil "
        "end "
        if force
        else ""
    )
    return (
        "__civmcp_handoff = __civmcp_handoff or {} "
        "local h = __civmcp_handoff "
        "h.log = h.log or {} "
        "h.enabled = true "
        "h.players = {} "
        f"{players} "
        f"{force_lua}"
        "if not h.fn then "
        "  h.fn = function(pid) "
        "    local s = __civmcp_handoff "
        "    if not s.enabled then return end "
        "    if not s.players[pid] then return end "
        "    local before = Game.GetLocalPlayer() "
        "    local ok, err = pcall(function() "
        "      PlayerManager.SetLocalPlayerAndObserver(pid) "
        "    end) "
        "    s.log[#s.log + 1] = table.concat({ "
        "      tostring(Game.GetCurrentGameTurn()), tostring(pid), "
        "      tostring(before), tostring(Game.GetLocalPlayer()), "
        '      ok and "ok" or tostring(err) }, "|") '
        f"    while #s.log > {_LOG_LIMIT} do table.remove(s.log, 1) end "
        "  end "
        "  GameEvents.PlayerTurnStarted.Add(h.fn) "
        '  print("HANDOFF|installed") '
        "else "
        '  print("HANDOFF|updated") '
        "end "
        f'print("{SENTINEL}")'
    )


def build_return_to_human_lua(cfg: HandoffConfig) -> str:
    """GameCore Lua for the listener that hands the slot back to the human.

    The handoff handler only moves the slot to a managed player whose turn
    starts.  This second listener moves it to the human when a built-in AI
    player starts its turn while an agent still holds it, so the human is the
    local player while the AI players move — see the template for why.  It
    shares the handler's state table, so it is installed after it.
    """
    return (
        load_lua_template("handoff_return_to_human.lua")
        .replace("__MCP_SENTINEL_TAG__", SENTINEL)
        .replace("__MCP_HUMAN__", str(int(cfg.human_id)))
        .replace("__MCP_LOG_LIMIT__", str(_LOG_LIMIT))
    )


def build_uninstall_lua() -> str:
    """GameCore Lua that removes the handoff handler and disables the flag."""
    return (
        "local h = __civmcp_handoff "
        "if not h then "
        '  print("HANDOFF|absent") '
        f'  print("{SENTINEL}") '
        "  return "
        "end "
        "h.enabled = false "
        "if h.fn then "
        "  pcall(function() GameEvents.PlayerTurnStarted.Remove(h.fn) end) "
        "  h.fn = nil "
        "end "
        "if h.return_fn then "
        "  pcall(function() GameEvents.PlayerTurnStarted.Remove(h.return_fn) end) "
        "  h.return_fn = nil "
        "end "
        'print("HANDOFF|removed") '
        f'print("{SENTINEL}")'
    )


#: UI contexts whose ``g_bIsLocalPlayerTurn`` needs repairing after a handoff.
#: Only this one: the flag appears in ``DiplomacyActionView.lua`` and in the
#: Expansion2 script that replaces it, and a replacement runs inside the same
#: context.  The ``_AllianceTab`` / ``_WorldCongressTab`` siblings are separate
#: Lua states but never read the flag.
DIPLOMACY_UI_STATES = ("DiplomacyActionView",)


def build_diplomacy_ui_fix_lua() -> str:
    """Lua that repairs the diplomacy screen's turn flag after a handoff.

    ``SetLocalPlayerAndObserver`` raises ``Events.LocalPlayerChanged``
    immediately before the new local player's turn activates, and the engine
    then **suppresses** ``Events.LocalPlayerTurnBegin`` for that activation
    (measured live 2026-08-05, turns 47-50).  ``DiplomacyActionView`` only ever
    sets ``g_bIsLocalPlayerTurn = true`` from that event, so after the human's
    own End Turn cleared it the flag stays false for their whole next turn and
    every action button is disabled at DiplomacyActionView.lua:736/740.

    The repair delivers the swallowed event by calling the screen's own
    ``OnLocalPlayerTurnBegin`` once the local player's turn really is active.
    Registered on both candidate events because their order differs between a
    normal turn start and a handoff one; the flag check makes it idempotent.
    """
    return (
        "if g_bIsLocalPlayerTurn == nil then "
        '  print("DIPLOFIX|absent") '
        f'  print("{SENTINEL}") '
        "  return "
        "end "
        "if __civmcp_diplo_fix == nil then "
        "  __civmcp_diplo_fix = function() "
        "    local pid = Game.GetLocalPlayer() "
        "    if pid == nil or pid < 0 then return end "
        "    local p = Players[pid] "
        "    if p ~= nil and p:IsTurnActive() and not g_bIsLocalPlayerTurn then "
        "      pcall(OnLocalPlayerTurnBegin) "
        "    end "
        "  end "
        "  Events.LocalPlayerChanged.Add(__civmcp_diplo_fix) "
        "  Events.PlayerTurnActivated.Add(__civmcp_diplo_fix) "
        "  __civmcp_diplo_fix() "
        '  print("DIPLOFIX|installed") '
        "else "
        "  __civmcp_diplo_fix() "
        '  print("DIPLOFIX|present") '
        "end "
        f'print("{SENTINEL}")'
    )


async def install_diplomacy_ui_fix(conn: GameConnection) -> str:
    """Install the turn-flag repair in each diplomacy UI context.

    Contexts are rebuilt on every save load, so this is re-applied by
    :func:`install_all` alongside the hook itself.  A context that does not
    define ``g_bIsLocalPlayerTurn`` is simply skipped. Returns the contexts'
    statuses, or "absent" when there were none.
    """
    results = []
    for state in DIPLOMACY_UI_STATES:
        lines = await conn.execute_in_named_state(
            state, build_diplomacy_ui_fix_lua()
        )
        status = next((l[9:] for l in lines if l.startswith("DIPLOFIX|")), None)
        if status is not None:
            results.append(status)
    if results:
        log.info("Diplomacy UI fix: %s", ", ".join(results))
    return ", ".join(results) if results else "absent"


#: UI contexts whose cached local-player state needs repairing after a handoff.
#: GovernmentScreen caches ``m_ePlayer`` / ``m_isLocalPlayerTurn`` in
#: ``OnLocalPlayerTurnBegin`` — the event the handoff suppresses — so without
#: this repair the screen shows the previous civ's government with
#: non-interactable policy slots.  The Expansion1/2 ``ReplaceUIScript`` files
#: run inside the same context, so one state name covers them.
GOVERNMENT_UI_STATES = ("GovernmentScreen",)

def build_government_screen_fix_lua() -> str:
    """Lua that repairs GovernmentScreen's cached local-player state after a handoff.

    Same suppressed-``LocalPlayerTurnBegin`` root cause as the diplomacy screen
    fix (:func:`build_diplomacy_ui_fix_lua`), but the screen's turn flag is a
    file-local upvalue rather than a global, so the repair tracks the last
    player it fixed and re-fires whenever that changes.  See the template for
    the full rationale.
    """
    return load_lua_template("government_screen_fix.lua").replace("__MCP_SENTINEL_TAG__", SENTINEL)


async def install_government_screen_fix(conn: GameConnection) -> str:
    """Install the cached-state repair in each government UI context.

    Re-applied by :func:`install_all` alongside the diplomacy fix, since UI
    contexts are rebuilt on every save load.  A context whose
    ``OnLocalPlayerTurnBegin`` is absent (e.g. the screen has never been opened
    and so is not registered yet) is simply skipped and retried next cycle.
    Returns the contexts' statuses, or "absent" when there were none.
    """
    results = []
    for state in GOVERNMENT_UI_STATES:
        lines = await conn.execute_in_named_state(
            state, build_government_screen_fix_lua()
        )
        status = next((l[7:] for l in lines if l.startswith("GOVFIX|")), None)
        if status is not None:
            results.append(status)
    if results:
        log.info("Government UI fix: %s", ", ".join(results))
    return ", ".join(results) if results else "absent"


def build_unit_operation_bridge_lua() -> str:
    """Lua (GameCore) that installs ``ExposedMembers.MCP_UnitOperation``.

    The units query runs in InGame, where a unit's standing operation
    cannot be read; this function reads it in GameCore for it. See the
    template for the details.
    """
    return load_lua_template("unit_operation_bridge.lua").replace(
        "__MCP_SENTINEL_TAG__", SENTINEL
    )


async def install_unit_operation_bridge(conn: GameConnection) -> str:
    """Install the unit operation bridge in GameCore. Returns status string.

    The function is lost when a save is loaded, so this is re-applied by
    :class:`HandoffKeeper` with the other installs. Until then the units
    query reports the operation as unknown.
    """
    lines = await conn.execute_read(
        build_unit_operation_bridge_lua(), perspective=False
    )
    status = next(
        (l[13:] for l in lines if l.startswith("UNITOPBRIDGE|")), "unknown"
    )
    if status != "installed":
        log.warning("Unit operation bridge: unexpected reply %r", lines)
    else:
        log.info("Unit operation bridge: %s", status)
    return status


def build_status_lua() -> str:
    """GameCore Lua reporting turn, local player, whether that player's turn
    is active, and handler presence. See the template for the output."""
    return load_lua_template("handoff_status.lua").replace(
        "__MCP_SENTINEL_TAG__", SENTINEL
    )


def build_log_lua() -> str:
    """GameCore Lua dumping the handoff diagnostic ring buffer."""
    return (
        "local h = __civmcp_handoff "
        "if h and h.log then "
        '  for _, e in ipairs(h.log) do print("EVT|" .. e) end '
        "end "
        f'print("{SENTINEL}")'
    )


def build_roster_lua() -> str:
    """GameCore Lua naming every major civ's civilization and leader."""
    return load_lua_template("roster.lua").replace("__MCP_SENTINEL_TAG__", SENTINEL)


def parse_roster(lines: list[str]) -> dict[int, tuple[str, str, bool]]:
    """Parse :func:`build_roster_lua` into ``{pid: (civ, leader, alive)}``."""
    roster: dict[int, tuple[str, str, bool]] = {}
    for line in lines:
        if not line.startswith("CIV|"):
            continue
        parts = line.split("|")
        if len(parts) < 5:
            continue
        pid = _parse_int(parts[1])
        if pid is None:
            continue
        roster[pid] = (parts[2], parts[3], parts[4].strip() == "true")
    return roster


async def get_roster(
    conn: GameConnection, player_ids: tuple[int, ...] | None = None
) -> dict[int, tuple[str, str, bool]]:
    """Civ and leader names of the major civs, or of ``player_ids`` among them.

    Empty dict when the game cannot be read.
    """
    if player_ids is not None and not player_ids:
        return {}
    try:
        lines = await conn.execute_read(build_roster_lua(), perspective=False)
    except Exception:
        log.warning("Roster query failed", exc_info=True)
        return {}
    roster = parse_roster(lines)
    if player_ids is None:
        return roster
    return {pid: roster[pid] for pid in player_ids if pid in roster}


def _parse_int(raw: str) -> int | None:
    try:
        return int(float(raw))
    except (TypeError, ValueError):
        return None


def parse_status(lines: list[str]) -> TurnOwnership:
    """Parse the output of :func:`build_status_lua`."""
    turn: int | None = None
    local: int | None = None
    hook = False
    active: bool | None = None
    managed: tuple[int, ...] = ()
    for line in lines:
        if line.startswith("TURN|"):
            turn = _parse_int(line[5:])
        elif line.startswith("LOCAL|"):
            local = _parse_int(line[6:])
        elif line.startswith("ACTIVE|"):
            active = line[7:].strip() == "true"
        elif line.startswith("HOOK|"):
            hook = line[5:].strip() == "true"
        elif line.startswith("MANAGED|"):
            ids = [_parse_int(p) for p in line[8:].split(",") if p.strip()]
            managed = tuple(sorted(i for i in ids if i is not None))
    return TurnOwnership(
        turn=turn,
        local_player=local,
        handler_installed=hook,
        managed=managed,
        local_turn_active=active,
    )


async def install_hook(
    conn: GameConnection, cfg: HandoffConfig, force: bool = False
) -> str:
    """Register the handoff handler in the GameCore state.

    Safe to call repeatedly. Returns "installed" when it had to create the
    handler and "updated" when it was there.
    """
    lines = await conn.execute_read(
        build_install_lua(cfg, force=force), perspective=False
    )
    state = next((l[8:] for l in lines if l.startswith("HANDOFF|")), None)
    if state is None:
        log.warning("Handoff hook: unexpected reply %r", lines)
        return "unknown"
    log.info(
        "Handoff hook %s: human=P%d agents=%s",
        state,
        cfg.human_id,
        ",".join(f"P{p}" for p in cfg.agent_ids) or "none",
    )
    return state


async def install_return_to_human(conn: GameConnection, cfg: HandoffConfig) -> str:
    """Register the return-to-human listener. Run after :func:`install_hook`."""
    lines = await conn.execute_read(build_return_to_human_lua(cfg), perspective=False)
    state = next((l[16:] for l in lines if l.startswith("RETURN_TO_HUMAN|")), None)
    if state != "installed":
        log.warning(
            "Return-to-human listener not installed (%s): the last agent will "
            "stay local while the built-in AI players move",
            state if state is not None else lines,
        )
    return state or "unknown"


async def install_notification_handler(conn: GameConnection) -> str:
    """Register the click handler for the server's notifications in InGame."""
    lines = await conn.execute_write(
        build_notification_handler_lua(), perspective=False
    )
    state = next((l[13:] for l in lines if l.startswith("NOTE_HANDLER|")), None)
    if state is None:
        log.warning("Notification handler: unexpected reply %r", lines)
    return state or "unknown"


async def unhide_chat_panel(conn: GameConnection) -> str:
    """Show the native chat panel, which single-player hides."""
    lines = await conn.execute_in_named_state(
        WORLDTRACKER_STATE, build_unhide_chat_lua()
    )
    if not lines:
        return "absent"
    return "installed" if "CHATUNHID" in lines else "unknown"


#: Name of the handoff hook's step in an install report.
HOOK_STEP = "Handoff hook"


async def install_all(
    conn: GameConnection, cfg: HandoffConfig, force: bool = False
) -> dict[str, str]:
    """Run every install: the handoff hook and the shims and fixes in the UI.

    Each step is idempotent. They are all lost when a save is loaded, and the
    hook and the shims hold a copy of the managed player set, so this runs on
    Connect, whenever the keeper sees the hook gone or the local player
    change, and after the operator changes the managed set.

    ``force`` removes the hook's handler before adding it again.

    Returns ``{step: status}`` in install order. A status's first word is
    "installed", "updated" or "present" when the step is in place, "absent"
    when its UI context does not exist yet (a screen that has never been
    opened), and anything else is a failure, which is also logged. A failing
    step does not stop the later ones.
    """
    steps: list[tuple[str, Callable[[], Awaitable[str]]]] = [
        (HOOK_STEP, lambda: install_hook(conn, cfg, force=force)),
        ("Return to human", lambda: install_return_to_human(conn, cfg)),
        ("Diplomacy screen fix", lambda: install_diplomacy_ui_fix(conn)),
        ("Government screen fix", lambda: install_government_screen_fix(conn)),
        ("Deal shim", lambda: install_deal_shim(conn, cfg.managed_ids)),
        ("Diplomacy shim", lambda: install_diplo_shim(conn, cfg.managed_ids)),
        ("Chat shim", lambda: install_chat_shim(conn)),
        ("Chat panel", lambda: unhide_chat_panel(conn)),
        ("Unit operation bridge", lambda: install_unit_operation_bridge(conn)),
        ("Notification handler", lambda: install_notification_handler(conn)),
    ]
    report: dict[str, str] = {}
    for name, step in steps:
        try:
            report[name] = await step()
        except Exception as e:
            log.warning("Install step %r failed", name, exc_info=True)
            report[name] = f"failed: {e}"
    return report


async def uninstall(conn: GameConnection) -> str:
    """Remove the handoff handler, leaving the game's own listeners intact."""
    lines = await conn.execute_read(build_uninstall_lua(), perspective=False)
    return next((l[8:] for l in lines if l.startswith("HANDOFF|")), "unknown")


async def get_ownership(conn: GameConnection) -> TurnOwnership:
    """Read who currently holds the human slot, and whether the hook is live."""
    lines = await conn.execute_read(build_status_lua(), perspective=False)
    return parse_status(lines)


async def try_ownership(conn: GameConnection) -> TurnOwnership:
    """Like :func:`get_ownership` but reports an unreachable game as unknown.

    Agents can connect before the human has loaded a save, so the seat and
    turn-status tools must answer rather than raise.
    """
    try:
        return await get_ownership(conn)
    except Exception:
        log.debug("Ownership probe failed", exc_info=True)
        return TurnOwnership(turn=None, local_player=None)


def build_hand_back_lua(human_id: int, agent_ids: tuple[int, ...]) -> str:
    """GameCore Lua returning the human slot to the human if an agent holds it.

    Switching away from a civ whose turn is still active hands that turn to the
    built-in AI — normally the thing to avoid, but exactly right here: nobody is
    driving the agent civ any more, so the AI should finish for it.
    """
    ids = ",".join(str(p) for p in agent_ids)
    return (
        "local cur = Game.GetLocalPlayer() "
        f"local agents = {{{ids}}} "
        "local held = false "
        "for _, pid in ipairs(agents) do if pid == cur then held = true end end "
        "if held then "
        f"  local ok = pcall(function() PlayerManager.SetLocalPlayerAndObserver({human_id}) end) "
        '  print("HANDBACK|" .. tostring(ok) .. "|" .. tostring(Game.GetLocalPlayer())) '
        "else "
        '  print("HANDBACK|skip|" .. tostring(cur)) '
        "end "
        f'print("{SENTINEL}")'
    )


async def uninstall_shims(conn: GameConnection) -> dict[str, str]:
    """Restore the functions the deal, diplomacy and chat shims wrap.

    For Disconnect: without the server nobody answers what the shims divert,
    so the human's trades, proposals and chat to the formerly managed civs
    would go nowhere. A failing step is logged and does not stop the others.
    Returns ``{shim: status}``; "absent" when its UI context does not exist.
    """
    steps = [
        ("Deal shim", DEAL_SHIM_STATE, build_deal_shim_uninstall_lua(), "DEALSHIM|"),
        ("Diplomacy shim", DIPLO_SHIM_STATE, build_diplo_shim_uninstall_lua(), "DIPLOSHIM|"),
        ("Chat shim", CHAT_SHIM_STATE, build_chat_shim_uninstall_lua(), "CHATSHIM|"),
    ]
    report: dict[str, str] = {}
    for name, state, lua, prefix in steps:
        try:
            lines = await conn.execute_in_named_state(state, lua)
        except Exception as e:
            log.warning("Uninstalling the %s failed", name, exc_info=True)
            report[name] = f"failed: {e}"
            continue
        status = next((l[len(prefix):] for l in lines if l.startswith(prefix)), None)
        if status is None:
            status = "absent" if not lines else "unknown"
            if lines:
                log.warning("Uninstalling the %s: unexpected reply %r", name, lines)
        report[name] = status
    log.info("Shims uninstalled: %s", report)
    return report


async def return_slot_to_human(
    conn: GameConnection, human_id: int, from_ids: tuple[int, ...]
) -> str:
    """Move the human slot to the human if one of ``from_ids`` holds it."""
    lines = await conn.execute_read(
        build_hand_back_lua(human_id, from_ids), perspective=False
    )
    result = next((l for l in lines if l.startswith("HANDBACK|")), None)
    if result is None:
        log.warning("Hand back: unexpected reply %r", lines)
        return "HANDBACK|unknown"
    return result


async def hand_back(conn: GameConnection, cfg: HandoffConfig) -> str:
    """Disarm the hook and return the human slot to the human.

    Called when the server disconnects from the game: without this the game
    would sit forever on an agent civ's turn with nobody to play it.
    """
    await uninstall(conn)
    result = await return_slot_to_human(conn, cfg.human_id, cfg.agent_ids)
    log.info("Handoff torn down: %s", result)
    return result


async def read_log(conn: GameConnection) -> list[str]:
    """Return the handoff diagnostic ring buffer, oldest first."""
    lines = await conn.execute_read(build_log_lua(), perspective=False)
    return [l[4:] for l in lines if l.startswith("EVT|")]


class HandoffKeeper:
    """Background task that keeps the handoff hook armed.

    The handler lives in the tuner Lua state and is destroyed whenever a save
    is loaded or the game restarts, which would silently drop every agent out
    of the game.  Rather than chase every load path, this polls for the hook
    and re-arms it whenever it goes missing.
    """

    def __init__(
        self,
        conn: GameConnection,
        cfg: HandoffConfig,
        poll_interval: float = 10.0,
    ) -> None:
        self._conn = conn
        self._cfg = cfg
        self._interval = poll_interval
        self._task = None
        # What the server window shows: the last ownership reading, the last
        # install report and whether the last poll reached the game.
        self.last_ownership: TurnOwnership | None = None
        self.last_report: dict[str, str] = {}
        self.last_poll_ok = False
        self.installs = 0
        self._reload_callbacks: list = []
        # The poll loop and an operator's change of the managed set can both
        # install; one at a time.
        self._install_lock = asyncio.Lock()

    def add_reload_callback(self, callback) -> None:
        """Register a plain callable to run when a save load is detected.

        The hook lives in a Lua state that the game destroys when a save is
        loaded (or the game restarts), so having to create it again is the
        signal. The
        game may now be at an earlier point than before, so whatever the
        server remembers about the game's past must be dropped.
        """
        self._reload_callbacks.append(callback)

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name="handoff-keeper")

    async def stop(self) -> None:
        if self._task is None:
            return
        self._task.cancel()
        try:
            await self._task
        except asyncio.CancelledError:
            pass
        self._task = None
        self.last_poll_ok = False

    async def install(self, force: bool = False) -> dict[str, str]:
        """Run :func:`install_all` and keep its report.

        The hook step reports "installed" when it had to create the handler
        and "updated" when it was there. A created handler means a save was
        loaded or the game restarted, which runs the reload callbacks. The
        status query cannot tell this: while a save loads its reply is cut
        short, which reads as "no hook" whether the hook is there or not. A
        forced install removes the handler first, so it says nothing.
        """
        async with self._install_lock:
            report = await install_all(self._conn, self._cfg, force=force)
        self.last_report = report
        self.installs += 1
        if report.get(HOOK_STEP) == "installed" and not force:
            log.info("Handoff hook was gone: a save was loaded or the game restarted")
            for callback in self._reload_callbacks:
                try:
                    callback()
                except Exception:
                    log.warning("Reload callback failed", exc_info=True)
        return report

    async def ensure_installed(self, force: bool = False) -> TurnOwnership:
        """Install everything if the hook is missing.  Returns fresh ownership."""
        own = await get_ownership(self._conn)
        if force or not own.handler_installed:
            await self.install(force=force)
            own = await get_ownership(self._conn)
        self.last_ownership = own
        return own

    async def _run(self) -> None:
        previous: int | None = None
        while True:
            try:
                installs = self.installs
                own = await self.ensure_installed()
                if not self.last_poll_ok:
                    log.info("Handoff keeper reached the game")
                self.last_poll_ok = True
                if own.local_player != previous:
                    log.info(
                        "Local player now P%s (turn %s)",
                        own.local_player,
                        own.turn,
                    )
                    previous = own.local_player
                    # The UI contexts' shims and fixes are lost when a context
                    # is rebuilt between polls. A handoff just happened, so
                    # this is the cheap moment to re-arm them, unless the
                    # poll has just installed everything.
                    if self.installs == installs:
                        await self.install()
            except asyncio.CancelledError:
                raise
            except Exception:
                # The game was closed, or is mid-load. Try again later.
                if self.last_poll_ok:
                    log.warning(
                        "Handoff keeper cannot reach the game", exc_info=True
                    )
                self.last_poll_ok = False
            await asyncio.sleep(self._interval)


class HumanTurnWatch:
    """Tells the human's own turn apart from the other times the human holds
    the local-player slot.

    The notify loops in server.py send the human clickable notifications,
    and those expire at the end of the turn they are sent in
    (``ExpiresEndOfTurn`` in the game's Notifications.xml). So they must be
    sent while the human's own turn is active, and not

    * while the built-in AI players move: the human holds the slot then
      (lua/handoff_return_to_human.lua) but the turn is not active;
    * during a World Congress session: the engine re-activates the finished
      game turn for the human, after the agents have played it.

    The second case is recognised by an agent having held the slot earlier
    in the same game turn. The watch only sees what its callers poll, so an
    agent turn shorter than the poll interval is missed.
    """

    def __init__(self, cfg: HandoffConfig) -> None:
        self._cfg = cfg
        self._turn: int | None = None
        self._agent_seen = False

    def reset(self) -> None:
        """Forget the current turn (a save was loaded)."""
        self._turn = None
        self._agent_seen = False

    def observe(self, own: TurnOwnership) -> bool:
        """Record one ownership reading. True when it shows the human's own
        turn in progress."""
        if own.turn is None or own.local_player is None:
            return False
        if own.turn != self._turn:
            self._turn = own.turn
            self._agent_seen = False
        if own.local_player in self._cfg.agent_ids:
            self._agent_seen = True
            return False
        return (
            own.local_player == self._cfg.human_id
            and own.local_turn_active is True
            and not self._agent_seen
        )


def describe_ownership(own: TurnOwnership, cfg: HandoffConfig, seat_id: int) -> str:
    """One-line summary of who is on the clock, from ``seat_id``'s point of view."""
    if own.local_player is None:
        return "Turn owner unknown — could not read the local player."
    if own.local_player == seat_id:
        if own.local_turn_active is False:
            return (
                f"T{own.turn}: your (P{seat_id}) turn has ended and play is "
                "passing to the next player."
            )
        return f"T{own.turn}: you (P{seat_id}) are on the clock."
    if own.local_player == cfg.human_id:
        if own.local_turn_active is False:
            return (
                f"T{own.turn}: the built-in AI players are moving; the "
                f"human (P{cfg.human_id}) plays next."
            )
        return f"T{own.turn}: the human (P{cfg.human_id}) is playing."
    if own.local_player in cfg.agent_ids:
        return f"T{own.turn}: agent P{own.local_player} is playing."
    return f"T{own.turn}: built-in AI P{own.local_player} is processing."


async def wait_for_turn(
    gs,
    seat,
    cfg: HandoffConfig,
    timeout_seconds: float = 90.0,
    poll_interval: float = 3.0,
) -> str:
    """Block until ``seat`` holds the local-player slot with its turn active,
    then return a status.

    The slot alone is not enough: a seat still holds it between its end-turn
    request and the next player's turn start.

    On timeout it returns the current ownership instead of raising — the agent
    simply calls again.  Blocking for the whole round in one tool call would
    outlive most MCP client request timeouts.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + max(timeout_seconds, 0.0)
    own = await try_ownership(gs.conn)
    while not own.on_turn(seat.player_id):
        if own.local_player is not None and not own.handler_installed:
            return (
                "The turn-handoff hook is not installed, so the local-player "
                "slot will never move to your civ. "
                f"{describe_ownership(own, cfg, seat.player_id)}\n"
                "The hook is wiped whenever a save is loaded, and the server "
                "installs it again within seconds. If this persists, ask the "
                "operator to check the hook status in the server window."
            )
        if loop.time() >= deadline:
            if own.local_player is None:
                return (
                    "Cannot reach the game — the human may not have a save "
                    "loaded yet. Call wait_for_turn() again to keep waiting."
                )
            return (
                f"Not your turn yet. {describe_ownership(own, cfg, seat.player_id)}\n"
                "Call wait_for_turn() again to keep waiting."
            )
        await asyncio.sleep(poll_interval)
        own = await try_ownership(gs.conn)

    # On the clock. The agent now plays this turn: diary updates are filed
    # under it.
    if own.turn is not None:
        gs._agent_turn = own.turn

    # What changed during the round is reported by get_full_game_state (the
    # change tracker, see server.get_full_game_state), not here.
    return (
        f"Your turn — P{seat.player_id}, turn {own.turn}. "
        "Call get_full_game_state to orient: it begins with what changed "
        "since your last command, including the other players' turns."
    )


# ---------------------------------------------------------------------------
# Deal mailbox — DiplomacyDealView shim
# ---------------------------------------------------------------------------
# Installed in the DiplomacyDealView Lua state alongside the diplomacy UI fix.
# Wraps DealManager.SendWorkingDeal to intercept proposals to managed civs and
# overrides IsAutoPropose for managed targets so the screen stops firing INSPECT.
#
# The shim lives in a UI context, so it dies on save load and is re-armed by
# HandoffKeeper on the same path as the diplomacy UI fix.

DEAL_SHIM_STATE = "DiplomacyDealView"

def build_deal_shim_install_lua(managed_ids: tuple[int, ...]) -> str:
    """Lua that wraps SendWorkingDeal, IsAutoPropose and UpdateDealStatus in
    the DiplomacyDealView state.

    Idempotent re-arm: the original of each wrapped function is captured once
    (when ``__MCP_orig_*`` is nil) and restored before every subsequent
    re-wrap, so repeated installs never stack wrappers.  Each wrapper calls
    its original through a *local upvalue* (``origSWD``/``origUDS``) rather
    than the ``__MCP_orig_*`` global — this is what makes re-install safe: a
    second install cannot make a wrapper call itself.  An earlier version
    read the global from inside the wrapper with the idempotency guards
    removed; a second install pointed that global at wrapper1, so wrapper1
    called itself -> infinite recursion -> Lua stack overflow -> hard crash
    on deal-screen open.

    - ``SendWorkingDeal`` wrapper: for a managed target, suppress ``INSPECT``
      (action 7), and serialise ``PROPOSED`` (action 4) to ``MCPDEAL|...``
      lines (or emit ``HUMAN_ACCEPTED`` when ``__MCP_deal_proposal_id`` is
      set); other actions forward to the original.
    - ``IsAutoPropose``: always returns false.
    - ``UpdateDealStatus`` wrapper: force Accept/Refuse visible for managed
      targets after the game hides them.
    """
    managed_entries = ",".join(f"[{p}]=true" for p in managed_ids)
    managed_table = "{" + managed_entries + "}"

    return (
        load_lua_template("deal_shim.lua")
        .replace("__MCP_MANAGED_IDS_TAG__", managed_table)
        .replace("__MCP_SENTINEL_TAG__", SENTINEL)
    )


def build_deal_shim_uninstall_lua() -> str:
    """Restore the original SendWorkingDeal and IsAutoPropose."""
    return (
        "if __MCP_orig_SWD ~= nil then "
        "  DealManager.SendWorkingDeal = __MCP_orig_SWD "
        "  __MCP_orig_SWD = nil "
        "end "
        "if __MCP_orig_IAP ~= nil then "
        "  IsAutoPropose = __MCP_orig_IAP "
        "  __MCP_orig_IAP = nil "
        "end "
        "if __MCP_orig_UDS ~= nil then "
        "  UpdateDealStatus = __MCP_orig_UDS "
        "  __MCP_orig_UDS = nil "
        "end "
        "if __MCP_orig_OnContinue ~= nil then "
        "  OnContinue = __MCP_orig_OnContinue "
        "  __MCP_orig_OnContinue = nil "
        "end "
        "__MCP_managed_ids = nil "
        "__MCP_managed_deal = nil "
        'print("DEALSHIM|removed") '
        f'print("{SENTINEL}")'
    )


def build_deal_shim_health_check_lua() -> str:
    """Verify the wrapper is in place (returns non-zero if missing)."""
    return (
        'print("DEALSHIM_HEALTH|" .. tostring(__MCP_orig_SWD ~= nil '
        "  and DealManager.SendWorkingDeal ~= __MCP_orig_SWD "
        "  and __MCP_orig_IAP ~= nil)) "
        f'print("{SENTINEL}")'
    )


async def install_deal_shim(
    conn: GameConnection, managed_ids: tuple[int, ...]
) -> str:
    """Install the deal interception shim in the DiplomacyDealView state."""
    index = await conn.state_index_for(DEAL_SHIM_STATE)
    if index is None:
        log.warning("Deal shim: %s state not found", DEAL_SHIM_STATE)
        return "absent"
    lines = await conn.execute_in_named_state(
        DEAL_SHIM_STATE, build_deal_shim_install_lua(managed_ids)
    )
    status = next(
        (l[9:] for l in lines if l.startswith("DEALSHIM|")), "unknown"
    )
    log.info("Deal shim: %s", status)
    return status


# ---------------------------------------------------------------------------
# Diplo mailbox — DiplomacyActionView shim
# ---------------------------------------------------------------------------
# Sister of the deal shim, installed in the DiplomacyActionView Lua state
# (the 3D leader screen).  Wraps DiplomacyManager.RequestSession so the
# human's friendship/delegation/embassy proposals to managed civs are filed
# to the diplo mailbox instead of auto-resolving against the built-in AI,
# and DiplomacyManager.AddResponse so the human's answer to a presented
# mailbox proposal (synthetic AI-initiated session) is reported back.
#
# Like the deal shim it lives in a UI context, dies on save load, and is
# re-armed by HandoffKeeper on the same path.

DIPLO_SHIM_STATE = "DiplomacyActionView"

def build_diplo_shim_install_lua(managed_ids: tuple[int, ...]) -> str:
    """Lua that wraps DiplomacyManager.RequestSession/AddResponse in the
    DiplomacyActionView state.

    Same idempotent re-arm pattern as :func:`build_deal_shim_install_lua`:
    originals captured once in ``__MCP_orig_*`` and called through local
    upvalues, so repeated installs never stack wrappers.

    - ``RequestSession`` wrapper: for the three response-able proposal
      strings (DECLARE_FRIEND / DIPLOMATIC_DELEGATION / RESIDENT_EMBASSY) to
      a managed target, suppress the engine call (the target's built-in AI
      would answer a freshly-opened session within seconds) and print
      ``MCPDIPLO|PROPOSED|...`` for the mailbox; everything else passes
      through.
    - ``AddResponse`` wrapper: while ``__MCP_diplo_proposal_id`` is set
      (Python arms it before presenting a proposal), report the human's
      answer as ``MCPDIPLO_RESPONDED|<id>|<resp>`` and call through — the
      engine applies the effect from that single response.

    If ``DiplomacyManager`` is read-only in this state, the template falls
    back to wrapping the UI globals
    ``OnSelectInitialDiplomacyStatement``/``OnSelectConversationDiplomacyStatement``
    and says so in its status line (``hook=uiglobal``).
    """
    managed_entries = ",".join(f"[{p}]=true" for p in managed_ids)
    managed_table = "{" + managed_entries + "}"

    return (
        load_lua_template("diplo_shim.lua")
        .replace("__MCP_MANAGED_IDS_TAG__", managed_table)
        .replace("__MCP_SENTINEL_TAG__", SENTINEL)
    )


def build_diplo_shim_uninstall_lua() -> str:
    """Restore the original RequestSession/AddResponse (either hook path)."""
    return (
        "pcall(function() "
        "  if __MCP_orig_RS ~= nil then "
        "    DiplomacyManager.RequestSession = __MCP_orig_RS "
        "    __MCP_orig_RS = nil "
        "  end "
        "  if __MCP_orig_AR ~= nil then "
        "    DiplomacyManager.AddResponse = __MCP_orig_AR "
        "    __MCP_orig_AR = nil "
        "  end "
        "end) "
        "if __MCP_orig_OIDS ~= nil then "
        "  OnSelectInitialDiplomacyStatement = __MCP_orig_OIDS "
        "  __MCP_orig_OIDS = nil "
        "end "
        "if __MCP_orig_OCDR ~= nil then "
        "  OnSelectConversationDiplomacyStatement = __MCP_orig_OCDR "
        "  __MCP_orig_OCDR = nil "
        "end "
        "__MCP_managed_ids = nil "
        "__MCP_diplo_proposal_id = nil "
        'print("DIPLOSHIM|removed") '
        f'print("{SENTINEL}")'
    )


def build_diplo_shim_health_check_lua() -> str:
    """Verify a diplo wrapper is in place (either hook path)."""
    return (
        'print("DIPLOSHIM_HEALTH|" .. tostring(__MCP_orig_RS ~= nil '
        "  or __MCP_orig_OIDS ~= nil)) "
        f'print("{SENTINEL}")'
    )


async def install_diplo_shim(
    conn: GameConnection, managed_ids: tuple[int, ...]
) -> str:
    """Install the diplo proposal interception shim in the
    DiplomacyActionView state."""
    index = await conn.state_index_for(DIPLO_SHIM_STATE)
    if index is None:
        log.warning("Diplo shim: %s state not found", DIPLO_SHIM_STATE)
        return "absent"
    lines = await conn.execute_in_named_state(
        DIPLO_SHIM_STATE, build_diplo_shim_install_lua(managed_ids)
    )
    status = next(
        (l[10:] for l in lines if l.startswith("DIPLOSHIM|")), "unknown"
    )
    log.info("Diplo shim: %s", status)
    return status


# ---------------------------------------------------------------------------
# Diplo proposal presentation (agent -> human) and execution (human -> agent)
# ---------------------------------------------------------------------------


def build_open_diplo_session_lua(
    agent_pid: int, human_pid: int, session_str: str
) -> str:
    """Lua (gamecore state) that opens a synthetic AI-initiated session for
    a mailbox proposal.

    ``RequestSession(agent, human, str)`` looks to the engine exactly like a
    genuine AI proposal: it fires ``Events.DiplomacyStatement`` and the
    DiplomacyActionView opens in conversation mode with the native
    Accept/Decline buttons.  The human is the responder, so nothing
    auto-resolves.  Runs in the gamecore state on purpose — the diplo shim
    in the DiplomacyActionView state only sees calls made from that state.
    """
    return (
        f"DiplomacyManager.RequestSession({agent_pid}, {human_pid}, "
        f'"{session_str}") '
        "local sid = DiplomacyManager.FindOpenSessionID("
        f"{human_pid}, {agent_pid}) "
        'print("DIPLO_SESSION_OPENED|" .. tostring(sid)) '
        f'print("{SENTINEL}")'
    )


def build_set_diplo_proposal_lua(agent_pid: int, proposal_id: str) -> str:
    """Lua (DiplomacyActionView state) that arms the AddResponse wrapper for
    an about-to-be-presented proposal.

    Mirrors ``build_force_deal_buttons_lua``: the flag tells the shim which
    mailbox proposal the human is about to answer, so its AddResponse
    wrapper can report ``MCPDIPLO_RESPONDED`` with the right id.
    """
    return (
        f"__MCP_diplo_proposal_id = \"{proposal_id}\" "
        'print("DIPLO_FLAG_SET") '
        f'print("{SENTINEL}")'
    )


def build_clear_diplo_flag_lua() -> str:
    """Lua (DiplomacyActionView state) that clears the proposal flag."""
    return (
        "__MCP_diplo_proposal_id = nil "
        'print("DIPLO_FLAG_CLEARED") '
        f'print("{SENTINEL}")'
    )


def build_dismiss_leader_screen_lua() -> str:
    """Lua (DiplomacyActionView state) that closes the diplomacy leader
    screen through the view's own ``Close()`` — the same teardown path as
    the Goodbye button.

    MUST run in the DiplomacyActionView context
    (``conn.execute_in_named_state(DIPLO_SHIM_STATE, ...)``): ``Close`` is
    a file-scope global of that state, absent elsewhere.

    No raw-hide fallback on failure, deliberately: SetHide/HideLeaderScreen
    skip the view's teardown and unbalance the engine's bulk-hide
    bookkeeping — live-observed as a fully input-blocked (frozen) UI,
    released only by this ``Close()``. If ``Close()`` fails, the screen is
    left visible for the human to close manually, and the chunk reports
    ``ERR:DISMISS_FAILED|...`` instead of a success marker so callers can
    surface it.
    """
    return (
        "local okD, errD = pcall(Close) "
        "if okD then "
        '  print("DIPLO_VIEW_DISMISSED") '
        "else "
        '  print("ERR:DISMISS_FAILED|" .. tostring(errD)) '
        "end "
        f'print("{SENTINEL}")'
    )


def build_send_diplo_notification_lua(
    human_pid: int, agent_pid: int, proposal_id: str, summary: str
) -> str:
    """Lua (gamecore state) that sends a clickable diplo notification to
    the human.

    Same pattern as ``build_send_deal_notification_lua`` but with the
    ``MCPDIPLO:`` marker so the notification click handler routes the click
    to the diplo path.
    """
    safe_summary = summary.replace("\\", "\\\\").replace("'", "\\'")
    return (
        f"{lua_user_notification()}\n"
        f"local pid = {human_pid} "
        "local how = mcpSendUserNotification(pid, "
        f"'MCPDIPLO:{proposal_id}', "
        f"'{safe_summary}') "
        f'print("DIPLO_NOTIFY_SENT|{proposal_id}|" .. how) '
        f'print("{SENTINEL}")'
    )


# ---------------------------------------------------------------------------
# Chat shim — wraps Network.SendChat in the ChatPanel state
# ---------------------------------------------------------------------------

CHAT_SHIM_STATE = "ChatPanel"
WORLDTRACKER_STATE = "WorldTracker"

def build_chat_shim_install_lua() -> str:
    """Lua that wraps ParseInputChatString in the ChatPanel state.

    Idempotent re-arm (same pattern as the deal shim,
    build_deal_shim_install_lua): the original is captured once in
    ``__MCP_orig_ParseInputChatString`` and called through a local upvalue, so
    repeated installs never stack wrappers.  The wrapper hex-encodes the
    human's parsed text and prints an ``MCPCHAT|SEND|...`` line drained by the
    deal monitor, then echoes the human's own message into the chat log
    (``Network.SendChat`` does not echo locally in single-player).  It delegates
    to the original so ``SendChat`` continues normally (clear box, sent sound).

    Why ParseInputChatString and not Network.SendChat: ``Network`` is a
    read-only table in the ChatPanel state (assignment raises "Attempt to
    modify read-only table"), but ``ParseInputChatString`` is a plain global
    (declared in ChatLogic.lua, include()'d into the ChatPanel state) and thus
    writable — the same kind of hook the deal shim uses for IsAutoPropose /
    UpdateDealStatus.  It is called once per message inside SendChat
    (ChatPanel.lua:301), on Enter-key commit.
    """
    return load_lua_template("chat_shim.lua").replace("__MCP_SENTINEL_TAG__", SENTINEL)


def build_chat_shim_uninstall_lua() -> str:
    """Restore the original ParseInputChatString in the ChatPanel state."""
    return (
        "if __MCP_orig_ParseInputChatString ~= nil then "
        "  ParseInputChatString = __MCP_orig_ParseInputChatString "
        "  __MCP_orig_ParseInputChatString = nil "
        "end "
        'print("CHATSHIM|removed") '
        f'print("{SENTINEL}")'
    )


async def install_chat_shim(conn: GameConnection) -> str:
    """Install the chat shim in the ChatPanel state. Returns status string."""
    index = await conn.state_index_for(CHAT_SHIM_STATE)
    if index is None:
        log.warning("Chat shim: %s state not found", CHAT_SHIM_STATE)
        return "absent"
    lines = await conn.execute_in_named_state(
        CHAT_SHIM_STATE, build_chat_shim_install_lua()
    )
    status = next(
        (l[9:] for l in lines if l.startswith("CHATSHIM|")), "unknown"
    )
    log.info("Chat shim: %s", status)
    return status


def build_unhide_chat_lua() -> str:
    """Lua (WorldTracker state) that force-shows the chat panel in single-player.

    Reverses the WorldTracker.LateInitialize gate (which hides the chat panel and
    its toggle checkbox when not in network multiplayer) by calling the global
    ``UpdateChatPanel(false)`` and unhiding ``ChatCheck``.  Idempotent: safe to
    call repeatedly.  ``UpdateChatPanel`` sets the internal ``m_hideChat`` flag,
    the container hide, and the checkbox check, so the WorldTracker's own
    resize/show-hide logic stays consistent.
    """
    return (
        "UpdateChatPanel(false) "
        "Controls.ChatCheck:SetHide(false) "
        'print("CHATUNHID") '
        f'print("{SENTINEL}")'
    )


def build_send_chat_message_lua(
    from_pid: int, to_pid: int, text: FreeText
) -> str:
    """Lua (ChatPanel state) that renders one message into the human's chat log.

    Calls the global ``OnChat`` so the message uses the native render path:
    sender name from ``PlayerConfigurations[from_pid]``, whisper color, and a
    diplomacy-ribbon portrait flash via ``LuaEvents.ChatPanel_OnChatReceived``.
    ``OnChat`` and ``ChatTargetTypes`` are globals in the ChatPanel state.

    ``text`` must be a :class:`FreeText` (wrap server-written messages in
    ``FreeText(...)``); a plain ``str`` is refused so agent text cannot get
    here without going through the quoting.
    """
    if not isinstance(text, FreeText):
        raise TypeError("chat text must be a FreeText")
    # A raw line break shows as a missing-character box in the chat panel
    # (seen live 2026-12-05); the game's own tag is used instead.
    text = FreeText(text.raw().replace("\r", "").replace("\n", "[NEWLINE]"))
    return (
        f"local fromP = {int(from_pid)} "
        f"local toP = {int(to_pid)} "
        f"local text = {text.quoted()} "
        "OnChat(fromP, toP, text, ChatTargetTypes.CHATTARGET_PLAYER, true) "
        'print("CHATSENT") '
        f'print("{SENTINEL}")'
    )


# ---------------------------------------------------------------------------
# Deal injection and native-screen presentation
# ---------------------------------------------------------------------------


def build_inject_deal_lua(
    human_pid: int, agent_pid: int, proposal
) -> str:
    """Lua (InGame) that injects a mailbox proposal into the OUTGOING working deal.

    The native trade screen always reads from OUTGOING, so this is how an
    incoming proposal from an agent becomes visible to the human.
    ``proposal`` is a :class:`~civ_mcp.deal_mailbox.PendingProposal`.
    """
    # Build item-adding snippets
    items_lua: list[str] = []
    for item in proposal.items_from_proposer:
        items_lua.append(_lua_add_deal_item("fromP", item))
    for item in proposal.items_from_target:
        items_lua.append(_lua_add_deal_item("toP", item))

    return (
        f"{lua_agreement_duration_helper()}\n"
        f"{lua_deal_validity_helper()}\n"
        f"local me = {human_pid} "
        f"local other = {agent_pid} "
        # Use the agent as the item source for their offers,
        # the human as the source for what the agent requests.
        f"local fromP = {agent_pid} "
        f"local toP = {human_pid} "
        "DealManager.ClearWorkingDeal(0, me, other) "
        "local deal = DealManager.GetWorkingDeal(0, me, other) "
        "if not deal then "
        ' print("INJECT_FAILED|no deal object") '
        f' print("{SENTINEL}") '
        " return "
        "end "
        + " ".join(items_lua)
        + " "
        # A deal that has become invalid since it was proposed (e.g. the
        # giver traded the resource away) is never shown to the human.
        + lua_deal_validity_gate("DealManager.ClearWorkingDeal(0, me, other)")
        + 'print("INJECTED|" .. tostring(deal:GetItemCount()) .. " items") '
        f'print("{SENTINEL}")'
    )


def build_present_deal_lua(human_pid: int, agent_pid: int) -> str:
    """Lua (InGame) that opens a MAKE_DEAL session for an injected deal."""
    return (
        f"DiplomacyManager.RequestSession({human_pid}, {agent_pid}, "
        '"MAKE_DEAL") '
        "local sid = DiplomacyManager.FindOpenSessionID("
        f"{human_pid}, {agent_pid}) "
        'print("SESSION_OPENED|" .. tostring(sid)) '
        f'print("{SENTINEL}")'
    )


def build_force_deal_buttons_lua(
    agent_pid: int, proposal_id: str
) -> str:
    """Lua (DiplomacyDealView) that forces Accept/Refuse buttons and sets
    the leader dialog to show the proposal is from a managed civ."""
    return (
        # Set the managed-deal flag so IsAutoPropose returns false.
        f"__MCP_managed_deal = true "
        # Show Accept/Refuse, hide AI evaluation.
        "Controls.AcceptDeal:SetHide(false) "
        "Controls.AcceptDeal:LocalizeAndSetText("
        '"LOC_DIPLOMACY_DEAL_ACCEPT_DEAL") '
        "Controls.RefuseDeal:SetHide(false) "
        "Controls.RefuseDeal:LocalizeAndSetText("
        '"LOC_DIPLOMACY_DEAL_REFUSE_DEAL") '
        "Controls.EqualizeDeal:SetHide(true) "
        # Leader dialog: name the proposer.
        f"local cfg = PlayerConfigurations[{agent_pid}] "
        "local name = cfg and "
        "  Locale.Lookup(cfg:GetLeaderName()) or 'Unknown' "
        "Controls.LeaderDialog:SetText("
        "  name .. ' proposes the following deal:') "
        # Store the proposal id so the SendWorkingDeal wrapper can include it.
        f'__MCP_deal_proposal_id = "{proposal_id}" '
        'print("DEAL_BUTTONS_READY") '
        f'print("{SENTINEL}")'
    )


def build_clear_deal_flag_lua() -> str:
    """Lua (DiplomacyDealView) that clears the managed-deal flag."""
    return (
        "__MCP_managed_deal = false "
        "__MCP_deal_proposal_id = nil "
        'print("DEAL_FLAG_CLEARED") '
        f'print("{SENTINEL}")'
    )


# ---------------------------------------------------------------------------
# Notification helpers
# ---------------------------------------------------------------------------


def build_notification_handler_lua() -> str:
    """Lua (InGame) that registers a click handler for deal and diplo
    notifications.

    On ``Events.NotificationActivated``, checks if the notification is one of
    ours (message starts with ``MCPDEAL:``, ``MCPDIPLO:`` or ``MCPCHAT:``),
    extracts the proposal id, and prints ``MCPDEAL_CLICK|...`` or
    ``MCPDIPLO_CLICK|...``.  For ``MCPCHAT:`` the id is the player id of the
    civ that sent the chat message, printed as ``MCPCHAT_CLICK|...``.

    Always removes any previously installed handler before (re-)installing,
    so a running game upgraded from an earlier handler version (which only
    matched ``MCPDEAL:``) does not keep both.
    """
    return (
        "if __MCP_note_handler ~= nil then "
        "  pcall(function() "
        "    Events.NotificationActivated.Remove(__MCP_note_handler) end) "
        "  __MCP_note_handler = nil "
        "end "
        "__MCP_note_handler = function(pid, nid, byUser) "
        "  if not byUser then return end "
        "  if pid ~= Game.GetLocalPlayer() then return end "
        "  local n = NotificationManager.Find(pid, nid) "
        "  if not n then return end "
        "  local msg = n:GetMessage() "
        "  if not msg then return end "
        "  local verb = nil "
        '  if msg:find("MCPDEAL:") then '
        '    verb = "MCPDEAL_CLICK" '
        '  elseif msg:find("MCPDIPLO:") then '
        '    verb = "MCPDIPLO_CLICK" '
        '  elseif msg:find("MCPCHAT:") then '
        '    verb = "MCPCHAT_CLICK" '
        "  else return end "
        '  local proposalId = msg:match("MCP%a+:(.*)") '
        "  NotificationManager.Dismiss(pid, nid) "
        '  print(verb .. "|" .. tostring(proposalId) '
        '    .. "|pid=" .. tostring(pid)) '
        "end "
        "Events.NotificationActivated.Add(__MCP_note_handler) "
        'print("NOTE_HANDLER|installed") '
        f'print("{SENTINEL}")'
    )


def build_send_deal_notification_lua(
    human_pid: int, agent_pid: int, proposal_id: str, summary: str
) -> str:
    """Lua (InGame) that sends a clickable deal notification to the human.

    The proposal id is embedded in the message string (hidden from the player)
    and extracted by the click handler.  The summary is what the player sees.
    """
    # Escape single quotes in summary for Lua string.
    safe_summary = summary.replace("\\", "\\\\").replace("'", "\\'")
    return (
        f"{lua_user_notification()}\n"
        f"local pid = {human_pid} "
        "local how = mcpSendUserNotification(pid, "
        f"'MCPDEAL:{proposal_id}', "
        f"'{safe_summary}') "
        f'print("NOTIFY_SENT|{proposal_id}|" .. how) '
        f'print("{SENTINEL}")'
    )


# ---------------------------------------------------------------------------
# Execution — forced-deal primitive
# ---------------------------------------------------------------------------


def build_execute_deal_lua(
    proposal, accepter_pid: int
) -> str:
    """Lua (InGame) that executes a mailbox proposal via the forced-deal
    primitive (``SendWorkingDeal(ACCEPTED, …)`` with no ``PROPOSED``).

    The accepter is on the clock by definition, so the local-player slot is
    already correct.  Follows with the ``_lua_close_diplo_session()`` teardown
    because a forced deal leaves an open diplomacy session behind.
    """
    from civ_mcp.lua._helpers import _lua_close_diplo_session

    proposer_pid = proposal.from_player
    # Build item-adding snippets
    items_lua: list[str] = []
    for item in proposal.items_from_proposer:
        items_lua.append(_lua_add_deal_item(str(item.from_player_id), item))
    for item in proposal.items_from_target:
        items_lua.append(_lua_add_deal_item(str(item.from_player_id), item))

    return (
        f"{lua_agreement_duration_helper()}\n"
        f"{lua_deal_validity_helper()}\n"
        f"local me = {accepter_pid} "
        f"local other = {proposer_pid} "
        "DealManager.ClearWorkingDeal(0, me, other) "
        "local deal = DealManager.GetWorkingDeal(0, me, other) "
        "if not deal then "
        ' print("EXEC_FAILED|no deal object") '
        f' print("{SENTINEL}") '
        " return "
        "end "
        + " ".join(items_lua)
        + " "
        # The forced-deal primitive skips the engine's own validation, and an
        # invalid deal just does not happen: check first, as the native
        # screen does before it enables Accept.
        + lua_deal_validity_gate("DealManager.ClearWorkingDeal(0, me, other)")
        + "DealManager.SendWorkingDeal(1, me, other) "
        f"{_lua_close_diplo_session()} "
        'print("DEAL_EXECUTED|" .. tostring(deal:GetItemCount()) .. " items") '
        f'print("{SENTINEL}")'
    )


# ---------------------------------------------------------------------------
# Item serialisation helpers
# ---------------------------------------------------------------------------

# Map item type names to DealItemTypes enum members for Lua.
_DEAL_ITEM_TYPE_LUA: dict[str, str] = {
    "GOLD": "DealItemTypes.GOLD",
    "RESOURCE": "DealItemTypes.RESOURCES",
    "AGREEMENT": "DealItemTypes.AGREEMENTS",
    "FAVOR": "DealItemTypes.FAVOR",
    "CITY": "DealItemTypes.CITIES",
    "GREAT_WORK": "DealItemTypes.GREATWORK",
}


def _lua_add_deal_item(from_var: str, item) -> str:
    """One Lua snippet adding a :class:`SerializedDealItem` to ``deal``.

    ``from_var`` is the Lua variable/expression for the player id that
    *provides* the item (e.g. ``"me"`` or ``"other"``).

    Agreement ``subtype`` has two encodings (see :class:`SerializedDealItem`):
    agent-constructed items carry the enum *name* (rendered as
    ``DealAgreementTypes.<name>``); human-constructed items carry the enum's
    integer value (rendered bare, since the enum members are ints).  Alliance
    items additionally need ``SetValueType`` with the ``GameInfo.Alliances``
    index — agent items carry the type *name* and resolve it in Lua; human
    items carry the int ``value_type`` straight from the engine.
    """
    t = item.item_type.upper()
    dt = _DEAL_ITEM_TYPE_LUA.get(t, "DealItemTypes.GOLD")
    amount = item.amount
    duration = item.duration

    if t == "GOLD":
        return (
            f"do local gi = deal:AddItemOfType({dt}, {from_var}) "
            f"if gi then gi:SetAmount({amount}) "
            f"gi:SetDuration({duration}) end end "
        )
    elif t == "RESOURCE":
        # Agent-constructed items carry the resource type name (resolve via
        # GameInfo here); human-constructed items carry the int value_type
        # from the engine.
        if item.value_type is not None and item.value_type >= 0:
            vt = f"{int(item.value_type)}"
        elif item.name:
            q = lua_quote(item.name)
            vt = f"(GameInfo.Resources[{q}] and GameInfo.Resources[{q}].Index or -1)"
        else:
            vt = "-1"
        return lua_resource_deal_item(from_var, vt, amount, duration)
    elif t == "FAVOR":
        return (
            f"do local fi = deal:AddItemOfType({dt}, {from_var}) "
            f"if fi then fi:SetAmount({amount}) end end "
        )
    elif t == "AGREEMENT":
        sub = item.subtype
        if isinstance(sub, str) and sub:
            sub_expr = f"DealAgreementTypes.{sub}"
        else:
            sub_expr = str(sub)  # int — enum members are ints, so this works
        # Duration: read from the engine's list of possible deal items before
        # the item is added, as the native trade screen does
        # (DiplomacyDealView.lua PopulateAvailableAgreements ->
        # OnClickAvailableAgreement).  mcpAgreementDuration comes from
        # lua_agreement_duration_helper(); me/other are the deal's parties.
        # A human-constructed item carries the duration the engine reported
        # for it, used only when the lookup finds nothing.
        dur_expr = f"mcpAgreementDuration(deal, {from_var}, me, other, {sub_expr})"
        if duration and duration > 0:
            dur_expr += f" or {duration}"
        parts = [
            f"ai:SetSubType({sub_expr})",
            "if dur then ai:SetDuration(dur) end",
        ]
        has_vt = item.value_type is not None and item.value_type >= 0
        # Joint war: ValueType = the TARGET player ID, plus the WarType
        # parameter (native flow: DiplomacyDealView.lua
        # OnSelectAgreementOption).  Without the
        # ValueType the item is a joint war against nobody — invalid — and
        # the engine's deal validation silently drops it (live-observed as
        # an empty deal table).  Detected in LUA so both subtype encodings
        # work: agent items carry the enum NAME (DealAgreementTypes.JOINT_WAR),
        # human items the enum's integer value — both compare equal to
        # DealAgreementTypes.JOINT_WAR.
        if has_vt:
            parts.append(
                f"if {sub_expr} == DealAgreementTypes.JOINT_WAR then "
                f"ai:SetValueType({item.value_type}) "
                'pcall(function() local w = GameInfo.Wars["JOINT_WAR"] '
                'if w then ai:SetParameterValue("WarType", w.Index) end end) '
                "end"
            )
        # Alliance items additionally need SetValueType with the
        # GameInfo.Alliances index.  Detect in Lua so it works for both
        # encodings (agent name → DealAgreementTypes.ALLIANCE; human int →
        # the enum's integer value).
        at = getattr(item, "alliance_type", "") or ""
        if at:
            # Agent item: resolve the index by alliance-type name.
            vt_lua = (
                f'pcall(function() local r=GameInfo.Alliances["ALLIANCE_{at.upper()}"] '
                f"if r then ai:SetValueType(r.Index) end end)"
            )
        elif has_vt:
            # Human item: int alliance-type index straight from the engine.
            vt_lua = f"ai:SetValueType({item.value_type})"
        else:
            vt_lua = ""
        if vt_lua:
            parts.append(
                f"if {sub_expr} == DealAgreementTypes.ALLIANCE then {vt_lua} end"
            )
        return (
            f"do local dur = {dur_expr} "
            f"local ai = deal:AddItemOfType({dt}, {from_var}) "
            f"if ai then {' '.join(parts)} end end "
        )
    elif t == "CITY":
        return (
            f"do local ci = deal:AddItemOfType({dt}, {from_var}) "
            f"if ci then ci:SetValueType({item.value_type}) end end "
        )
    elif t == "GREAT_WORK":
        return (
            f"do local gw = deal:AddItemOfType({dt}, {from_var}) "
            f"if gw then gw:SetValueType({item.value_type}) end end "
        )
    else:
        return f"-- unsupported deal item type: {t} "
