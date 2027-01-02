"""Tests for seat assignment and turn-ownership gating.

The registry decides which player each connected agent drives; the gate decides
whether that agent may act right now.  Between them they are what stops two
agents (or an agent and the human) issuing orders on the same turn.
"""

import asyncio
import inspect
import types

import pytest

from civ_mcp import handoff, server
from civ_mcp import seats as seats_mod
from civ_mcp.handoff import HandoffConfig, TurnOwnership
from civ_mcp.seats import Seat, SeatBusyError, SeatRegistry
from civ_mcp.shared_state import SharedState
from helpers import make_game


def _stub_seat(player_id: int, label: str = "") -> Seat:
    """A Seat with inert per-player machinery — the registry never touches it."""
    return Seat(
        player_id=player_id,
        game=types.SimpleNamespace(conn=object()),
        logger=types.SimpleNamespace(),
        spatial=types.SimpleNamespace(),
        label=label,
    )


def _registry(agent_ids=(1, 2), human_id=0) -> SeatRegistry:
    return SeatRegistry(
        default=_stub_seat(human_id, "default"),
        agent_ids=agent_ids,
        human_id=human_id,
        factory=_stub_seat,
    )


# ---------------------------------------------------------------------------
# Reset after a save load
# ---------------------------------------------------------------------------


class TestResetAfterSaveLoad:
    """What a seat remembers of the game's past is from the abandoned game
    once a save is loaded (HandoffKeeper.add_reload_callback)."""

    @staticmethod
    def _seat() -> Seat:
        return Seat(
            player_id=1,
            game=make_game(object()),
            logger=types.SimpleNamespace(),
            spatial=types.SimpleNamespace(),
        )

    def test_seat_keeps_its_claim_and_drops_its_timer(self):
        seat = self._seat()
        seat.token = "p1-abc"
        seat.client_name = "client"
        seat.timer_start = 123.0
        seat.timer_turn = 33

        seat.reset_after_save_load()

        assert seat.token == "p1-abc" and seat.client_name == "client"
        assert seat.timer_start is None and seat.timer_turn is None

    def test_game_state_goes_back_to_a_fresh_one(self):
        """Every field the reset is meant to cover equals its value on a new
        GameState, so a field added to the reset cannot be left half done."""
        from civ_mcp.game_state import GameState

        seat = self._seat()
        gs = seat.game
        gs._game_identity = ("zulu", 42)
        gs._pending_end_turn = True
        gs._pending_end_turn_from = 33
        gs._last_game_over = object()
        gs._agent_turn = 33
        gs._change_notes = ["World Congress: a note"]
        gs._congress_due_turn = 33
        gs._wc_auto_turn = 33
        gs._wc_auto_submits = 2

        seat.reset_after_save_load()

        fresh = vars(GameState(gs.conn, gs.player_id, gs.shared))
        kept = {"_game_identity": ("zulu", 42)}
        for name, value in vars(gs).items():
            assert value == kept.get(name, fresh[name]), name


# ---------------------------------------------------------------------------
# SeatRegistry
# ---------------------------------------------------------------------------


