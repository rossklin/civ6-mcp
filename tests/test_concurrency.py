"""Tests for what keeps concurrent tool calls from interfering.

Several agents call one server at once, and one agent can send several tool
calls at once.  The connection lock only serializes single Lua commands, so
three more things are needed:

* calls made with the same seat token run one at a time (seat lock),
* a mailbox deal cannot be executed by two accepts,
* the socket is not replaced under a command that is in flight.
"""

import asyncio
import types

from mcp.server.fastmcp import Context

from civ_mcp import seats as seats_mod
from civ_mcp import handoff, server
from civ_mcp.connection import GameConnection
from civ_mcp.deal_mailbox import DealMailbox, PendingProposal
from civ_mcp.handoff import HandoffConfig, TurnOwnership
from civ_mcp.seats import Seat, SeatRegistry


def _stub_seat(player_id: int) -> Seat:
    return Seat(
        player_id=player_id,
        game=types.SimpleNamespace(conn=object()),
        logger=types.SimpleNamespace(),
        spatial=types.SimpleNamespace(),
    )


def _registry_and_ctx():
    reg = SeatRegistry(
        default=_stub_seat(0), agent_ids=(1, 2), human_id=0, factory=_stub_seat
    )
    app = types.SimpleNamespace(
        seats=reg,
        handoff_config=HandoffConfig(human_id=0, agent_ids=(1, 2)),
        connected=True,
    )
    ctx = types.SimpleNamespace(
        request_context=types.SimpleNamespace(lifespan_context=app)
    )
    return reg, ctx


# ---------------------------------------------------------------------------
# Seat lock
# ---------------------------------------------------------------------------


class TestSeatLock:
    def _probe(self, serialized: bool):
        """Register a throwaway seat tool that records when calls overlap."""
        state = types.SimpleNamespace(running=0, max_running=0)

        @server.seat_tool(gated=False, serialized=serialized)
        async def concurrency_probe(ctx: Context) -> str:
            state.running += 1
            state.max_running = max(state.max_running, state.running)
            # Give the other call every chance to start.
            for _ in range(5):
                await asyncio.sleep(0)
            state.running -= 1
            return "done"

        return state

    def _run_two(self, serialized: bool, same_seat: bool) -> int:
        state = self._probe(serialized)
        try:
            reg, ctx = _registry_and_ctx()
            one, _ = reg.claim(1)
            two, _ = reg.claim(2)
            tokens = (one.token, one.token if same_seat else two.token)
            tool = server.mcp._tool_manager.get_tool("concurrency_probe")

            async def scenario():
                return await asyncio.gather(
                    *(tool.run({"seat_token": t}, context=ctx) for t in tokens)
                )

            assert asyncio.run(scenario()) == ["done", "done"]
            return state.max_running
        finally:
            server.mcp._tool_manager.remove_tool("concurrency_probe")

    def test_same_seat_calls_do_not_overlap(self):
        assert self._run_two(serialized=True, same_seat=True) == 1

    def test_different_seats_are_not_blocked_by_each_other(self):
        assert self._run_two(serialized=True, same_seat=False) == 2

    def test_unserialized_tools_may_overlap(self):
        """wait_for_turn and the status tools must not queue behind a long
        call."""
        assert self._run_two(serialized=False, same_seat=True) == 2

    def test_every_seat_tool_is_serialized_unless_listed(self):
        """Derived from the registered tools, so a tool that opts out shows up
        here. wait_for_turn blocks for minutes, get_turn_status must answer
        meanwhile, and release_seat checks the lock itself."""
        unserialized = {
            tool.name
            for tool in server.mcp._tool_manager.list_tools()
            if "seat_token" in tool.parameters.get("properties", {})
            and not tool.fn.serialized
        }
        assert unserialized == {"wait_for_turn", "get_turn_status", "release_seat"}


