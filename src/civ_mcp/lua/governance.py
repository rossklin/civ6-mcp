"""Governance domain — Lua builders and parsers."""

from __future__ import annotations

import logging

from civ_mcp.lua._helpers import (
    SENTINEL,
    _int,
    load_lua_template,
    lua_command_common,
    lua_game_text,
    lua_quote,
)
from civ_mcp.lua.models import (
    CityStateInfo,
    EnvoyStatus,
)

log = logging.getLogger(__name__)


def build_policies_query(slots_only: bool = False) -> str:
    """Government & policy status as ready-to-show text (InGame context).

    The template (policies.lua) prints the final text directly: current
    government, policy unlock cost, slots with their cards, every unlocked
    government (slot layout + bonuses) and every unlocked policy card. That
    is the Policies section of get_full_game_state. With ``slots_only`` it
    stops after the slots — the short report appended to a change_government
    result.
    """
    return (
        load_lua_template("policies.lua")
        .replace("__LUA_GAME_TEXT__", lua_game_text())
        .replace("__MCP_SLOTS_ONLY__", "true" if slots_only else "false")
        .replace("__MCP_SENTINEL_TAG__", SENTINEL)
    )


def build_set_policies(assignments: dict[int, str]) -> str:
    """Set policy cards in government slots (InGame context).

    assignments maps slot_index -> policy_type string and must cover every
    slot of the current government: a government is only valid with all
    slots filled, so all slots are cleared and refilled in one atomic
    RequestPolicyChanges batch. Partial assignments are refused by the Lua
    (ERR:MISSING_SLOT); slot indices and types for the current government
    come from the Policies section (policies.lua).

    The template (set_policies.lua), a command for
    :func:`civ_mcp.command_runner.run_command`, holds all the Lua —
    structural checks, per-slot pre-checks (CanSlotPolicy OR
    currently-active-in-any-slot: the engine's CanSlotPolicy rejects any
    active policy, but this batch clears every slot, so moving an
    already-slotted card is legal), the price of unlocking, the commit and
    the read of the slots afterwards. This builder only normalizes input and
    injects the {slot, PolicyType} pairs.
    """
    try:
        slot_map = {int(k): str(v).upper() for k, v in assignments.items()}
    except (TypeError, ValueError):
        raise ValueError("slot indices must be integers") from None
    if any(k < 0 for k in slot_map):
        raise ValueError("slot indices must be >= 0")

    # A policy fills one slot only; the any-slot rescue in the template
    # would let a duplicate slip through to a silent engine no-op, so
    # reject up front.
    values = list(slot_map.values())
    dupes = sorted({v for v in values if values.count(v) > 1})
    if dupes:
        raise ValueError(f"each policy fills one slot only: {', '.join(dupes)}")

    pairs = ", ".join(f"{{{k}, {lua_quote(v)}}}" for k, v in sorted(slot_map.items()))
    return load_lua_template("set_policies.lua").replace("__MCP_ASSIGNMENTS__", pairs)


def build_governors_query(include_unappointed: bool = False) -> str:
    """Governor status as ready-to-show text (InGame context).

    The template (governors.lua) prints the final text directly: governor
    points, every appointed governor with its full promotion tree (each
    promotion tagged OWNED / AVAILABLE / LOCKED with its prerequisites), and
    optionally the governors not yet appointed. ``include_unappointed`` is
    False for the Governors section of get_full_game_state and True for the
    get_available_governors tool.
    """
    return (
        load_lua_template("governors.lua")
        .replace("__LUA_GAME_TEXT__", lua_game_text())
        .replace("__MCP_INCLUDE_UNAPPOINTED__", "true" if include_unappointed else "false")
        .replace("__MCP_SENTINEL_TAG__", SENTINEL)
    )


def build_appoint_governor(governor_type: str) -> str:
    """The appoint_governor command, for
    :func:`civ_mcp.command_runner.run_command` (``appoint_governor.lua``)."""
    return load_lua_template("appoint_governor.lua").replace(
        "__MCP_GOVERNOR_TYPE__", lua_quote(governor_type.upper())
    )


GOVERNOR_TARGET_KINDS = ("OWN_CITY", "CITY_STATE", "MAJOR_CIV")


def build_assign_governor(governor_type: str, target_kind: str, target_id: int) -> str:
    """The assign_governor command, for
    :func:`civ_mcp.command_runner.run_command` (``assign_governor.lua``).

    ``target_id`` is a city id for ``OWN_CITY`` and a player id for
    ``CITY_STATE`` (its city) and ``MAJOR_CIV`` (its capital).
    """
    if target_kind not in GOVERNOR_TARGET_KINDS:
        raise ValueError(f"Unknown governor target kind: {target_kind!r}")
    return (
        load_lua_template("assign_governor.lua")
        .replace("__LUA_GAME_TEXT__", lua_game_text())
        .replace("__LUA_COMMAND_COMMON__", lua_command_common())
        .replace("__MCP_GOVERNOR_TYPE__", lua_quote(governor_type.upper()))
        .replace("__MCP_TARGET_KIND__", target_kind)
        .replace("__MCP_TARGET_ID__", str(int(target_id)))
    )


def build_promote_governor(governor_type: str, promotion_type: str) -> str:
    """The promote_governor command, for
    :func:`civ_mcp.command_runner.run_command` (``promote_governor.lua``)."""
    return (
        load_lua_template("promote_governor.lua")
        .replace("__MCP_GOVERNOR_TYPE__", lua_quote(governor_type.upper()))
        .replace("__MCP_PROMOTION_TYPE__", lua_quote(promotion_type.upper()))
    )