class TestSeatRegistry:
    def test_unknown_token_resolves_to_the_default_seat(self):
        reg = _registry()
        assert reg.resolve("anything") is reg.default
        assert reg.resolve(None) is reg.default

    def test_creates_one_seat_per_agent(self):
        reg = _registry((1, 2, 3))
        assert [s.player_id for s in reg.seats] == [1, 2, 3]
        assert all(not s.claimed for s in reg.seats)

    def test_seats_have_independent_state(self):
        """Per-player caches must not be shared or one agent's snapshot diff
        would be computed against another's baseline."""
        reg = _registry((1, 2))
        assert reg.get(1).game is not reg.get(2).game
        assert reg.get(1) is not reg.default

    def test_claim_issues_a_token_that_owns_the_seat(self):
        reg = _registry()
        seat, msg = reg.claim(1, client_name="claude 1.0")
        assert seat is reg.get(1)
        assert seat.claimed
        assert seat.token
        assert "P1" in msg
        assert reg.for_token(seat.token) is seat
        assert reg.resolve(seat.token) is seat

    def test_unknown_or_missing_token_resolves_to_default(self):
        reg = _registry()
        reg.claim(1)
        assert reg.resolve("not-a-token") is reg.default
        assert reg.resolve(None) is reg.default
        assert reg.resolve("") is reg.default

    def test_unclaimed_seats_are_not_matched_by_a_missing_token(self):
        """A free seat has token None; a call without a token must not land
        on it."""
        reg = _registry()
        assert reg.for_token(None) is None
        assert reg.for_token("") is None

    def test_claiming_a_non_agent_player_is_refused(self):
        reg = _registry((1, 2))
        seat, msg = reg.claim(0)
        assert seat is None
        assert "not an agent seat" in msg
        assert "1, 2" in msg

    def test_claiming_a_claimed_seat_is_refused(self):
        """The token is the only proof of ownership, so a second claim cannot
        be told apart from another agent grabbing the seat."""
        reg = _registry()
        first, _ = reg.claim(1)
        token = first.token
        seat, msg = reg.claim(1)
        assert seat is None
        assert "already claimed" in msg
        assert reg.get(1).token == token

    def test_one_caller_can_hold_several_seats(self):
        """A manager claims every seat and gives each token to a sub agent."""
        reg = _registry()
        one, _ = reg.claim(1)
        two, _ = reg.claim(2)
        assert one.token != two.token
        assert reg.resolve(one.token).player_id == 1
        assert reg.resolve(two.token).player_id == 2

    def test_release(self):
        reg = _registry()
        seat, _ = reg.claim(1)
        token = seat.token
        released = reg.release(token)
        assert released is reg.get(1)
        assert not released.claimed
        assert reg.resolve(token) is reg.default

    def test_released_seat_gets_a_new_token(self):
        reg = _registry()
        seat, _ = reg.claim(1)
        old = seat.token
        reg.release(old)
        seat, _ = reg.claim(1)
        assert seat.token != old
        assert reg.resolve(old) is reg.default

    def test_release_without_a_seat(self):
        assert _registry().release("not-a-token") is None
        assert _registry().release(None) is None

    def test_describe(self):
        reg = _registry()
        assert "unclaimed" in reg.get(1).describe()
        reg.claim(1, client_name="claude")
        assert "claimed (claude)" in reg.get(1).describe()


# ---------------------------------------------------------------------------
# Read perspective plumbing
# ---------------------------------------------------------------------------


class TestViewPlayer:
    def test_defaults_to_none(self):
        assert seats_mod.get_view_player() is None

    def test_set_is_scoped_to_the_task(self):
        """Each MCP request runs in its own task, so one session's perspective
        must not bleed into another's."""

        async def scenario():
            async def agent(pid, seen):
                seats_mod.set_view_player(pid)
                await asyncio.sleep(0)
                seen[pid] = seats_mod.get_view_player()

            seen: dict[int, int | None] = {}
            await asyncio.gather(agent(1, seen), agent(2, seen))
            return seen, seats_mod.get_view_player()

        seen, outer = asyncio.run(scenario())
        assert seen == {1: 1, 2: 2}
        assert outer is None


# ---------------------------------------------------------------------------
# Turn gating
# ---------------------------------------------------------------------------


def _ctx(registry: SeatRegistry, cfg: HandoffConfig, claims: int | None = None):
    """Minimal stand-in for an MCP Context.

    ``claims`` claims that player id and makes its token the current call's
    seat token, as the seat_tool wrapper does in the server.  Without it the
    call carries no token.
    """
    app = types.SimpleNamespace(
        seats=registry,
        shared=SharedState(cfg),
        game=registry.default.game,
        keeper=None,
        connected=True,
        lua_enabled=False,
    )
    ctx = types.SimpleNamespace(
        request_context=types.SimpleNamespace(lifespan_context=app),
        session=types.SimpleNamespace(),
    )
    if claims is not None:
        seat, msg = registry.claim(claims)
        assert seat is not None, msg
        seats_mod.set_seat_token(seat.token)
    else:
        seats_mod.set_seat_token(None)
    return ctx


def _gate(ctx, tool):
    """The turn gate's answer for the seat whose token is the current one."""
    app = ctx.request_context.lifespan_context
    seat = app.seats.for_token(seats_mod.get_seat_token())
    return asyncio.run(server._check_turn_gate(app, seat, tool))


