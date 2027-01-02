"""Lua builders for running a game command and waiting for its effect.

``command_start.lua`` documents what a command's own Lua has to define, and
``command_marker.lua`` how the wait works. ``civ_mcp/command_runner.py`` uses
these builders; ``handoff.install_command_sync`` installs the two listeners.
"""

from __future__ import annotations

from civ_mcp.lua._helpers import SENTINEL, load_lua_template


def build_command_marker_install() -> str:
    """GameCore context: install the listener that handles a marker."""
    return load_lua_template("command_marker.lua").replace(
        "__MCP_SENTINEL_TAG__", SENTINEL
    )


def build_command_echo_install() -> str:
    """InGame context: install the listener that receives a marker's echo."""
    return load_lua_template("command_echo.lua").replace(
        "__MCP_SENTINEL_TAG__", SENTINEL
    )


def build_no_command() -> str:
    """A command that orders nothing, to wait for what was ordered before."""
    return load_lua_template("command_none.lua")


def build_command_start(command_lua: str) -> str:
    """InGame context: run the command's ``start()`` and send its marker."""
    return (
        load_lua_template("command_start.lua")
        .replace("__LUA_SEND_MARKER__", load_lua_template("command_send_marker.lua"))
        .replace("__MCP_SENTINEL_TAG__", SENTINEL)
        .replace("__LUA_COMMAND__", command_lua)
    )


def build_command_report(seq: int) -> str:
    """InGame context: run ``report()`` if the echo of marker *seq* is there."""
    return (
        load_lua_template("command_report.lua")
        .replace("__LUA_SEND_MARKER__", load_lua_template("command_send_marker.lua"))
        .replace("__SEQ__", str(int(seq)))
        .replace("__MCP_SENTINEL_TAG__", SENTINEL)
    )
