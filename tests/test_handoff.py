"""Tests for the human-vs-agent turn-boundary handoff.

Covers configuration parsing, the generated GameCore Lua, response parsing,
the read-perspective rewrite, and the wait_for_turn state machine.
"""

import asyncio
import types

import pytest

from civ_mcp import handoff
from civ_mcp.connection import apply_perspective
from civ_mcp.handoff import HandoffConfig, TurnOwnership
from civ_mcp.lua import build_units_query
from civ_mcp.seats import view_as

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------


class TestHandoffConfig:
    def test_starts_with_the_human_alone(self):
        """The operator makes agent seats in the server window."""
        cfg = HandoffConfig()
        assert cfg.human_id == 0
        assert cfg.agent_ids == ()
        assert cfg.managed_ids == (0,)

    def test_add_and_remove_agents(self):
        cfg = HandoffConfig()
        cfg.add_agent(3)
        cfg.add_agent(1)
        assert cfg.agent_ids == (1, 3)
        assert cfg.managed_ids == (0, 1, 3)
        cfg.remove_agent(3)
        assert cfg.managed_ids == (0, 1)

    def test_holders_see_a_change(self):
        """Everything that needs the set holds the one shared config."""
        cfg = HandoffConfig()
        watch = handoff.HumanTurnWatch(cfg)
        cfg.add_agent(2)
        assert watch.observe(TurnOwnership(turn=5, local_player=2)) is False
        assert watch._agent_seen

    def test_add_rejects_the_human_a_duplicate_and_out_of_range(self):
        cfg = HandoffConfig(agent_ids=(1,))
        for pid, match in ((0, "also listed"), (1, "duplicate"), (62, "out of range")):
            with pytest.raises(ValueError, match=match):
                cfg.add_agent(pid)
        assert cfg.agent_ids == (1,)

    def test_remove_rejects_a_player_that_is_not_an_agent(self):
        with pytest.raises(ValueError, match="not an agent"):
            HandoffConfig().remove_agent(1)

    def test_human_cannot_also_be_an_agent(self):
        with pytest.raises(ValueError, match="also listed as an agent"):
            HandoffConfig(human_id=1, agent_ids=(1, 2))

    def test_duplicate_agent_ids_rejected(self):
        with pytest.raises(ValueError, match="duplicate"):
            HandoffConfig(agent_ids=(1, 1))

    def test_out_of_range_player_rejected(self):
        with pytest.raises(ValueError, match="out of range"):
            HandoffConfig(agent_ids=(62,))


# ---------------------------------------------------------------------------
# Generated Lua
# ---------------------------------------------------------------------------


class TestInstallLua:
    def test_registers_every_managed_player(self):
        cfg = HandoffConfig(human_id=0, agent_ids=(1, 3))
        lua = handoff.build_install_lua(cfg)
        for pid in (0, 1, 3):
            assert f"h.players[{pid}] = true" in lua
        assert "h.players[2] = true" not in lua

    def test_hooks_player_turn_started_once(self):
        lua = handoff.build_install_lua(HandoffConfig(agent_ids=(1,)))
        assert lua.count("GameEvents.PlayerTurnStarted.Add(h.fn)") == 1
        # Guarded so repeated installs update the roster instead of stacking
        # duplicate listeners.
        assert "if not h.fn then" in lua

    def test_never_uses_remove_all(self):
        """RemoveAll would strip the game's own PlayerTurnStarted listeners."""
        cfg = HandoffConfig(agent_ids=(1,))
        for lua in (
            handoff.build_install_lua(cfg),
            handoff.build_install_lua(cfg, force=True),
            handoff.build_uninstall_lua(),
        ):
            assert "RemoveAll" not in lua

    def test_force_removes_before_adding(self):
        cfg = HandoffConfig(agent_ids=(1,))
        assert "Remove(h.fn)" not in handoff.build_install_lua(cfg)
        assert "Remove(h.fn)" in handoff.build_install_lua(cfg, force=True)

    def test_switch_is_pcall_wrapped(self):
        """A raw error in a GameEvents handler would break turn processing."""
        lua = handoff.build_install_lua(HandoffConfig(agent_ids=(1,)))
        assert "pcall(function()" in lua
        assert "PlayerManager.SetLocalPlayerAndObserver(pid)" in lua

    def test_log_ring_buffer_is_bounded(self):
        lua = handoff.build_install_lua(HandoffConfig(agent_ids=(1,)))
        assert "while #s.log > 64 do table.remove(s.log, 1) end" in lua

    def test_all_snippets_terminate_with_the_sentinel(self):
        cfg = HandoffConfig(agent_ids=(1,))
        for lua in (
            handoff.build_install_lua(cfg),
            handoff.build_uninstall_lua(),
            handoff.build_status_lua(),
            handoff.build_log_lua(),
            handoff.build_roster_lua(),
            handoff.build_diplomacy_ui_fix_lua(),
        ):
            assert "---END---" in lua