# Seat tools that work off the clock. Everything else is gated by default.
_UNGATED_SEAT_TOOLS = {
    "release_seat",
    "get_turn_status",
    "wait_for_turn",
    "update_diary",
    "civilopedia_search",
    "civilopedia_page",
}


class TestTurnGate:
    cfg = HandoffConfig(human_id=0, agent_ids=(1, 2))

    def _armed(self, monkeypatch, local_player):
        async def fake(conn):
            return TurnOwnership(
                turn=12, local_player=local_player, handler_installed=True
            )

        monkeypatch.setattr(handoff, "get_ownership", fake)

    def test_every_seat_tool_is_gated_unless_listed(self):
        """Derived from the registered tools, so a tool that opts out of the
        gate shows up here."""
        for tool in server.mcp._tool_manager.list_tools():
            if tool.name in _TOKENLESS_TOOLS:
                continue
            assert tool.fn.gated == (tool.name not in _UNGATED_SEAT_TOOLS), tool.name

    def test_a_gated_tool_must_be_serialized(self):
        """The gate is only worth something once the seat's other calls are
        done, so it is checked under the lock."""
        with pytest.raises(TypeError, match="serialized"):
            server.seat_tool(serialized=False)

    def _call_off_the_clock(self, monkeypatch, name, **arguments):
        """Call a tool through its registered entry while the human plays.
        Returns the answer and the errors the seat's logger was given."""
        self._armed(monkeypatch, local_player=0)
        reg = _registry()
        ctx = _ctx(reg, self.cfg, claims=1)
        logged: list[tuple[str, str]] = []

        async def log_error(tool, message):
            logged.append((tool, message))

        async def log_tool_call(*args):
            pass

        reg.get(1).logger = types.SimpleNamespace(
            _turn=12, log_error=log_error, log_tool_call=log_tool_call
        )
        reg.get(1).game = types.SimpleNamespace(
            conn=object(), civilopedia_page=self._page
        )
        msg = _call_tool(name, ctx, seat_token=reg.get(1).token, **arguments)
        return msg, logged

    @staticmethod
    async def _page(page_id, section):
        return f"page {page_id}"

    def test_reads_are_refused_off_the_clock(self, monkeypatch):
        """The wrapper refuses, so the tool body never touches the game (the
        stub game would raise)."""
        for name, arguments in (
            ("get_combat_estimate", {"unit_id": 1, "target_x": 2, "target_y": 3}),
            ("get_dedications", {}),
            ("get_full_game_state", {}),
        ):
            msg, logged = self._call_off_the_clock(monkeypatch, name, **arguments)
            assert msg.startswith(f"Not your turn — {name} refused.")
            assert logged == [(name, msg)]

    def test_a_refused_batch_does_nothing_else(self, monkeypatch):
        """It used to schedule a popup dismissal and could append a yellow
        card. The stub app has no popup watcher, so either would raise."""
        msg, _ = self._call_off_the_clock(
            monkeypatch, "execute_commands", commands_json="[]"
        )
        assert msg.startswith("Not your turn — execute_commands refused.")
        assert "YELLOW CARD" not in msg

    def test_the_civilopedia_is_open_off_the_clock(self, monkeypatch):
        msg, logged = self._call_off_the_clock(
            monkeypatch, "civilopedia_page", page_id="UNIT_ARCHER"
        )
        assert msg == "page UNIT_ARCHER"
        assert logged == []

    def test_full_game_state_refused_off_the_clock(self, monkeypatch):
        self._armed(monkeypatch, local_player=0)
        reg = _registry()
        ctx = _ctx(reg, self.cfg, claims=1)
        msg = _gate(ctx, "get_full_game_state")
        assert msg is not None
        assert "Not your turn" in msg
        assert "wait_for_turn" in msg

    def test_full_game_state_allowed_on_the_clock(self, monkeypatch):
        self._armed(monkeypatch, local_player=1)
        reg = _registry()
        ctx = _ctx(reg, self.cfg, claims=1)
        assert _gate(ctx, "get_full_game_state") is None

    def test_refused_when_the_seat_holds_the_slot_but_its_turn_has_ended(
        self, monkeypatch
    ):
        """Between a seat's end-turn request and the next player's turn start
        the seat is still the local player."""

        async def fake(conn):
            return TurnOwnership(
                turn=12,
                local_player=1,
                handler_installed=True,
                local_turn_active=False,
            )

        monkeypatch.setattr(handoff, "get_ownership", fake)
        reg = _registry()
        ctx = _ctx(reg, self.cfg, claims=1)
        for tool in ("get_full_game_state", "execute_commands"):
            msg = _gate(ctx, tool)
            assert msg is not None
            assert "turn has ended" in msg

    def test_refusal_names_a_wait_for_turn_still_in_flight(self, monkeypatch):
        """Agents send wait_for_turn and get_full_game_state in one message
        and then read "Your turn" plus the refusal as a server fault."""
        self._armed(monkeypatch, local_player=0)
        reg = _registry()
        ctx = _ctx(reg, self.cfg, claims=1)
        reg.get(1).waiting_for_turn = 1
        msg = _gate(ctx, "get_full_game_state")
        assert msg is not None
        assert "Not your turn" in msg
        assert "still waiting" in msg
        assert "Do not send them together" in msg

        reg.get(1).waiting_for_turn = 0
        assert "still waiting" not in _gate(ctx, "get_full_game_state")

    def test_writes_refused_off_the_clock(self, monkeypatch):
        self._armed(monkeypatch, local_player=0)
        reg = _registry()
        ctx = _ctx(reg, self.cfg, claims=1)
        msg = _gate(ctx, "execute_commands")
        assert msg is not None
        assert "Not your turn" in msg
        assert "human (P0)" in msg

    def test_writes_refused_during_another_agents_turn(self, monkeypatch):
        self._armed(monkeypatch, local_player=2)
        reg = _registry()
        ctx = _ctx(reg, self.cfg, claims=1)
        msg = _gate(ctx, "end_turn")
        assert msg is not None
        assert "agent P2" in msg

    def test_writes_allowed_on_the_clock(self, monkeypatch):
        self._armed(monkeypatch, local_player=1)
        reg = _registry()
        ctx = _ctx(reg, self.cfg, claims=1)
        for tool in ("execute_commands", "end_turn"):
            assert _gate(ctx, tool) is None

    def test_run_lua_works_off_the_clock_and_without_a_seat(self, monkeypatch):
        """run_lua is a debug tool, usable at any time once the operator has
        switched it on."""
        self._armed(monkeypatch, local_player=0)
        reg = _registry()
        ctx = _ctx(reg, self.cfg)
        ctx.request_context.lifespan_context.lua_enabled = True

        async def log_tool_call(*args):
            pass

        async def execute_lua(code, context):
            return f"{context}: {code}"

        reg.default.logger = types.SimpleNamespace(
            _turn=12, log_tool_call=log_tool_call
        )
        reg.default.game = types.SimpleNamespace(execute_lua=execute_lua)
        msg = _call_tool("run_lua", ctx, code="print(1)", context="ingame")
        assert msg == "ingame: print(1)"

    def test_refused_with_the_error_when_the_game_is_unreachable(
        self, monkeypatch, caplog
    ):
        """An unverified call must not act on the game, and the agent must see
        the connection error, not a misleading 'not your turn'."""

        async def unreachable(conn):
            raise ConnectionError("Cannot connect to Civ 6")

        monkeypatch.setattr(handoff, "get_ownership", unreachable)
        reg = _registry()
        ctx = _ctx(reg, self.cfg, claims=1)
        msg = _gate(ctx, "end_turn")
        assert "end_turn refused" in msg
        assert "Cannot connect to Civ 6" in msg
        assert "Not your turn" not in msg
        assert "Turn-gate check failed" in caplog.text

    def test_refused_when_the_game_does_not_say_whose_turn_it_is(self, monkeypatch):
        self._armed(monkeypatch, local_player=None)
        ctx = _ctx(_registry(), self.cfg, claims=1)
        msg = _gate(ctx, "end_turn")
        assert "could not read whose turn it is" in msg


