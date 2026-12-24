"""Snapshot of a few values, to compare the GameCore and InGame contexts.

Used by ``civ_mcp/ui_sync.py``.
"""

from __future__ import annotations

from civ_mcp.lua._helpers import SENTINEL, load_lua_template


def build_sync_snapshot(seat_player: int) -> str:
    """The snapshot script, the same for both contexts.

    Run it with ``perspective=False``.
    """
    return (
        load_lua_template("sync_snapshot.lua")
        .replace("__MCP_SENTINEL_TAG__", SENTINEL)
        .replace("__MCP_SEAT__", str(int(seat_player)))
    )


def parse_sync_snapshot(lines: list[str]) -> tuple[bool, dict[str, str]]:
    """``(seat_active, {name: value})``.

    Raises ValueError when the script failed or its reply is incomplete: a
    partial snapshot must not be compared.
    """
    active: bool | None = None
    values: dict[str, str] = {}
    for line in lines:
        if line.startswith("ERR|"):
            raise ValueError(f"sync snapshot reported a Lua error: {line[4:]}")
        if line.startswith("SEAT_ACTIVE|"):
            active = line.split("|", 1)[1].strip() == "true"
        elif line.startswith("VALUE|"):
            _, name, value = line.split("|", 2)
            values[name] = value.strip()
    if active is None:
        raise ValueError(f"sync snapshot gave no SEAT_ACTIVE line: {lines!r}")
    return active, values
