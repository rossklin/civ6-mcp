"""Ranged strikes of our city centers and encampments: builder and parser."""

from __future__ import annotations

import logging

from civ_mcp.lua._helpers import SENTINEL, load_lua_template, lua_attack_rules
from civ_mcp.lua.models import DistrictStrike
from civ_mcp.lua.units import _parse_attack_target

log = logging.getLogger(__name__)


def build_district_strikes_query() -> str:
    """InGame context: our districts that can strike now, with their targets.

    The Lua lives in ``district_strikes.lua``. For each city center or
    encampment the engine lets strike this turn it prints one ``STRIKE|``
    line with the hostile military units it can hit and the engine's
    estimate for each. It uses the shared attack rules
    (``lua_attack_rules``), as the ``city_attack`` command does, so what is
    listed is what can be fired at. Read the reply with
    :func:`parse_district_strikes_response`.
    """
    return (
        load_lua_template("district_strikes.lua")
        .replace("__LUA_ATTACK_RULES__", lua_attack_rules())
        .replace("__MCP_SENTINEL_TAG__", SENTINEL)
    )


def parse_district_strikes_response(lines: list[str]) -> list[DistrictStrike]:
    """Parse the reply of ``build_district_strikes_query``.

    ``STRIKE|city id|city name|DISTRICT_ type|cc|x,y|strength|tokens`` gives
    one district; the tokens are parsed like the targets of the Units
    section. Trace lines (a lookup that failed in the Lua, which says which
    and why) and lines that cannot be read go to the log.
    """
    strikes: list[DistrictStrike] = []
    for line in lines:
        if not line.strip():
            continue
        if line.startswith("MCP_TRACE|"):
            log.warning("district strikes query: %s", line[len("MCP_TRACE|") :])
            continue
        if not line.startswith("STRIKE|"):
            log.warning("district strikes query: unexpected line: %s", line)
            continue
        parts = line.split("|", 7)
        try:
            x, y = parts[5].split(",")
            strikes.append(
                DistrictStrike(
                    city_id=int(float(parts[1])),
                    city_name=parts[2].strip(),
                    district_type=parts[3],
                    is_city_center=parts[4] == "1",
                    x=int(x),
                    y=int(y),
                    strength=int(float(parts[6])),
                    targets=[
                        _parse_attack_target(tok) for tok in parts[7].split(";") if tok
                    ],
                )
            )
        except (ValueError, IndexError):
            log.warning("district strikes query: malformed line: %s", line)
    return strikes