class TestReturnToHumanLua:
    """The listener that makes the human local while the built-in AI moves."""

    CFG = HandoffConfig(human_id=2, agent_ids=(1, 3))

    def test_template_is_fully_substituted(self):
        lua = handoff.build_return_to_human_lua(self.CFG)
        assert "__MCP_" not in lua
        assert "---END---" in lua
        assert "h.human = 2\n" in lua
        assert "while #s.log > 64 do table.remove(s.log, 1) end" in lua

    def test_swaps_only_from_an_agent_when_an_ai_player_starts(self):
        lua = handoff.build_return_to_human_lua(self.CFG)
        # A managed player's own turn start belongs to the handoff handler.
        assert "if s.players[pid] then return end" in lua
        # Nothing to do when the human, or no managed player, holds the slot.
        assert "if before == s.human or not s.players[before] then return end" in lua
        assert "PlayerManager.SetLocalPlayerAndObserver(s.human)" in lua
        assert "pcall(function()" in lua

    def test_respects_the_enabled_flag(self):
        """After the agents have left, the slot must stay where it is."""
        lua = handoff.build_return_to_human_lua(self.CFG)
        assert "if not s or not s.enabled then return end" in lua

    def test_replaces_its_listener_instead_of_stacking(self):
        lua = handoff.build_return_to_human_lua(self.CFG)
        assert "GameEvents.PlayerTurnStarted.Remove(h.return_fn)" in lua
        assert lua.count("GameEvents.PlayerTurnStarted.Add(h.return_fn)") == 1
        assert "RemoveAll" not in lua

    def test_uninstall_removes_it(self):
        assert "Remove(h.return_fn)" in handoff.build_uninstall_lua()

    def test_status_requires_both_listeners(self):
        """A game armed by an older server must be re-armed by the keeper."""
        lua = handoff.build_status_lua()
        assert "h.fn ~= nil" in lua
        assert "h.return_fn ~= nil" in lua

    def test_install_all_runs_it_after_the_handler(self):
        sent: list[str] = []

        class Conn:
            async def execute_read(self, lua, perspective=True):
                assert perspective is False
                sent.append(lua)
                if "RETURN_TO_HUMAN" in lua:
                    return ["RETURN_TO_HUMAN|installed"]
                if "HANDOFF|" in lua:
                    return ["HANDOFF|installed"]
                return []

            async def execute_write(self, lua, perspective=True):
                return []

            async def execute_in_named_state(self, state, lua):
                return []

            async def state_index_for(self, name):
                return None

        report = asyncio.run(handoff.install_all(Conn(), self.CFG))
        assert report[handoff.HOOK_STEP] == "installed"
        assert report["Return to human"] == "installed"
        assert "h.players[1] = true" in sent[0]
        assert "h.return_fn = function(pid)" in sent[1]


