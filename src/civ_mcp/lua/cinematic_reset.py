"""Builder for the cinematic mode fallback of ``dismiss_popup``.

See cinematic_reset.lua for what it does and why it leaves an open popup alone.
"""

from __future__ import annotations

from collections.abc import Iterable

from civ_mcp.lua._helpers import SENTINEL, load_lua_template, lua_quote


def build_cinematic_reset(popup_names: Iterable[str], reset: bool) -> str:
    """The script, for InGame. With ``reset=False`` it only reports."""
    return (
        load_lua_template("cinematic_reset.lua")
        .replace("__MCP_POPUPS__", ", ".join(lua_quote(n) for n in popup_names))
        .replace("__MCP_RESET__", "true" if reset else "false")
        .replace("__MCP_SENTINEL_TAG__", SENTINEL)
    )