class TestQueuedCall:
    """A call that waited for the seat's lock is judged by how things are when
    it gets it."""

    def _run_queued(self, monkeypatch, meanwhile, on_turn=lambda: True):
        """Hold P1's lock, queue a gated call, run ``meanwhile(app, seat)``
        and free the lock. Returns the call's answer and whether its body
        ran."""
        ran: list[bool] = []

        @server.seat_tool()
        async def queue_probe(ctx: Context) -> str:
            ran.append(True)
            return "done"

        async def ownership(conn):
            return TurnOwnership(turn=5, local_player=1 if on_turn() else 0)

        monkeypatch.setattr(handoff, "get_ownership", ownership)
        try:
            reg, ctx = _registry_and_ctx()
            seat, _ = reg.claim(1)

            async def log_error(tool, message):
                pass

            seat.logger = types.SimpleNamespace(_turn=5, log_error=log_error)
            tool = server.mcp._tool_manager.get_tool("queue_probe")

            async def scenario():
                async with seat.lock:
                    task = asyncio.create_task(
                        tool.run({"seat_token": seat.token}, context=ctx)
                    )
                    for _ in range(5):
                        await asyncio.sleep(0)
                    assert not ran
                    meanwhile(ctx.request_context.lifespan_context, seat)
                return await task

            return asyncio.run(scenario()), bool(ran)
        finally:
            server.mcp._tool_manager.remove_tool("queue_probe")

    def test_runs_when_nothing_changed(self, monkeypatch):
        answer = self._run_queued(monkeypatch, lambda app, seat: None)
        assert answer == ("done", True)

    def test_refused_when_the_turn_was_ended(self, monkeypatch):
        """A read sent in one message with end_turn must not run while the
        other players move."""
        on_turn = [True]
        answer, ran = self._run_queued(
            monkeypatch,
            lambda app, seat: on_turn.__setitem__(0, False),
            on_turn=lambda: on_turn[0],
        )
        assert "Not your turn" in answer and not ran

    def test_refused_when_the_seat_was_released(self, monkeypatch):
        """The registry refuses that while the lock is held, but the lock is
        free for a moment between two calls. The body would act for the
        human's seat."""
        answer, ran = self._run_queued(
            monkeypatch, lambda app, seat: setattr(seat, "token", None)
        )
        assert "no seat is held" in answer and not ran

    def test_refused_when_the_server_was_disconnected(self, monkeypatch):
        answer, ran = self._run_queued(
            monkeypatch, lambda app, seat: setattr(app, "connected", False)
        )
        assert "not connected" in answer and not ran


# ---------------------------------------------------------------------------
# Deal mailbox: one execution per proposal
# ---------------------------------------------------------------------------


class TestDealExecutedOnce:
    def test_begin_execution_hands_out_a_proposal_once(self):
        mb = DealMailbox()
        pid = mb.propose(PendingProposal(from_player=1, to_player=2))
        assert mb.begin_execution(pid) is not None
        assert mb.begin_execution(pid) is None
        assert mb.get_pending_for(2) == []

    def test_accept_after_execution_records_one_answer(self):
        mb = DealMailbox()
        pid = mb.propose(PendingProposal(from_player=1, to_player=2))
        mb.begin_execution(pid)
        assert mb.accept(pid) is not None
        assert mb.accept(pid) is None
        assert [outcome for _, outcome in mb.drain_answered(1)] == ["accepted"]

    def test_abort_puts_the_proposal_back(self):
        mb = DealMailbox()
        pid = mb.propose(PendingProposal(from_player=1, to_player=2))
        mb.begin_execution(pid)
        mb.abort_execution(pid)
        assert [p.proposal_id for p in mb.get_pending_for(2)] == [pid]
        assert mb.drain_answered(1) == []

    def _gs(self, executed: list, fail: bool = False):
        async def execute_write(lua, perspective=True):
            executed.append(lua)
            await asyncio.sleep(0)
            if fail:
                raise ConnectionError("socket closed")
            return ["DEAL_EXECUTED|ok"]

        return types.SimpleNamespace(
            conn=types.SimpleNamespace(execute_write=execute_write)
        )

    def _patch(self, monkeypatch):
        monkeypatch.setattr(
            server.handoff, "build_execute_deal_lua", lambda proposal, pid: "deal"
        )
        monkeypatch.setattr(server, "log_deal_warnings", lambda lines: None)

    def test_two_concurrent_accepts_execute_the_deal_once(self, monkeypatch):
        self._patch(monkeypatch)
        mb = DealMailbox()
        proposal = PendingProposal(from_player=1, to_player=2)
        mb.propose(proposal)
        executed: list = []
        gs = self._gs(executed)

        async def scenario():
            return await asyncio.gather(
                server._execute_mailbox_deal(gs, mb, proposal, 2),
                server._execute_mailbox_deal(gs, mb, proposal, 2),
            )

        first, second = asyncio.run(scenario())
        assert executed == ["deal"]
        assert "accepted and executed" in first
        assert "no longer pending" in second

    def test_failed_execution_leaves_the_proposal_pending(self, monkeypatch):
        self._patch(monkeypatch)
        mb = DealMailbox()
        proposal = PendingProposal(from_player=1, to_player=2)
        pid = mb.propose(proposal)
        gs = self._gs([], fail=True)

        result = asyncio.run(server._execute_mailbox_deal(gs, mb, proposal, 2))
        assert "failed" in result
        assert [p.proposal_id for p in mb.get_pending_for(2)] == [pid]
        assert mb.drain_answered(1) == []


