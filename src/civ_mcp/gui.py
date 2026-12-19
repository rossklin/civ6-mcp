"""The server window: runs the MCP server and connects it to the game.

``civ-mcp`` opens this window. The MCP endpoint starts serving at once, but
tools are refused until the operator presses Connect, which installs the
handoff hook and the shims in the running game (server.connect_game). The
window then lists the major civs. The operator makes civs agent seats
("managed") or gives them back to the built-in AI, releases claimed seats,
and switches run_lua on or off. Closing the window gives the game back to
the human (server.disconnect_game) before the server stops.

Threads: tkinter owns the main thread. The server, its AppContext and every
game call live on an asyncio loop in a background thread. The window hands
that loop coroutines (``ServerThread.submit``) and redraws from a snapshot
it asks the loop for once a second, so it never touches server state itself
and never blocks on the game.
"""

from __future__ import annotations

import asyncio
import logging
import re
import signal
import threading
import time
import tkinter as tk
from concurrent.futures import Future
from dataclasses import dataclass, field
from tkinter import messagebox, ttk
from typing import Any, Coroutine

from civ_mcp import handoff, server

log = logging.getLogger(__name__)

_POLL_MS = 1000
# How long closing the window waits for the game to be given back.
_CLOSE_TIMEOUT_S = 20.0

_GREEN = "#2e7d32"
_AMBER = "#e0a800"
_RED = "#c62828"
_GREY = "#9e9e9e"

# First word of an install step's status (see handoff.install_all).
_OK_STATUSES = {"installed", "updated", "present"}


class ServerThread:
    """The asyncio loop thread that owns the server."""

    def __init__(self) -> None:
        self.loop = asyncio.new_event_loop()
        self.app: server.AppContext | None = None
        self.http: Any = None
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._main, name="mcp-server", daemon=True)

    def start(self) -> None:
        self._thread.start()
        self._ready.wait()

    def join(self, timeout: float) -> None:
        self._thread.join(timeout)

    @property
    def alive(self) -> bool:
        return self._thread.is_alive()

    def _main(self) -> None:
        asyncio.set_event_loop(self.loop)
        try:
            self.loop.run_until_complete(self._serve())
        except Exception:
            log.exception("The MCP server stopped with an error")
        finally:
            self._ready.set()

    async def _serve(self) -> None:
        try:
            self.app = server.build_app_context()
            server.set_app_context(self.app)
            self.http = server.build_http_server()
        finally:
            self._ready.set()
        await self.http.serve()

    def submit(self, coro: Coroutine[Any, Any, Any]) -> Future:
        return asyncio.run_coroutine_threadsafe(coro, self.loop)

    async def stop(self) -> None:
        """Give the game back, then stop serving. Runs on the loop."""
        # The game is given back first: once the HTTP server is told to exit,
        # serve() returns and this loop stops running.
        try:
            await server.close_app(self.app)
        finally:
            self.http.should_exit = True


@dataclass
class Snapshot:
    """What the window shows, copied on the loop thread."""

    serving: bool
    connected: bool
    reachable: bool
    lua_enabled: bool
    turn: int | None
    local_player: int | None
    report: dict[str, str]
    roster: dict[int, tuple[str, str, bool]]
    human_id: int
    agent_ids: tuple[int, ...]
    # Managed player id -> client name of the claim, or None while free.
    claims: dict[int, str | None] = field(default_factory=dict)


async def _take_snapshot(runner: ServerThread) -> Snapshot:
    app = runner.app
    own = app.keeper.last_ownership
    return Snapshot(
        serving=bool(getattr(runner.http, "started", False)),
        connected=app.connected,
        reachable=app.keeper.last_poll_ok,
        lua_enabled=app.lua_enabled,
        turn=own.turn if own else None,
        local_player=own.local_player if own else None,
        report=dict(app.keeper.last_report),
        roster=dict(app.roster),
        human_id=app.handoff_config.human_id,
        agent_ids=app.handoff_config.agent_ids,
        claims={
            seat.player_id: (seat.client_name or "unknown client") if seat.claimed else None
            for seat in app.seats.seats
        },
    )


def _status_colour(status: str) -> str:
    word = re.split(r"[|,: ]", status.strip(), maxsplit=1)[0]
    if word in _OK_STATUSES:
        return _GREEN
    if word == "absent":
        return _AMBER
    return _RED