class TestDiplomacyUIFixLua:
    """The screen repair described in docs/human-vs-agent.md."""

    def test_delivers_the_event_the_engine_swallows(self):
        lua = handoff.build_diplomacy_ui_fix_lua()
        # Both events, because their order differs between a normal turn start
        # and a handoff one, and we cannot know which arrives last.
        assert "Events.LocalPlayerChanged.Add(__civmcp_diplo_fix)" in lua
        assert "Events.PlayerTurnActivated.Add(__civmcp_diplo_fix)" in lua
        assert "pcall(OnLocalPlayerTurnBegin)" in lua

    def test_only_repairs_when_the_turn_is_really_active(self):
        """Setting the flag while off the clock would enable actions wrongly."""
        lua = handoff.build_diplomacy_ui_fix_lua()
        assert "p:IsTurnActive() and not g_bIsLocalPlayerTurn" in lua

    def test_registers_listeners_once(self):
        lua = handoff.build_diplomacy_ui_fix_lua()
        assert "if __civmcp_diplo_fix == nil then" in lua

    def test_bails_out_in_a_context_without_the_flag(self):
        lua = handoff.build_diplomacy_ui_fix_lua()
        assert "if g_bIsLocalPlayerTurn == nil then" in lua
        assert "DIPLOFIX|absent" in lua

    def test_targets_only_the_context_that_reads_the_flag(self):
        assert handoff.DIPLOMACY_UI_STATES == ("DiplomacyActionView",)


# ---------------------------------------------------------------------------
# Response parsing
# ---------------------------------------------------------------------------


class TestParseStatus:
    def test_full_response(self):
        own = handoff.parse_status(["TURN|42", "LOCAL|1", "HOOK|true", "MANAGED|0,1,2"])
        assert own.turn == 42
        assert own.local_player == 1
        assert own.handler_installed is True
        assert own.managed == (0, 1, 2)

    def test_lua_float_formatting(self):
        """Lua prints integers as floats in some contexts (42.0)."""
        own = handoff.parse_status(["TURN|42.0", "LOCAL|1.0", "HOOK|false"])
        assert own.turn == 42
        assert own.local_player == 1
        assert own.handler_installed is False

    def test_missing_fields_are_none(self):
        own = handoff.parse_status([])
        assert own.turn is None
        assert own.local_player is None
        assert own.handler_installed is False
        assert own.managed == ()

    def test_ignores_unrelated_output(self):
        own = handoff.parse_status(["some debug print", "LOCAL|3"])
        assert own.local_player == 3

    def test_turn_active_flag(self):
        own = handoff.parse_status(["TURN|42", "LOCAL|1", "ACTIVE|false"])
        assert own.local_turn_active is False
        assert own.on_turn(1) is False
        own = handoff.parse_status(["TURN|42", "LOCAL|1", "ACTIVE|true"])
        assert own.local_turn_active is True
        assert own.on_turn(1) is True
        assert own.on_turn(2) is False

    def test_a_reply_without_the_flag_does_not_lock_the_seat_out(self):
        own = handoff.parse_status(["TURN|42", "LOCAL|1"])
        assert own.local_turn_active is None
        assert own.on_turn(1) is True

    def test_status_lua_reports_the_flag(self):
        lua = handoff.build_status_lua()
        assert "__MCP_" not in lua
        assert "Players[lp]:IsTurnActive()" in lua
        assert 'print("ACTIVE|" .. tostring(active))' in lua


class TestParseRoster:
    def test_parses_civ_and_leader(self):
        roster = handoff.parse_roster(
            ["CIV|0|Vietnam|Ba Trieu|true", "CIV|1|Mongolia|Genghis Khan|false"]
        )
        assert roster[0] == ("Vietnam", "Ba Trieu", True)
        assert roster[1] == ("Mongolia", "Genghis Khan", False)

    def test_skips_malformed_rows(self):
        assert handoff.parse_roster(["CIV|0|Vietnam", "junk"]) == {}


# ---------------------------------------------------------------------------
# Read perspective
# ---------------------------------------------------------------------------


