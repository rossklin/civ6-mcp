"""Tests for seat assignment and turn-ownership gating.

The registry decides which player each connected agent drives; the gate decides
whether that agent may act right now.  Between them they are what stops two
agents (or an agent and the human) issuing orders on the same turn.
"""

import asyncio
import inspect
import types

from civ_mcp import handoff, server
from civ_mcp import seats as seats_mod
from civ_mcp.handoff import HandoffConfig, TurnOwnership
from civ_mcp.seats import Seat, SeatRegistry


def _stub_seat(player_id: int, label: str = "") -> Seat:
    """A Seat with inert per-player machinery — the registry never touches it."""
    return Seat(
        player_id=player_id,
        game=types.SimpleNamespace(conn=object()),
        logger=types.SimpleNamespace(),
        spatial=types.SimpleNamespace(),
        map_capture=types.SimpleNamespace(),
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
        from civ_mcp.game_state import GameState

        return Seat(
            player_id=1,
            game=GameState(object()),
            logger=types.SimpleNamespace(),
            spatial=types.SimpleNamespace(),
            map_capture=types.SimpleNamespace(),
        )

    def test_seat_keeps_its_claim_and_drops_report_and_timer(self):
        seat = self._seat()
        seat.token = "p1-abc"
        seat.client_name = "client"
        seat.pending_report = seats_mod.PendingTurnReport(
            snapshot=object(), turn_before=33
        )
        seat.timer_start = 123.0
        seat.timer_turn = 33

        seat.reset_after_save_load()

        assert seat.token == "p1-abc" and seat.client_name == "client"
        assert seat.pending_report is None
        assert seat.timer_start is None and seat.timer_turn is None

    def test_game_state_goes_back_to_a_fresh_one(self):
        """Every field the reset is meant to cover equals its value on a new
        GameState, so a field added to the reset cannot be left half done."""
        from civ_mcp.game_state import GameState

        seat = self._seat()
        gs = seat.game
        gs._game_identity = ("zulu", 42)
        gs._local_player_id = 1
        gs._last_snapshot = object()
        gs._end_turn_blocked = True
        gs._pending_end_turn = True
        gs._pending_end_turn_from = 33
        gs._last_game_over = object()
        gs._high_water_turn = 33
        gs._agent_turn = 33
        gs._diplo_state_watch = {0: "DENOUNCED"}
        gs._diplo_watch_seeded = True
        gs._diplo_auto_notes = ["WAR"]
        gs._effect_seq = 512
        gs._congress_due_turn = 33
        gs._wc_auto_turn = 33
        gs._wc_auto_submits = 2

        seat.reset_after_save_load()

        fresh = vars(GameState(gs.conn))
        kept = {
            "_game_identity": ("zulu", 42),
            "_local_player_id": 1,
            # A load arms the diary's replace-on-first-write.
            "_diary_replace_turn_entry": True,
        }
        for name, value in vars(gs).items():
            assert value == kept.get(name, fresh[name]), name


# ---------------------------------------------------------------------------
# SeatRegistry
# ---------------------------------------------------------------------------


class TestSeatRegistry:
    def test_classic_mode_is_disabled_and_always_default(self):
        reg = SeatRegistry(default=_stub_seat(0))
        assert reg.enabled is False
        assert reg.seats == []
        assert reg.resolve("anything") is reg.default

    def test_requires_a_factory_for_agent_seats(self):
        try:
            SeatRegistry(default=_stub_seat(0), agent_ids=(1,))
        except ValueError as e:
            assert "factory" in str(e)
        else:
            raise AssertionError("expected ValueError")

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
        handoff_config=cfg,
        game=registry.default.game,
        keeper=None,
        camera=None,
        watchdog=None,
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


def _gate(ctx, tool, params=None):
    return asyncio.run(server._check_turn_gate(ctx, tool, params or {}))


class TestTurnGate:
    cfg = HandoffConfig(enabled=True, human_id=0, agent_ids=(1, 2))

    def _armed(self, monkeypatch, local_player):
        async def fake(conn):
            return TurnOwnership(
                turn=12, local_player=local_player, handler_installed=True
            )

        monkeypatch.setattr(handoff, "get_ownership", fake)

    def test_classic_mode_never_gates(self):
        reg = SeatRegistry(default=_stub_seat(0))
        ctx = _ctx(reg, HandoffConfig())
        assert _gate(ctx, "end_turn") is None
        assert _gate(ctx, "execute_commands") is None

    def test_unseated_session_must_claim_first(self):
        reg = _registry()
        ctx = _ctx(reg, self.cfg)
        msg = _gate(ctx, "get_units")
        assert msg is not None
        assert "claim_seat" in msg
        assert "P1" in msg and "P2" in msg

    def test_seat_management_tools_stay_open_when_unseated(self):
        reg = _registry()
        ctx = _ctx(reg, self.cfg)
        for tool in ("get_seats", "claim_seat", "get_turn_status", "wait_for_turn"):
            assert _gate(ctx, tool) is None

    def test_reads_allowed_off_the_clock(self, monkeypatch):
        """The design accepts shared visibility, so read tools other than
        get_full_game_state are open while waiting."""
        self._armed(monkeypatch, local_player=0)
        reg = _registry()
        ctx = _ctx(reg, self.cfg, claims=1)
        for tool in ("get_units", "get_cities", "get_map_area", "get_diplomacy"):
            assert _gate(ctx, tool) is None

    def test_full_game_state_refused_off_the_clock(self, monkeypatch):
        """It is a read, but a long one in the InGame context: off the clock
        it can stall the built-in AI and delays the seat that is playing."""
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

    def test_small_reads_stay_open_off_the_clock(self, monkeypatch):
        self._armed(monkeypatch, local_player=0)
        reg = _registry()
        ctx = _ctx(reg, self.cfg, claims=1)
        for tool in (
            "civilopedia_page",
            "get_pathing_estimate",
            "get_combat_estimate",
            "get_turn_timer",
        ):
            assert _gate(ctx, tool) is None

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

    def test_game_reloading_tools_always_refused(self, monkeypatch):
        """These would throw away the human's session and every other agent's
        progress, so they are refused even on the agent's own turn."""
        self._armed(monkeypatch, local_player=1)
        reg = _registry()
        ctx = _ctx(reg, self.cfg, claims=1)
        for tool in ("load_game_save", "load_save", "restart_and_load", "kill_game"):
            msg = _gate(ctx, tool)
            assert msg is not None
            assert "disabled in a shared" in msg

    def test_run_lua_is_exempt_from_the_gate(self, monkeypatch):
        """run_lua is a debug tool that only exists when the operator sets
        CIV_MCP_ENABLE_LUA; once enabled it works off the clock, in every
        context, and without a seat."""
        self._armed(monkeypatch, local_player=0)
        reg = _registry()
        seated = _ctx(reg, self.cfg, claims=1)
        unseated = _ctx(_registry(), self.cfg)
        for context in ("gamecore", "ingame", "InGame", "7", "ChatPanel"):
            assert _gate(seated, "run_lua", {"context": context}) is None
            assert _gate(unseated, "run_lua", {"context": context}) is None

    def test_gate_allows_when_the_game_is_unreachable(self, monkeypatch):
        """A connection failure must surface as a connection error from the real
        call, not as a misleading 'not your turn'."""

        async def unreachable(conn):
            return TurnOwnership(turn=None, local_player=None)

        monkeypatch.setattr(handoff, "try_ownership", unreachable)
        reg = _registry()
        ctx = _ctx(reg, self.cfg, claims=1)
        assert _gate(ctx, "unit_action") is None

    def test_every_state_changing_tool_is_covered(self):
        """The gated set is derived from readOnlyHint, so a new write tool is
        gated by default rather than by remembering to list it."""
        for tool in ("execute_commands", "end_turn"):
            assert tool in server._WRITE_TOOLS
        assert "get_full_game_state" not in server._WRITE_TOOLS
        # Seat/turn/diary tools are exempt rather than gated.
        assert server._WRITE_TOOLS.isdisjoint(server._GATE_EXEMPT)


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
} | server._HANDOFF_FORBIDDEN