# ---------------------------------------------------------------------------
# Connection: the socket is only replaced under the connection lock
# ---------------------------------------------------------------------------


def _conn_with_fake_socket(calls: list) -> GameConnection:
    conn = GameConnection()

    async def fake_connect():
        calls.append("connect")
        await asyncio.sleep(0)
        conn._reader = object()
        conn._writer = types.SimpleNamespace(is_closing=lambda: False)

    async def fake_disconnect():
        calls.append("disconnect")
        conn._reader = None
        conn._writer = None

    conn.connect = fake_connect
    conn.disconnect = fake_disconnect
    return conn


class TestReconnectIsLocked:
    def test_reconnect_waits_for_the_command_in_flight(self):
        calls: list = []
        conn = _conn_with_fake_socket(calls)

        async def scenario():
            async with conn._lock:  # a command is in flight
                task = asyncio.create_task(conn.reconnect())
                for _ in range(5):
                    await asyncio.sleep(0)
                during = list(calls)
            await task
            return during

        assert asyncio.run(scenario()) == []
        assert calls == ["disconnect", "connect"]

    def test_concurrent_callers_connect_once(self):
        calls: list = []
        conn = _conn_with_fake_socket(calls)

        async def scenario():
            await asyncio.gather(*(conn.ensure_connected() for _ in range(3)))

        asyncio.run(scenario())
        assert calls == ["connect"]

    def test_missing_state_is_rediscovered_once(self):
        """Two tasks miss the same UI state: the first re-handshakes, the
        second finds the state registered and must not reconnect again."""
        calls: list = []
        conn = _conn_with_fake_socket(calls)
        conn._reader = object()
        conn._writer = types.SimpleNamespace(is_closing=lambda: False)

        inner_connect = conn.connect

        async def connect_and_discover():
            await inner_connect()
            conn.lua_states = {7: "ChatPanel"}

        conn.connect = connect_and_discover

        async def scenario():
            return await asyncio.gather(
                conn.state_index_for("ChatPanel"),
                conn.state_index_for("ChatPanel"),
            )

        assert asyncio.run(scenario()) == [7, 7]
        assert calls == ["disconnect", "connect"]


# ---------------------------------------------------------------------------
# The seat token of one call never reaches another
# ---------------------------------------------------------------------------


class TestSeatTokenIsPerCall:
    def test_concurrent_calls_keep_their_own_token(self):
        async def scenario():
            seen: dict[str, str | None] = {}

            async def call(token):
                seats_mod.set_seat_token(token)
                await asyncio.sleep(0)
                seen[token] = seats_mod.get_seat_token()

            await asyncio.gather(call("a"), call("b"))
            return seen

        assert asyncio.run(scenario()) == {"a": "a", "b": "b"}