class TestApplyPerspective:
    def test_none_is_a_no_op(self):
        code = "local id = Game.GetLocalPlayer()"
        assert apply_perspective(code, None) == code

    def test_rewrites_every_occurrence(self):
        code = "local a = Game.GetLocalPlayer() local b = Game.GetLocalPlayer()"
        assert apply_perspective(code, 2) == "local a = 2 local b = 2"

    def test_rewrites_a_real_builder_query(self):
        """The builders spell the caller's player exactly one way, so a single
        textual rewrite covers all ~100 call sites."""
        query = build_units_query()
        assert "Game.GetLocalPlayer()" in query
        rewritten = apply_perspective(query, 3)
        assert "Game.GetLocalPlayer()" not in rewritten
        assert "local id = 3" in rewritten

    def test_leaves_other_game_calls_alone(self):
        code = "Game.GetCurrentGameTurn() Game.GetLocalPlayer()"
        assert apply_perspective(code, 1) == "Game.GetCurrentGameTurn() 1"

    def test_view_as_scopes_the_rewrite(self):
        from civ_mcp.seats import get_view_player

        assert get_view_player() is None
        with view_as(2):
            assert get_view_player() == 2
        assert get_view_player() is None


# ---------------------------------------------------------------------------
# HandoffKeeper: save-load detection
# ---------------------------------------------------------------------------


class TestKeeperReloadCallback:
    """The hook dies when a save is loaded, so an install that had to create
    it again is the signal to drop what the server remembers about the
    game's past."""

    cfg = HandoffConfig(human_id=0, agent_ids=(1,))

    def _ensure(
        self, monkeypatch, status_lines, install_state="installed", force=False
    ):
        calls: list[str] = []

        async def fake_ownership(conn):
            return handoff.parse_status(status_lines)

        async def fake_install(conn, cfg, force=False):
            calls.append("install")
            return {handoff.HOOK_STEP: install_state}

        monkeypatch.setattr(handoff, "get_ownership", fake_ownership)
        monkeypatch.setattr(handoff, "install_all", fake_install)
        keeper = handoff.HandoffKeeper(object(), self.cfg)
        keeper.add_reload_callback(lambda: calls.append("reload"))
        asyncio.run(keeper.ensure_installed(force=force))
        return calls

    def test_install_that_created_the_hook_runs_the_callback(self, monkeypatch):
        calls = self._ensure(monkeypatch, ["TURN|30", "LOCAL|0", "HOOK|false"])
        assert calls == ["install", "reload"]

    def test_cut_short_status_reply_during_a_load_still_counts(self, monkeypatch):
        """Seen live: the status query timed out while the save loaded, so
        its reply had no HOOK line, and the install that followed created the
        hook. That install is the only sign of the reload."""
        calls = self._ensure(monkeypatch, ["TURN|30"])
        assert calls == ["install", "reload"]

    def test_install_that_found_the_hook_is_not_a_reload(self, monkeypatch):
        """A cut-short status reply with the hook still there."""
        calls = self._ensure(monkeypatch, ["TURN|30"], install_state="updated")
        assert calls == ["install"]

    def test_present_hook_does_nothing(self, monkeypatch):
        calls = self._ensure(monkeypatch, ["TURN|30", "LOCAL|0", "HOOK|true"])
        assert calls == []

    def test_forced_install_is_not_a_reload(self, monkeypatch):
        """A forced install removes the handler first, so it always reports
        that it created one."""
        calls = self._ensure(
            monkeypatch, ["TURN|30", "LOCAL|0", "HOOK|true"], force=True
        )
        assert calls == ["install"]

    def test_failing_callback_does_not_stop_the_keeper(self, monkeypatch):
        async def fake_ownership(conn):
            return handoff.parse_status(["HOOK|false"])

        async def fake_install(conn, cfg, force=False):
            return {handoff.HOOK_STEP: "installed"}

        def boom():
            raise RuntimeError("boom")

        monkeypatch.setattr(handoff, "get_ownership", fake_ownership)
        monkeypatch.setattr(handoff, "install_all", fake_install)
        keeper = handoff.HandoffKeeper(object(), self.cfg)
        keeper.add_reload_callback(boom)
        own = asyncio.run(keeper.ensure_installed())
        assert own.handler_installed is False  # returned, did not raise

    def test_keeps_the_report_for_the_server_window(self, monkeypatch):
        async def fake_ownership(conn):
            return handoff.parse_status(["HOOK|false"])

        async def fake_install(conn, cfg, force=False):
            return {handoff.HOOK_STEP: "updated", "Deal shim": "absent"}

        monkeypatch.setattr(handoff, "get_ownership", fake_ownership)
        monkeypatch.setattr(handoff, "install_all", fake_install)
        keeper = handoff.HandoffKeeper(object(), self.cfg)
        asyncio.run(keeper.ensure_installed())
        assert keeper.last_report == {handoff.HOOK_STEP: "updated", "Deal shim": "absent"}


