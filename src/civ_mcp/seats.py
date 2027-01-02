"""Seat registry — maps each agent to the player it drives.

One MCP server process owns the single FireTuner connection and
serves several agents at once (plus a human playing in the game UI).  An agent
claims a *seat*: the player id it is allowed to issue commands for.

Claiming a seat returns a secret *seat token*, and whoever presents the token
owns the seat.  Ownership is not tied to the MCP session, because a manager
agent and its turn agents share one session while driving different seats: the
manager claims each seat and hands the token to the turn agent that plays it.
The server only runs locally, so the token is a plain random string with no
cryptography behind it.  Tokens live in memory: after a server restart every
seat is free and agents claim again.

Two things hang off a seat:

* **Per-player state.** ``GameState`` carries player-scoped caches (last
  snapshot, pending end-turn flag, diary bookkeeping), so every seat gets its
  own instance sharing the one ``GameConnection``.  Same for the logger and
  spatial tracker, which produce per-agent telemetry.

* **Perspective.** Read queries hardcode ``Game.GetLocalPlayer()``, which under
  handoff resolves to whoever currently holds the human slot.  An agent reading
  during someone else's turn would otherwise see *their* empire.  The active
  seat is published in a ``ContextVar`` and :mod:`civ_mcp.connection` rewrites
  that expression to the seat's player id, so reads always answer for the
  caller's own civ.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import secrets
from collections.abc import Callable, Iterator
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from civ_mcp.connection import GameConnection
    from civ_mcp.game_state import GameState
    from civ_mcp.logger import GameLogger
    from civ_mcp.shared_state import SharedState
    from civ_mcp.spatial import SpatialTracker
    from civ_mcp.telemetry import TelemetryEmitter

log = logging.getLogger(__name__)

# Player id whose perspective read queries should answer for, or None to leave
# Game.GetLocalPlayer() alone.  Set per tool call; ContextVars are per-task, so
# concurrent sessions never see each other's value.
_view_player: ContextVar[int | None] = ContextVar("civ_mcp_view_player", default=None)


def get_view_player() -> int | None:
    """Player id the current tool call reads as, or None for the local player."""
    return _view_player.get()


def set_view_player(player_id: int | None) -> None:
    """Answer read queries as ``player_id`` for the rest of this tool call.

    Each MCP request is handled in its own task with its own context copy, so
    this never leaks into another session's calls or into background services.
    """
    _view_player.set(player_id)


@contextlib.contextmanager
def view_as(player_id: int | None) -> Iterator[None]:
    """Answer read queries as ``player_id`` for the duration of the block."""
    token = _view_player.set(player_id)
    try:
        yield
    finally:
        _view_player.reset(token)


# Seat token presented with the current tool call, or None.  Set by the
# seat_tool wrapper in server.py before the tool body runs; per-task like
# _view_player, so concurrent calls never see each other's token.
_seat_token: ContextVar[str | None] = ContextVar("civ_mcp_seat_token", default=None)


def get_seat_token() -> str | None:
    """Seat token the current tool call was made with, or None."""
    return _seat_token.get()


def set_seat_token(token: str | None) -> None:
    """Record the seat token for the rest of this tool call."""
    _seat_token.set(token)


class SeatBusyError(ValueError):
    """The seat cannot be taken from its holder: a tool call is acting on it."""


@dataclass
class Seat:
    """One player, and the per-player machinery of whoever is driving it."""

    player_id: int
    game: GameState
    logger: GameLogger
    spatial: SpatialTracker
    label: str = ""
    # Secret handed out by claim(); None while the seat is free.
    token: str | None = None
    client_name: str = ""
    # Turn-timer bookkeeping (see the unified tools in server.py): monotonic
    # timestamp when this seat's timer started, and the game turn it started
    # on.  The first get_full_game_state completion while the seat holds the
    # clock starts it; the budget is 60 + turn seconds.
    timer_start: float | None = None
    timer_turn: int | None = None
    # Number of wait_for_turn calls of this seat that are still blocking.
    # A turn-gated call refused meanwhile was sent alongside the wait
    # instead of after it, and the refusal says so.
    waiting_for_turn: int = 0
    # Held for the whole of a serialized tool call (see seat_tool in
    # server.py), so two calls made with the same token run one after the
    # other. The seat cannot be released meanwhile (SeatRegistry).
    lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False, compare=False)

    @property
    def claimed(self) -> bool:
        return self.token is not None

    def reset_after_save_load(self) -> None:
        """Drop what this seat remembers about the game's past.

        The claim (token, client name) stays: the same agent plays on. The
        turn timer would otherwise keep running from a turn that was played
        before the load.
        """
        self.timer_start = None
        self.timer_turn = None
        self.game.reset_after_save_load()

    def describe(self) -> str:
        who = self.label or f"P{self.player_id}"
        if not self.claimed:
            return f"P{self.player_id} {who} — unclaimed"
        client = f" ({self.client_name})" if self.client_name else ""
        return f"P{self.player_id} {who} — claimed{client}"


class SeatRegistry:
    """The agent seats plus the default seat.

    The default seat is the human's player. A tool call made without a valid
    seat token resolves to it: only run_lua, since seat_tool in server.py
    refuses such a call to any other game tool.

    The operator adds and removes agent seats while the server runs (see
    ``set_player_managed`` in server.py, which also updates the
    HandoffConfig).

    Everything that takes a seat from its holder (``release``,
    ``release_player``, ``remove``) raises :class:`SeatBusyError` while a
    tool call holds the seat's lock.  The running call looks its seat up by
    token as it goes and would otherwise continue as the default seat, and a
    new holder could play the civ while the old call still acts on it.
    """

    def __init__(
        self,
        *,
        default: Seat,
        agent_ids: tuple[int, ...],
        human_id: int,
        factory: Callable[[int], Seat],
    ) -> None:
        self.default = default
        self.human_id = human_id
        self.agent_ids = tuple(agent_ids)
        self._factory = factory
        # Every seat made so far. A seat whose player went back to the
        # built-in AI is kept, so its telemetry carries on if it comes back.
        self._seats: dict[int, Seat] = {pid: factory(pid) for pid in agent_ids}

    @property
    def seats(self) -> list[Seat]:
        return [self._seats[pid] for pid in self.agent_ids]

    def get(self, player_id: int) -> Seat | None:
        if player_id not in self.agent_ids:
            return None
        return self._seats.get(player_id)

    def all_seats(self) -> list[Seat]:
        """Every seat object, including the default and inactive seats."""
        return [self.default, *self._seats.values()]

    def add(self, player_id: int) -> Seat:
        """Make ``player_id`` an agent seat, free to claim."""
        if player_id in self.agent_ids:
            return self._seats[player_id]
        seat = self._seats.get(player_id)
        if seat is None:
            seat = self._factory(player_id)
            self._seats[player_id] = seat
        else:
            # What it remembers is from before the built-in AI played it.
            seat.reset_after_save_load()
        self.agent_ids = tuple(sorted((*self.agent_ids, player_id)))
        return seat

    def remove(self, player_id: int) -> Seat | None:
        """Stop ``player_id`` being an agent seat. Its token stops working."""
        seat = self.get(player_id)
        if seat is None:
            return None
        self._free(seat)
        self.agent_ids = tuple(p for p in self.agent_ids if p != player_id)
        return seat

    def release_player(self, player_id: int) -> Seat | None:
        """Release ``player_id``'s seat without its token (the operator's
        button). Returns the seat if it was claimed."""
        seat = self.get(player_id)
        if seat is None or not seat.claimed:
            return None
        return self.release(seat.token)

    def for_token(self, token: str | None) -> Seat | None:
        """Seat owned by the holder of this token, if any."""
        if not token:
            return None
        for seat in self.seats:
            if seat.token == token:
                return seat
        return None

    def resolve(self, token: str | None) -> Seat:
        """Seat for this token, falling back to the default seat."""
        return self.for_token(token) or self.default

    def claim(self, player_id: int, client_name: str = "") -> tuple[Seat | None, str]:
        """Claim a free seat.  Returns ``(seat, message)``.

        On success ``seat.token`` is the new secret that owns the seat.  A seat
        that is already claimed is refused, whoever asks: a holder that lost
        its token releases nothing, so the way out is for the operator to
        release the seat in the server window.
        """
        seat = self.get(player_id)
        if seat is None:
            available = ", ".join(str(p) for p in self.agent_ids) or "none"
            return None, (
                f"P{player_id} is not an agent seat in this game. "
                f"Agent seats: {available}."
            )
        if seat.token is not None:
            return None, (
                f"Seat P{player_id} is already claimed. Whoever holds its seat "
                "token owns it. If the token is lost, ask the operator to "
                "release the seat in the server window, then claim again."
            )
        # The player id prefix is only there so a manager holding several
        # tokens can tell them apart.
        seat.token = f"p{player_id}-{secrets.token_hex(4)}"
        seat.client_name = client_name
        return seat, f"Claimed {seat.describe()}"

    def release(self, token: str | None) -> Seat | None:
        """Release the seat this token owns. Returns it, or None if the token
        owns none."""
        seat = self.for_token(token)
        if seat is not None:
            self._free(seat)
        return seat

    @staticmethod
    def _free(seat: Seat) -> None:
        """Take the seat from its holder; see the class docstring."""
        if seat.lock.locked():
            raise SeatBusyError(
                f"a tool call for seat P{seat.player_id} is still running. "
                "Try again when it has finished."
            )
        seat.token = None
        seat.client_name = ""


def client_name(ctx) -> str:
    """Client name from the MCP handshake, for logging.  Best effort."""
    try:
        info = ctx.session.client_params.clientInfo
        return f"{info.name or '?'} {info.version or ''}".strip()
    except Exception:
        return ""


def build_seat(
    player_id: int,
    conn: GameConnection,
    shared: SharedState,
    emitter: TelemetryEmitter,
    label: str = "",
) -> Seat:
    """Create a seat with its own player-scoped state over a shared connection."""
    from civ_mcp.game_state import GameState
    from civ_mcp.logger import GameLogger
    from civ_mcp.spatial import SpatialTracker

    game = GameState(conn, player_id, shared)
    spatial = SpatialTracker(emitter)
    game.spatial = spatial
    return Seat(
        player_id=player_id,
        game=game,
        logger=GameLogger(emitter),
        spatial=spatial,
        label=label,
    )