# ---------------------------------------------------------------------------
# seat_tool — the seat_token parameter of the registered tools
# ---------------------------------------------------------------------------


# Tools that work without a seat, and so take no token.
_TOKENLESS_TOOLS = {
    "get_turn_agent_reference",
    "get_manager_reference",
    "get_seats",
    "claim_seat",
    "run_lua",
}


def _call_tool(name, ctx, **arguments):
    """Call a tool the way the MCP server does: through its registered entry,
    with arguments validated against its schema."""
    tool = server.mcp._tool_manager.get_tool(name)
    return asyncio.run(tool.run(arguments, context=ctx))


class TestSeatTool:
    cfg = HandoffConfig(human_id=0, agent_ids=(1, 2))

    def test_every_seat_tool_requires_the_token(self):
        """Derived from the registered tools, so a new tool that forgets
        seat_tool shows up here instead of silently acting for no seat."""
        for tool in server.mcp._tool_manager.list_tools():
            takes_token = "seat_token" in tool.parameters.get("properties", {})
            if tool.name in _TOKENLESS_TOOLS:
                assert not takes_token, tool.name
            else:
                assert takes_token, tool.name
                assert "seat_token" in tool.parameters["required"], tool.name

    def test_tool_body_does_not_see_the_token(self):
        assert "seat_token" not in inspect.signature(server.end_turn).parameters

    def test_call_without_token_is_rejected_by_the_schema(self):
        ctx = _ctx(_registry(), self.cfg)
        try:
            _call_tool("release_seat", ctx)
        except Exception as e:
            assert "seat_token" in str(e)
        else:
            raise AssertionError("expected a validation error")

    def test_unknown_token_is_refused(self):
        reg = _registry()
        reg.claim(1)
        ctx = _ctx(reg, self.cfg)
        msg = _call_tool("release_seat", ctx, seat_token="p1-wrong")
        assert "refused" in msg
        assert "claim_seat" in msg
        assert reg.get(1).claimed

    def test_token_selects_the_seat_within_one_session(self):
        """Two seats driven through the same ctx (one MCP session) are told
        apart by the token alone."""
        reg = _registry()
        one, _ = reg.claim(1)
        two, _ = reg.claim(2)
        ctx = _ctx(reg, self.cfg)
        msg = _call_tool("release_seat", ctx, seat_token=two.token)
        assert "Released P2" in msg
        assert reg.get(1).claimed
        assert not reg.get(2).claimed


