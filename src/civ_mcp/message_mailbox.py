"""Server-side message mailbox — free-text chat between managed players.

Sister of :mod:`civ_mcp.deal_mailbox`.  Holds chat messages routed between the
human and managed civs.  The human sends/receives via the native in-game chat
panel (force-shown in single-player, transport rerouted here); agents send via
the ``send_message`` action and read via the ``=== MESSAGES ===`` section of
``get_full_game_state``.

No mod is required — the chat shim wraps ``Network.SendChat`` in the ChatPanel
state, and inbound display calls the global ``OnChat`` in the same state.  See
``docs/managed-player-messaging.md`` for the full design.

The messages are kept in the game store (game_store.py), each under the turn
it was sent in: ``turns[turn]["messages"]``. :meth:`MessageMailbox.bind`
loads them for the current game, and every change is written back. A
message sent in the current turn is visible at once; the game store drops
those of a game that was reloaded to an earlier save.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import asdict, dataclass, fields
from pathlib import Path

from civ_mcp.game_store import load_store, save_store

log = logging.getLogger(__name__)

PART = "messages"


@dataclass
class Message:
    """One chat message."""

    message_id: str = ""
    from_player: int = -1
    to_player: int = -1
    text: str = ""
    turn: int = 0
    direction: str = ""  # "out" (sent by this seat) or "in" (received)
    # Leader-screen presentation, for messages from an agent to the human.
    # Both default to True, which means "nothing to do": only a message that
    # is posted with them False gets a notification and a leader screen.
    notified: bool = True  # a clickable notification was sent for it
    presented: bool = True  # it was shown on the leader screen
    # Leader animation chosen by the sender (a name from
    # civ_mcp.lua.leader_message.LEADER_ANIMATIONS), or "" for the default.
    animation: str = ""


_MESSAGE_FIELDS = {f.name: f.type for f in fields(Message)}
_FIELD_TYPES = {"str": str, "int": int, "bool": bool}


def _message_from_dict(data: object) -> Message | None:
    """A stored message, or None (logged) if it is not a valid one."""
    if not isinstance(data, dict):
        log.warning("MsgMailbox: skipping stored message, not an object: %r", data)
        return None
    kwargs = {}
    for name, type_name in _MESSAGE_FIELDS.items():
        if name not in data:
            continue
        value = data[name]
        expected = _FIELD_TYPES[type_name]
        # bool is an int subclass, so check it exactly.
        if type(value) is not expected:
            log.warning(
                "MsgMailbox: skipping stored message, %s is %r: %r",
                name,
                value,
                data,
            )
            return None
        kwargs[name] = value
    return Message(**kwargs)


class MessageMailbox:
    """Ordered chat log keyed by ``message_id``.

    Lives on the shared :class:`AppContext` alongside :class:`DealMailbox` —
    messages span seats (human <-> agent, agent <-> agent).

    Unbound, it keeps messages in memory only. :meth:`bind` ties it to the
    store file of the current game.
    """

    def __init__(self) -> None:
        self._messages: list[Message] = []
        self._by_id: dict[str, Message] = {}
        # The store file the messages are kept in, None until bound.
        self._path: Path | None = None
        # Last managed civ that messaged each human player, for reply routing.
        # The native chat pulldown cannot target managed civs (they are AI to
        # the engine), so the human's reply routes to whoever last messaged
        # them unless they address a leader by name.
        self._last_inbound_sender: dict[int, int] = {}

    # ------------------------------------------------------------------
    # Persistence
    # ------------------------------------------------------------------

    @property
    def path(self) -> Path | None:
        """The store file the messages are kept in, or None if unbound."""
        return self._path

    def bind(self, path: Path, reload: bool = False) -> None:
        """Keep the messages in the store file ``path`` from now on.

        Binding to another file (another game, or the first bind) loads that
        game's messages. Messages posted while unbound are kept and written
        to the file. With ``reload`` the file is read again even when it is
        the bound one (a save was loaded and the file was pruned).

        Pruning the turns of an abandoned game is not done here: the server
        prunes the store before binding (server._attach_game_store).
        """
        if path == self._path and not reload:
            return
        try:
            store = load_store(path)
        except Exception:
            log.warning(
                "MsgMailbox: could not read %s, messages stay in memory only",
                path,
                exc_info=True,
            )
            return
        loaded: list[Message] = []
        for t in store.sorted_turns():
            stored = store.turns[t].get(PART, [])
            if not isinstance(stored, list):
                log.warning(
                    "MsgMailbox %s: messages of turn %s are not a list",
                    path.name,
                    t,
                )
                continue
            for data in stored:
                msg = _message_from_dict(data)
                if msg is not None:
                    loaded.append(msg)
        unsaved = self._messages if self._path is None else []
        if self._path is not None and path != self._path:
            log.info(
                "MsgMailbox: game changed, %s -> %s", self._path.name, path.name
            )
        self._path = path
        self._set_messages(loaded + unsaved)
        log.info(
            "MsgMailbox: bound to %s, %d stored message(s), %d unsaved",
            path.name,
            len(loaded),
            len(unsaved),
        )
        if unsaved:
            self._persist()

    def _set_messages(self, msgs: list[Message]) -> None:
        """Replace the messages and rebuild what is derived from them."""
        self._messages = list(msgs)
        self._by_id = {m.message_id: m for m in self._messages}
        # Reply routing: the last civ that sent each player a message. This
        # approximates the bookkeeping done while the server ran, which also
        # counts a message shown on the leader screen.
        self._last_inbound_sender = {}
        for m in self._messages:
            self._last_inbound_sender[m.to_player] = m.from_player

    def _persist(self) -> None:
        """Write the messages to the bound store file, if any."""
        if self._path is None:
            return
        try:
            store = load_store(self._path)
            for turn_data in store.turns.values():
                turn_data.pop(PART, None)
            for m in self._messages:
                store.turn(m.turn).setdefault(PART, []).append(asdict(m))
            save_store(self._path, store)
        except Exception:
            log.warning(
                "MsgMailbox: failed to write messages to %s", self._path, exc_info=True
            )

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def post(self, msg: Message) -> str:
        """Append a message. Returns the message id."""
        if not msg.message_id:
            msg.message_id = uuid.uuid4().hex[:12]
        self._messages.append(msg)
        self._by_id[msg.message_id] = msg
        if msg.direction == "in":
            self._last_inbound_sender[msg.to_player] = msg.from_player
        log.info(
            "MsgMailbox: P%d -> P%d (%s): %r",
            msg.from_player,
            msg.to_player,
            msg.message_id,
            msg.text[:80],
        )
        self._persist()
        return msg.message_id

    # ------------------------------------------------------------------
    # Queries
    # ------------------------------------------------------------------

    def for_player(self, player_id: int, limit: int = 50) -> list[Message]:
        """Messages involving *player_id* (incoming or outgoing), newest last,
        capped at *limit*."""
        msgs = [
            m
            for m in self._messages
            if m.from_player == player_id or m.to_player == player_id
        ]
        return msgs[-limit:]

    def last_inbound_sender(self, human_pid: int) -> int | None:
        """The most recent managed civ that messaged *human_pid*."""
        return self._last_inbound_sender.get(human_pid)

    def set_last_inbound_sender(self, human_pid: int, agent_pid: int) -> None:
        self._last_inbound_sender[human_pid] = agent_pid

    # ------------------------------------------------------------------
    # Leader-screen presentation (agent -> human)
    # ------------------------------------------------------------------

    def unnotified_senders(self, to_player: int) -> list[int]:
        """Players with a message to *to_player* that no notification has
        been sent for yet, in order of their first such message."""
        senders: list[int] = []
        for m in self._messages:
            if (
                m.to_player == to_player
                and not m.notified
                and m.from_player not in senders
            ):
                senders.append(m.from_player)
        return senders

    def mark_notified(self, to_player: int, from_player: int) -> None:
        """Record that a notification covers every message so far from
        *from_player* to *to_player*."""
        for m in self._messages:
            if m.to_player == to_player and m.from_player == from_player:
                m.notified = True
        self._persist()

    def unpresented_from(self, to_player: int, from_player: int) -> list[Message]:
        """Messages from *from_player* to *to_player* not yet shown on the
        leader screen, oldest first."""
        return [
            m
            for m in self._messages
            if m.to_player == to_player
            and m.from_player == from_player
            and not m.presented
        ]

    def mark_presented(self, msgs: list[Message]) -> None:
        """Record that *msgs* were shown on the leader screen."""
        for m in msgs:
            m.presented = True
            m.notified = True
        self._persist()

    def reset_notified(self, msgs: list[Message]) -> None:
        """Make *msgs* due for a new notification (the leader screen could
        not be opened for them)."""
        for m in msgs:
            m.notified = False
        self._persist()

    def all_messages(self) -> list[Message]:
        return list(self._messages)

    @property
    def message_count(self) -> int:
        return len(self._messages)