class ServerWindow:
    def __init__(self, root: tk.Tk, runner: ServerThread) -> None:
        self.root = root
        self.runner = runner
        self.app = runner.app
        self._snapshot: Snapshot | None = None
        self._snapshot_future: Future | None = None
        # Operator actions still running: (future, what it was).
        self._actions: list[tuple[Future, str]] = []
        self._closing: Future | None = None
        self._close_deadline = 0.0

        root.title("Civ 6 MCP server")
        root.minsize(720, 520)
        root.protocol("WM_DELETE_WINDOW", self.close)
        self._build()
        self._tick()

    # -- layout --

    def _build(self) -> None:
        pad = {"padx": 8, "pady": 4}
        outer = ttk.Frame(self.root, padding=8)
        outer.pack(fill="both", expand=True)

        game = ttk.LabelFrame(outer, text="Game", padding=6)
        game.pack(fill="x", **pad)
        self.connect_btn = ttk.Button(game, text="Connect", command=self._connect)
        self.connect_btn.grid(row=0, column=0, sticky="w")
        self.disconnect_btn = ttk.Button(
            game, text="Disconnect", command=self._disconnect
        )
        self.disconnect_btn.grid(row=0, column=1, sticky="w", padx=(6, 0))
        self.conn_light = tk.Label(game, text="●", fg=_GREY, font=("Segoe UI", 14))
        self.conn_light.grid(row=0, column=2, padx=(12, 4))
        self.conn_text = ttk.Label(game, text="Not connected")
        self.conn_text.grid(row=0, column=3, sticky="w")
        self.endpoint_text = ttk.Label(game, text="", foreground="#555")
        self.endpoint_text.grid(row=1, column=0, columnspan=4, sticky="w", pady=(4, 0))
        self.lua_var = tk.BooleanVar(value=False)
        self.lua_check = ttk.Checkbutton(
            game,
            text="Allow run_lua (development only: agents can run any Lua in the game)",
            variable=self.lua_var,
            command=self._toggle_lua,
        )
        self.lua_check.grid(row=2, column=0, columnspan=4, sticky="w", pady=(4, 0))

        self.hooks = ttk.LabelFrame(outer, text="Installed in the game", padding=6)
        self.hooks.pack(fill="x", **pad)
        self._hook_rows: dict[str, tuple[tk.Label, ttk.Label]] = {}
        self.hooks_empty = ttk.Label(self.hooks, text="Nothing installed yet.")
        self.hooks_empty.grid(row=0, column=0, sticky="w")

        players = ttk.LabelFrame(outer, text="Players", padding=6)
        players.pack(fill="both", expand=True, **pad)
        columns = ("id", "civ", "leader", "alive", "control", "seat", "turn")
        self.tree = ttk.Treeview(
            players, columns=columns, show="headings", height=10, selectmode="browse"
        )
        widths = {"id": 40, "civ": 130, "leader": 150, "alive": 80,
                  "control": 100, "seat": 170, "turn": 70}
        titles = {"id": "ID", "civ": "Civilization", "leader": "Leader",
                  "alive": "Status", "control": "Control", "seat": "Seat",
                  "turn": "Turn"}
        for col in columns:
            self.tree.heading(col, text=titles[col])
            self.tree.column(col, width=widths[col], anchor="w", stretch=col in ("civ", "leader", "seat"))
        self.tree.tag_configure("claimed", foreground=_GREEN)
        self.tree.tag_configure("free", foreground=_AMBER)
        self.tree.tag_configure("dead", foreground=_GREY)
        self.tree.pack(fill="both", expand=True)
        self.tree.bind("<<TreeviewSelect>>", lambda _e: self._update_buttons())

        buttons = ttk.Frame(players)
        buttons.pack(fill="x", pady=(6, 0))
        self.manage_btn = ttk.Button(buttons, text="Make managed", command=self._manage)
        self.manage_btn.pack(side="left")
        self.unmanage_btn = ttk.Button(
            buttons, text="Return to built-in AI", command=self._unmanage
        )
        self.unmanage_btn.pack(side="left", padx=(6, 0))
        self.release_btn = ttk.Button(buttons, text="Release seat", command=self._release)
        self.release_btn.pack(side="left", padx=(6, 0))
        self.refresh_btn = ttk.Button(
            buttons, text="Refresh players", command=self._refresh_players
        )
        self.refresh_btn.pack(side="right")

        self.message = ttk.Label(outer, text="", foreground="#555", wraplength=680)
        self.message.pack(fill="x", **pad)

    # -- polling --

    def _tick(self) -> None:
        if self._closing is not None:
            self._wait_for_close()
            return
        if self._snapshot_future is None or self._snapshot_future.done():
            if self._snapshot_future is not None:
                try:
                    self._snapshot = self._snapshot_future.result()
                except Exception:
                    log.warning("Server snapshot failed", exc_info=True)
                self._render()
            if self.runner.alive:
                self._snapshot_future = self.runner.submit(_take_snapshot(self.runner))
            else:
                self._show("The MCP server has stopped; see the console log.", error=True)
        self._check_actions()
        self.root.after(_POLL_MS, self._tick)

    def _check_actions(self) -> None:
        still_running = []
        for fut, what in self._actions:
            if not fut.done():
                still_running.append((fut, what))
                continue
            exc = fut.exception()
            if exc is None:
                self._show(f"{what}: done.")
            else:
                log.warning("%s failed: %s", what, exc)
                self._show(f"{what} failed: {exc}", error=True)
        self._actions = still_running
        self._update_buttons()

    def _run(self, what: str, coro: Coroutine[Any, Any, Any]) -> None:
        self._show(f"{what}…")
        self._actions.append((self.runner.submit(coro), what))
        self._update_buttons()

    def _show(self, text: str, error: bool = False) -> None:
        self.message.configure(text=text, foreground=_RED if error else "#555")

    # -- rendering --

    def _render(self) -> None:
        snap = self._snapshot
        if snap is None:
            return
        host, port = server.mcp.settings.host, server.mcp.settings.port
        self.endpoint_text.configure(
            text=f"MCP endpoint: http://{host}:{port}/mcp"
            + ("" if snap.serving else " (starting, or failed: see the console log)")
        )
        if not snap.connected:
            colour, text = _GREY, "Not connected"
        elif not snap.reachable:
            colour, text = _RED, "Connected, but the game is not answering (closed, or loading a save?)"
        else:
            on = f"P{snap.local_player}" if snap.local_player is not None else "?"
            colour, text = _GREEN, f"Connected — turn {snap.turn}, local player {on}"
        self.conn_light.configure(fg=colour)
        self.conn_text.configure(text=text)
        # While a toggle is in flight the snapshot may predate it.
        if not self._actions and self.lua_var.get() != snap.lua_enabled:
            self.lua_var.set(snap.lua_enabled)
        self._render_hooks(snap)
        self._render_players(snap)
        self._update_buttons()

    def _render_hooks(self, snap: Snapshot) -> None:
        if not snap.report:
            self.hooks_empty.grid()
            return
        self.hooks_empty.grid_remove()
        for i, (name, status) in enumerate(snap.report.items()):
            if name not in self._hook_rows:
                light = tk.Label(self.hooks, text="●", font=("Segoe UI", 11))
                label = ttk.Label(self.hooks)
                row, col = divmod(i, 2)
                light.grid(row=row, column=col * 2, sticky="w")
                label.grid(row=row, column=col * 2 + 1, sticky="w", padx=(2, 24))
                self._hook_rows[name] = (light, label)
            light, label = self._hook_rows[name]
            colour = _status_colour(status) if snap.connected else _GREY
            shown = status if colour == _RED else re.split(r"[|,]", status)[0]
            if colour == _AMBER:
                shown += " (screen not opened yet)"
            light.configure(fg=colour)
            label.configure(text=f"{name}: {shown}")

    def _render_players(self, snap: Snapshot) -> None:
        tree = self.tree
        wanted = {str(pid) for pid in snap.roster}
        for iid in tree.get_children():
            if iid not in wanted:
                tree.delete(iid)
        for pid in sorted(snap.roster):
            civ, leader, alive = snap.roster[pid]
            tags: tuple[str, ...] = ()
            if pid == snap.human_id:
                control, seat = "Human", ""
            elif pid in snap.agent_ids:
                control = "Managed"
                client = snap.claims.get(pid)
                seat = f"claimed by {client}" if client else "free"
                tags = ("claimed",) if client else ("free",)
            else:
                control, seat = "Built-in AI", ""
            if not alive:
                tags = ("dead",)
            turn = "▶ playing" if snap.connected and pid == snap.local_player else ""
            values = (pid, civ, leader, "alive" if alive else "eliminated",
                      control, seat, turn)
            if tree.exists(str(pid)):
                tree.item(str(pid), values=values, tags=tags)
            else:
                tree.insert("", "end", iid=str(pid), values=values, tags=tags)

    def _selected(self) -> int | None:
        sel = self.tree.selection()
        return int(sel[0]) if sel else None

    def _update_buttons(self) -> None:
        snap = self._snapshot
        busy = bool(self._actions) or self._closing is not None
        connected = bool(snap and snap.connected)

        def _set(btn: ttk.Button, on: bool) -> None:
            btn.state(["!disabled"] if on and not busy else ["disabled"])

        _set(self.connect_btn, snap is not None and not connected)
        _set(self.disconnect_btn, connected)
        _set(self.refresh_btn, connected)
        _set(self.lua_check, snap is not None)
        pid = self._selected()
        builtin = managed = claimed = False
        if snap is not None and pid is not None and connected:
            alive = snap.roster.get(pid, ("", "", False))[2]
            managed = pid in snap.agent_ids
            builtin = alive and not managed and pid != snap.human_id
            claimed = managed and snap.claims.get(pid) is not None
        _set(self.manage_btn, builtin)
        _set(self.unmanage_btn, managed)
        _set(self.release_btn, claimed)

    # -- actions --

    def _connect(self) -> None:
        self._run("Connect", server.connect_game(self.app))

    def _disconnect(self) -> None:
        self._run("Disconnect", server.disconnect_game(self.app))

    def _refresh_players(self) -> None:
        async def refresh() -> None:
            self.app.roster = await handoff.get_roster(self.app.conn)
            if not self.app.roster:
                raise RuntimeError("the game returned no players; see the console log")

        self._run("Refresh players", refresh())

    def _manage(self) -> None:
        pid = self._selected()
        if pid is not None:
            self._run(f"Make P{pid} managed", server.set_player_managed(self.app, pid, True))

    def _unmanage(self) -> None:
        pid = self._selected()
        if pid is None:
            return
        client = self._snapshot.claims.get(pid) if self._snapshot else None
        if client and not messagebox.askyesno(
            "Return to built-in AI",
            f"P{pid}'s seat is claimed by {client}. Return P{pid} to the "
            "built-in AI anyway? Its agent's seat token stops working, and if "
            "its turn is in progress the built-in AI finishes it.",
            parent=self.root,
        ):
            return
        self._run(
            f"Return P{pid} to the built-in AI",
            server.set_player_managed(self.app, pid, False),
        )

    def _release(self) -> None:
        pid = self._selected()
        if pid is None:
            return

        async def release() -> None:
            if not server.release_seat_by_operator(self.app, pid):
                raise RuntimeError(f"P{pid}'s seat was not claimed")

        self._run(f"Release P{pid}'s seat", release())

    def _toggle_lua(self) -> None:
        enabled = self.lua_var.get()

        async def toggle() -> None:
            self.app.lua_enabled = enabled
            if enabled:
                log.warning(
                    "run_lua is ENABLED: connected agents can run arbitrary Lua "
                    "in the game. Use for development only."
                )
            else:
                log.info("run_lua is disabled")

        self._run("Allow run_lua" if enabled else "Disallow run_lua", toggle())

    # -- closing --

    def close(self) -> None:
        if self._closing is not None:
            return
        self._show("Giving the game back to the human and stopping the server…")
        if not self.runner.alive:
            self.root.destroy()
            return
        self._closing = self.runner.submit(self.runner.stop())
        self._close_deadline = time.monotonic() + _CLOSE_TIMEOUT_S
        self._update_buttons()

    def _wait_for_close(self) -> None:
        if self._closing.done() or time.monotonic() >= self._close_deadline:
            if not self._closing.done():
                log.warning("Shutdown did not finish in %.0f s; closing anyway", _CLOSE_TIMEOUT_S)
            elif self._closing.exception() is not None:
                log.warning("Shutdown failed: %s", self._closing.exception())
            self.root.destroy()
            return
        self.root.after(200, self._tick)


def main() -> None:
    """Entry point of ``civ-mcp``: open the server window."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    runner = ServerThread()
    runner.start()
    if runner.app is None:
        raise SystemExit("civ-mcp: the server could not start; see the log above")
    root = tk.Tk()
    window = ServerWindow(root, runner)
    # Ctrl+C in the console closes the window the same way, giving the game
    # back first. Tk only lets Python run between events, which the window's
    # once-a-second poll provides.
    signal.signal(signal.SIGINT, lambda *_: root.after(0, window.close))
    root.mainloop()
    runner.join(timeout=5.0)


if __name__ == "__main__":
    main()