def build_city_states_query(only_player_ids: list[int] | None = None) -> str:
    """List known city-states with envoy info (InGame context).

    The Lua is in city_states.lua. With *only_player_ids* only those
    city-states are listed (the world watch uses this for one just met).
    """
    only = (
        "nil"
        if only_player_ids is None
        else "{" + ",".join(f"[{int(pid)}]=true" for pid in only_player_ids) + "}"
    )
    return (
        load_lua_template("city_states.lua")
        .replace("__LUA_GAME_TEXT__", lua_game_text())
        .replace("__MCP_ONLY_IDS_TAG__", only)
        .replace("__MCP_SENTINEL_TAG__", SENTINEL)
    )


def build_player_kind_query(player_id: int) -> str:
    """InGame context: is this player a major civ, a city-state or neither
    (``player_kind.lua``)."""
    return (
        load_lua_template("player_kind.lua")
        .replace("__MCP_PLAYER_ID__", str(int(player_id)))
        .replace("__MCP_SENTINEL_TAG__", SENTINEL)
    )


CITY_STATE_OPS = ("LEVY", "WAR", "PEACE")


def build_city_state_op(player_id: int, op: str) -> str:
    """A city-state operation, for :func:`civ_mcp.command_runner.run_command`.

    ``op`` is ``LEVY`` (levy its military), ``WAR`` (declare war) or
    ``PEACE`` (make peace). City-states take plain player operations, not
    diplomacy sessions; see ``city_state_op.lua``. Check first with
    :func:`build_player_kind_query` that the player is a city-state.
    """
    if op not in CITY_STATE_OPS:
        raise ValueError(f"Unknown city-state op: {op!r}")
    return (
        load_lua_template("city_state_op.lua")
        .replace("__LUA_COMMAND_COMMON__", lua_command_common())
        .replace("__MCP_PLAYER_ID__", str(int(player_id)))
        .replace("__MCP_OP__", op)
    )


def build_send_envoy(city_state_player_id: int) -> str:
    """The send_envoy command, for :func:`civ_mcp.command_runner.run_command`
    (``send_envoy.lua``)."""
    return load_lua_template("send_envoy.lua").replace(
        "__MCP_PLAYER_ID__", str(int(city_state_player_id))
    )


def build_dedications_query() -> str:
    """Era age and dedications as ready-to-show text (InGame context).

    The template (dedications.lua) prints the final text directly: the
    current age and era score, and the active dedications with their names
    and bonuses. There is no builder for choosing one: the built-in AI does
    it for a managed civ before the agent gets its turn (see "Dedications"
    in docs/engine-and-project-notes.md).
    """
    return (
        load_lua_template("dedications.lua")
        .replace("__LUA_GAME_TEXT__", lua_game_text())
        .replace("__MCP_SENTINEL_TAG__", SENTINEL)
    )


def build_change_government(gov_type: str) -> str:
    """The change_government command, for
    :func:`civ_mcp.command_runner.run_command` (``change_government.lua``)."""
    return load_lua_template("change_government.lua").replace(
        "__MCP_GOVERNMENT__", lua_quote(gov_type.upper())
    )


def _parse_other_envoys(raw: str) -> list[tuple[str, int]] | None:
    """Parse ``"name:count;name:count"`` (other civs' envoys at a
    city-state). Returns None when the query could not read them ("?")."""
    if raw == "?":
        return None
    result: list[tuple[str, int]] = []
    for entry in raw.split(";"):
        name, sep, count = entry.rpartition(":")
        if not sep:
            continue
        try:
            result.append((name, _int(count)))
        except ValueError:
            log.warning("city-states query: malformed envoy entry %r", entry)
    return result


def parse_city_states_response(lines: list[str]) -> EnvoyStatus:
    """Parse TOKENS|, CS| and QUEST| lines from build_city_states_query."""
    tokens = 0
    city_states: list[CityStateInfo] = []

    for line in lines:
        if line.startswith("TOKENS|"):
            tokens = int(line.split("|")[1])
        elif line.startswith("CS|"):
            parts = line.split("|")
            if len(parts) >= 8:
                city_states.append(
                    CityStateInfo(
                        player_id=int(parts[1]),
                        name=parts[2],
                        city_state_type=parts[3],
                        envoys_sent=int(parts[4]),
                        suzerain_id=int(parts[5]),
                        suzerain_name=parts[6],
                        can_send_envoy=parts[7] == "1",
                        at_war=len(parts) > 8 and parts[8] == "1",
                        can_levy=len(parts) > 9 and parts[9] == "1",
                        levy_cost=_int(parts[10]) if len(parts) > 10 else -1,
                        levy_turns_left=_int(parts[11]) if len(parts) > 11 else -1,
                        suzerain_bonus=parts[12] if len(parts) > 12 else "",
                        other_envoys=(
                            _parse_other_envoys(parts[13])
                            if len(parts) > 13
                            else None
                        ),
                    )
                )
        elif line.startswith("QUEST|"):
            # Follows the CS line of the city-state that gave the quest.
            parts = line.split("|")
            if (
                len(parts) == 4
                and city_states
                and parts[1] == str(city_states[-1].player_id)
            ):
                city_states[-1].quests.append((parts[2], parts[3]))
            else:
                log.warning("city-states query: malformed quest line %r", line)
        elif line.startswith("WARN|"):
            log.warning("city-states query: %s", line[5:])

    return EnvoyStatus(tokens_available=tokens, city_states=city_states)