# ---------------------------------------------------------------------------
# Shared lifespan
# ---------------------------------------------------------------------------


class TestSharedLifespan:
    """The MCP SDK enters the server lifespan once per client session. Over
    HTTP that means once per connected agent, so every session gets the one
    context the server window built."""

    def test_every_session_gets_the_window_context(self, monkeypatch):
        app = object()
        monkeypatch.setattr(server, "_app_ctx", app)

        async def scenario():
            async with server.lifespan(None) as a:
                async with server.lifespan(None) as b:
                    return a, b

        a, b = asyncio.run(scenario())
        assert a is app and b is app

    def test_without_a_context_sessions_are_refused(self, monkeypatch):
        monkeypatch.setattr(server, "_app_ctx", None)

        async def scenario():
            async with server.lifespan(None):
                pass

        try:
            asyncio.run(scenario())
        except RuntimeError as e:
            assert "civ-mcp" in str(e)
        else:
            raise AssertionError("expected a RuntimeError")


# ---------------------------------------------------------------------------
# Seats changed by the operator
# ---------------------------------------------------------------------------


class TestOperatorSeats:
    def test_add_makes_a_free_seat(self):
        reg = _registry(())
        seat = reg.add(3)
        assert reg.agent_ids == (3,)
        assert reg.get(3) is seat and not seat.claimed

    def test_remove_invalidates_the_token(self):
        reg = _registry((1, 2))
        seat, _ = reg.claim(1)
        token = seat.token
        reg.remove(1)
        assert reg.agent_ids == (2,)
        assert reg.get(1) is None
        assert reg.resolve(token) is reg.default
        msg = reg.claim(1)[1]
        assert "not an agent seat" in msg

    def test_a_seat_that_comes_back_is_the_same_seat(self):
        """Its telemetry files carry on; what it remembered is dropped."""
        def factory(pid):
            seat = _stub_seat(pid)
            seat.game = make_game(object(), player_id=pid)
            return seat

        reg = SeatRegistry(
            default=_stub_seat(0), agent_ids=(1,), human_id=0, factory=factory
        )
        first = reg.get(1)
        first.timer_turn = 40
        reg.remove(1)
        reg.add(1)
        assert reg.get(1) is first
        assert first.timer_turn is None

    def test_operator_release(self):
        reg = _registry((1,))
        seat, _ = reg.claim(1, client_name="claude")
        token = seat.token
        assert reg.release_player(1) is seat
        assert not seat.claimed
        assert reg.resolve(token) is reg.default
        assert reg.release_player(1) is None  # not claimed any more
        assert reg.release_player(5) is None  # not a seat