def _call_tool(name, ctx, **arguments):
    """Call a tool the way the MCP server does: through its registered entry,
    with arguments validated against its schema."""
    tool = server.mcp._tool_manager.get_tool(name)
    return asyncio.run(tool.run(arguments, context=ctx))


class TestSeatTool:
    cfg = HandoffConfig(enabled=True, human_id=0, agent_ids=(1, 2))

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

    def test_classic_mode_ignores_the_token(self):
        reg = SeatRegistry(default=_stub_seat(0))
        ctx = _ctx(reg, HandoffConfig())
        msg = _call_tool("release_seat", ctx, seat_token="anything")
        assert msg == "You did not hold a seat."


# ---------------------------------------------------------------------------
# Shared lifespan
# ---------------------------------------------------------------------------


class TestSharedLifespan:
    """The MCP SDK enters the server lifespan once per client session. Over
    HTTP that means once per connected agent, so the context — connection,
    seat registry, web dashboard — must be built once and shared."""

    def _patch(self, monkeypatch, opened, closed):
        from contextlib import asynccontextmanager

        @asynccontextmanager
        async def fake_open():
            opened.append(1)
            try:
                yield object()
            finally:
                closed.append(1)

        monkeypatch.setattr(server, "_open_app_context", fake_open)
        monkeypatch.setattr(server, "_shared_ctx", None)
        monkeypatch.setattr(server, "_shared_stack", None)
        monkeypatch.setattr(server, "_shared_refs", 0)
        monkeypatch.setattr(server, "_shared_lock", None)

    def test_concurrent_sessions_share_one_context(self, monkeypatch):
        opened, closed = [], []
        self._patch(monkeypatch, opened, closed)

        async def scenario():
            async with server.lifespan(None) as a:
                async with server.lifespan(None) as b:
                    assert a is b
                    assert len(opened) == 1
                    assert closed == []
                # first session gone, second still open — context must survive
                assert closed == []
            return True

        assert asyncio.run(scenario())
        assert len(opened) == 1
        assert len(closed) == 1

    def test_context_is_rebuilt_after_everyone_disconnects(self, monkeypatch):
        opened, closed = [], []
        self._patch(monkeypatch, opened, closed)

        async def scenario():
            async with server.lifespan(None):
                pass
            async with server.lifespan(None):
                pass

        asyncio.run(scenario())
        assert len(opened) == 2
        assert len(closed) == 2


# ---------------------------------------------------------------------------
# Web dashboard startup
# ---------------------------------------------------------------------------


class TestWebApiIsNonFatal:
    """uvicorn calls sys.exit(1) when it cannot bind. SystemExit is a
    BaseException, so an uncaught one in this background task takes the whole
    MCP server down with it — which is what happened when a second civ-mcp
    process clashed on port 8000."""

    def test_bind_failure_does_not_propagate(self):
        class Exiting:
            async def serve(self):
                raise SystemExit(1)

        asyncio.run(server._serve_web_api(Exiting(), 8000))

    def test_other_errors_do_not_propagate(self):
        class Broken:
            async def serve(self):
                raise OSError("boom")

        asyncio.run(server._serve_web_api(Broken(), 8000))

    def test_cancellation_still_propagates(self):
        class Cancelled:
            async def serve(self):
                raise asyncio.CancelledError

        async def scenario():
            try:
                await server._serve_web_api(Cancelled(), 8000)
            except asyncio.CancelledError:
                return True
            return False

        assert asyncio.run(scenario())