class TestUninstallShims:
    def test_each_shim_is_removed_in_its_own_context(self):
        sent: list[tuple[str, str]] = []

        class Conn:
            async def execute_in_named_state(self, state, lua):
                sent.append((state, lua))
                if state == handoff.CHAT_SHIM_STATE:
                    return []  # context not loaded
                if state == handoff.DIPLO_SHIM_STATE:
                    raise ConnectionError("gone")
                return ["DEALSHIM|removed"]

        report = asyncio.run(handoff.uninstall_shims(Conn()))
        assert report == {
            "Deal shim": "removed",
            "Diplomacy shim": "failed: gone",
            "Chat shim": "absent",
        }
        assert [s for s, _ in sent] == [
            handoff.DEAL_SHIM_STATE,
            handoff.DIPLO_SHIM_STATE,
            handoff.CHAT_SHIM_STATE,
        ]
        assert "DealManager.SendWorkingDeal = __MCP_orig_SWD" in sent[0][1]


class TestInstallAll:
    def test_a_failing_step_is_reported_and_the_rest_still_run(self, monkeypatch):
        async def ok(*args, **kwargs):
            return "installed"

        async def boom(*args, **kwargs):
            raise ConnectionError("state gone")

        for name in (
            "install_hook",
            "install_return_to_human",
            "install_diplomacy_ui_fix",
            "install_government_screen_fix",
            "install_diplo_shim",
            "install_chat_shim",
            "unhide_chat_panel",
            "install_unit_operation_bridge",
            "install_command_sync",
            "install_notification_handler",
            "install_notification_icons",
            "install_effect_log",
            "install_world_baseline",
        ):
            monkeypatch.setattr(handoff, name, ok)
        monkeypatch.setattr(handoff, "install_deal_shim", boom)
        report = asyncio.run(handoff.install_all(object(), HandoffConfig()))
        assert report["Deal shim"] == "failed: state gone"
        assert report["Notification handler"] == "installed"
        assert report["Notification icons"] == "installed"
        assert report["Game feedback log"] == "installed"
        assert report["World baseline"] == "installed"
        assert report["Command sync"] == "installed"
        assert len(report) == 14

    def test_world_baseline_is_recorded_per_agent_player(self):
        class Conn:
            def __init__(self, replies):
                self.replies = replies
                self.sent: list[str] = []

            async def execute_read(self, lua, perspective=True):
                assert perspective is False
                self.sent.append(lua)
                return [self.replies[len(self.sent) - 1]]

        def install(*replies):
            conn = Conn(replies)
            ids = tuple(range(1, len(replies) + 1))
            return conn, asyncio.run(handoff.install_world_baseline(conn, ids))

        conn, status = install("WATCH_NONE|kept", "WATCH_NONE|recorded")
        assert status == "installed"
        assert "local me = 1\n" in conn.sent[0] and "local me = 2\n" in conn.sent[1]
        assert "local baselineOnly = true" in conn.sent[0]
        assert install("WATCH_NONE|kept")[1] == "present"
        assert install("WATCH_NONE|recorded", "WATCH_NONE|no player")[1] == (
            "failed: P2"
        )
        assert install()[1] == "present"  # no agent players

    def test_effect_log_status_comes_from_the_script(self):
        class Conn:
            def __init__(self, reply):
                self.reply = reply

            async def execute_write(self, lua, perspective=True):
                assert perspective is False
                assert "handlers.NotificationAdded" in lua
                return self.reply

        def install(reply):
            return asyncio.run(handoff.install_effect_log(Conn(reply)))

        assert install(["FXLOG|installed"]) == "installed"
        assert install(["FXLOG|present"]) == "present"
        assert install([]) == "unknown"