class TestBusySeat:
    """A seat keeps its holder while a tool call holds its lock: the call
    looks the seat up by token as it goes."""

    @staticmethod
    def _while_busy(seat, action):
        async def scenario():
            async with seat.lock:
                return action()

        return asyncio.run(scenario())

    def test_nothing_takes_the_seat(self):
        reg = _registry((1, 2))
        seat, _ = reg.claim(1)
        token = seat.token
        for action in (
            lambda: reg.release(token),
            lambda: reg.release_player(1),
            lambda: reg.remove(1),
        ):
            with pytest.raises(SeatBusyError, match="P1 is still running"):
                self._while_busy(seat, action)
            assert reg.for_token(token) is seat
            assert reg.agent_ids == (1, 2)

        assert reg.release(token) is seat  # once the call has finished

    def test_release_seat_answers_at_once(self):
        """It does not queue for the lock behind the running call."""
        reg = _registry()
        seat, _ = reg.claim(1)
        ctx = _ctx(reg, HandoffConfig(human_id=0, agent_ids=(1, 2)))
        tool = server.mcp._tool_manager.get_tool("release_seat")

        async def scenario():
            async with seat.lock:
                return await tool.run({"seat_token": seat.token}, context=ctx)

        msg = asyncio.run(scenario())
        assert "release_seat refused" in msg and "still running" in msg
        assert seat.claimed

    def test_unmanaging_a_busy_seat_changes_nothing(self):
        reg = _registry((1, 2))
        seat, _ = reg.claim(1)
        cfg = HandoffConfig(human_id=0, agent_ids=(1, 2))
        app = types.SimpleNamespace(connected=True, shared=SharedState(cfg), seats=reg)

        async def scenario():
            async with seat.lock:
                await server.set_player_managed(app, 1, False)

        with pytest.raises(SeatBusyError):
            asyncio.run(scenario())
        assert cfg.agent_ids == (1, 2) and reg.agent_ids == (1, 2)
        assert seat.claimed


class TestNotConnected:
    """Until the operator presses Connect, and after Disconnect, the hook is
    not armed, so seats cannot play."""

    def test_seat_tools_are_refused(self):
        reg = _registry()
        seat, _ = reg.claim(1)
        ctx = _ctx(reg, HandoffConfig(human_id=0, agent_ids=(1, 2)))
        ctx.request_context.lifespan_context.connected = False
        msg = _call_tool("release_seat", ctx, seat_token=seat.token)
        assert "not connected" in msg
        assert reg.get(1).claimed

    def test_claim_is_refused(self):
        reg = _registry()
        ctx = _ctx(reg, HandoffConfig(human_id=0, agent_ids=(1, 2)))
        ctx.request_context.lifespan_context.connected = False
        assert "not connected" in _call_tool("claim_seat", ctx, player_id=1)
        assert not reg.get(1).claimed


class TestRunLuaSwitch:
    def test_refused_while_switched_off(self):
        ctx = _ctx(_registry(), HandoffConfig(human_id=0, agent_ids=(1, 2)))
        msg = _call_tool("run_lua", ctx, code='print("hi")')
        assert "switched off" in msg

    def test_hidden_from_the_tool_list_while_switched_off(self, monkeypatch):
        app = types.SimpleNamespace(lua_enabled=False)
        monkeypatch.setattr(server, "_app_ctx", app)
        names = {t.name for t in asyncio.run(server.mcp.list_tools())}
        assert "run_lua" not in names and "get_seats" in names
        app.lua_enabled = True
        names = {t.name for t in asyncio.run(server.mcp.list_tools())}
        assert "run_lua" in names