# ---------------------------------------------------------------------------
# describe_ownership
# ---------------------------------------------------------------------------


class TestDescribeOwnership:
    cfg = HandoffConfig(human_id=0, agent_ids=(1, 2))

    def _own(self, local):
        return TurnOwnership(turn=7, local_player=local, handler_installed=True)

    def test_your_turn(self):
        text = handoff.describe_ownership(self._own(1), self.cfg, 1)
        assert "you (P1) are on the clock" in text

    def test_human_turn(self):
        text = handoff.describe_ownership(self._own(0), self.cfg, 1)
        assert "human (P0)" in text

    def test_other_agent_turn(self):
        text = handoff.describe_ownership(self._own(2), self.cfg, 1)
        assert "agent P2" in text

    def test_builtin_ai_turn(self):
        text = handoff.describe_ownership(self._own(5), self.cfg, 1)
        assert "built-in AI P5" in text

    def test_unknown_owner(self):
        text = handoff.describe_ownership(self._own(None), self.cfg, 1)
        assert "unknown" in text


# ---------------------------------------------------------------------------
# wait_for_turn
# ---------------------------------------------------------------------------


def _fake_seat(player_id: int):
    return types.SimpleNamespace(player_id=player_id)


def _fake_gs():
    return types.SimpleNamespace(conn=object())


class TestWaitForTurn:
    """wait_for_turn is the agent's "am I on the clock yet?" loop."""

    cfg = HandoffConfig(human_id=0, agent_ids=(1, 2))

    @staticmethod
    def _run(gs, seat, **kwargs):
        return asyncio.run(
            handoff.wait_for_turn(gs, seat, TestWaitForTurn.cfg, **kwargs)
        )

    @staticmethod
    def _owner(local, turn=9, hook=True):
        async def fake_ownership(conn):
            return TurnOwnership(turn=turn, local_player=local, handler_installed=hook)

        return fake_ownership

    def test_returns_immediately_when_on_the_clock(self, monkeypatch):
        monkeypatch.setattr(handoff, "get_ownership", self._owner(1))
        started, result = self._run(_fake_gs(), _fake_seat(1), timeout_seconds=1)
        assert started is True
        assert "Your turn" in result
        assert "turn 9" in result

    def test_times_out_with_status_not_an_error(self, monkeypatch):
        monkeypatch.setattr(handoff, "get_ownership", self._owner(0))
        started, result = self._run(
            _fake_gs(), _fake_seat(1), timeout_seconds=0, poll_interval=0
        )
        assert started is False
        assert "Not your turn yet" in result
        assert "human (P0)" in result

    def test_an_unreachable_game_is_not_a_started_turn(self, monkeypatch):
        monkeypatch.setattr(handoff, "get_ownership", self._owner(None, turn=None))
        started, result = self._run(
            _fake_gs(), _fake_seat(1), timeout_seconds=0, poll_interval=0
        )
        assert started is False
        assert "Cannot reach the game" in result

    def test_reports_a_missing_hook_instead_of_waiting_forever(self, monkeypatch):
        monkeypatch.setattr(handoff, "get_ownership", self._owner(0, hook=False))
        started, result = self._run(_fake_gs(), _fake_seat(1), timeout_seconds=30)
        assert started is False
        assert "not installed" in result
        assert "server window" in result

    def test_points_at_get_full_game_state_for_what_changed(self, monkeypatch):
        """wait_for_turn reads nothing itself: the change tracker reports the
        round on the seat's first get_full_game_state."""
        monkeypatch.setattr(handoff, "get_ownership", self._owner(1, turn=10))
        started, result = self._run(_fake_gs(), _fake_seat(1), timeout_seconds=1)
        assert started is True
        assert "Your turn" in result
        assert "get_full_game_state" in result
        assert "what changed" in result

    def test_polls_until_the_slot_arrives(self, monkeypatch):
        owners = [0, 2, 2, 1]

        async def fake_ownership(conn):
            local = owners.pop(0) if owners else 1
            return TurnOwnership(turn=9, local_player=local, handler_installed=True)

        monkeypatch.setattr(handoff, "get_ownership", fake_ownership)
        started, result = self._run(
            _fake_gs(), _fake_seat(1), timeout_seconds=30, poll_interval=0
        )
        assert started is True
        assert "Your turn" in result
        assert owners == []

    def test_keeps_waiting_while_the_seat_holds_the_slot_with_its_turn_ended(
        self, monkeypatch
    ):
        """After its end-turn request a seat is still the local player until
        the next player's turn starts. That is not a new turn."""
        states = [(1, False), (1, False), (2, True), (0, True), (1, True)]

        async def fake_ownership(conn):
            local, active = states.pop(0) if states else (1, True)
            return TurnOwnership(
                turn=9,
                local_player=local,
                handler_installed=True,
                local_turn_active=active,
            )

        monkeypatch.setattr(handoff, "get_ownership", fake_ownership)
        started, result = self._run(
            _fake_gs(), _fake_seat(1), timeout_seconds=30, poll_interval=0
        )
        assert started is True
        assert "Your turn" in result
        assert states == []

    def test_times_out_naming_the_ended_turn(self, monkeypatch):
        async def fake_ownership(conn):
            return TurnOwnership(
                turn=9,
                local_player=1,
                handler_installed=True,
                local_turn_active=False,
            )

        monkeypatch.setattr(handoff, "get_ownership", fake_ownership)
        started, result = self._run(
            _fake_gs(), _fake_seat(1), timeout_seconds=0, poll_interval=0
        )
        assert started is False
        assert "Not your turn yet" in result
        assert "turn has ended" in result


# ---------------------------------------------------------------------------
# HumanTurnWatch
# ---------------------------------------------------------------------------


class TestHumanTurnWatch:
    """Notifications expire at the end of the turn, so the notify loops must
    know the human's own turn from the other times the human holds the slot."""

    cfg = HandoffConfig(human_id=0, agent_ids=(1, 2))

    @staticmethod
    def _own(turn, local, active):
        return TurnOwnership(
            turn=turn,
            local_player=local,
            handler_installed=True,
            local_turn_active=active,
        )

    def test_a_round_with_two_agents(self):
        watch = handoff.HumanTurnWatch(self.cfg)
        assert watch.observe(self._own(5, 0, True)) is True  # human plays
        assert watch.observe(self._own(5, 1, True)) is False  # agent P1
        assert watch.observe(self._own(5, 2, True)) is False  # agent P2
        # The built-in AI players move: the human holds the slot again, but
        # a notification sent now would expire before the human's turn.
        assert watch.observe(self._own(5, 0, False)) is False
        assert watch.observe(self._own(6, 0, True)) is True

    def test_a_world_congress_session_is_not_the_humans_turn(self):
        """The engine re-activates the finished turn for the human."""
        watch = handoff.HumanTurnWatch(self.cfg)
        assert watch.observe(self._own(5, 0, True)) is True
        assert watch.observe(self._own(5, 1, True)) is False
        assert watch.observe(self._own(5, 0, False)) is False
        assert watch.observe(self._own(5, 0, True)) is False  # the session
        assert watch.observe(self._own(6, 0, True)) is True

    def test_an_unreported_turn_state_is_not_the_humans_turn(self):
        watch = handoff.HumanTurnWatch(self.cfg)
        assert watch.observe(self._own(5, 0, None)) is False

    def test_an_unreachable_game_is_not_the_humans_turn(self):
        watch = handoff.HumanTurnWatch(self.cfg)
        assert watch.observe(TurnOwnership(turn=None, local_player=None)) is False

    def test_reset_forgets_the_agents_seen_this_turn(self):
        """A save loaded back to the human's turn of the same game turn."""
        watch = handoff.HumanTurnWatch(self.cfg)
        watch.observe(self._own(5, 1, True))
        assert watch.observe(self._own(5, 0, True)) is False
        watch.reset()
        assert watch.observe(self._own(5, 0, True)) is True
