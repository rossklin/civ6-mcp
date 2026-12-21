"""Great People domain — Lua builders."""

from __future__ import annotations

import logging

from civ_mcp.lua._helpers import SENTINEL, _bail_lua, load_lua_template, lua_game_text

log = logging.getLogger(__name__)


def build_great_people_query() -> str:
    """Great People timeline as ready-to-show text (InGame context).

    The template (great_people.lua) prints the final text directly: every
    person in the timeline with claimant, our points, the ability texts of
    the game's Great People screen (active effect, where it can be used,
    passive effect, earn conditions), patronize costs and individual_id.
    That is the Great People section of get_full_game_state. Its
    ``MCP_TRACE|`` lines are removed by :func:`great_people_text`.
    """
    return (
        load_lua_template("great_people.lua")
        .replace("__LUA_GAME_TEXT__", lua_game_text())
        .replace("__MCP_SENTINEL_TAG__", SENTINEL)
    )


def great_people_text(lines: list[str]) -> str:
    """Log the query's ``MCP_TRACE|`` lines and return the rest as text."""
    kept: list[str] = []
    for line in lines:
        if line.startswith("MCP_TRACE|"):
            log.warning("great people query: %s", line[len("MCP_TRACE|") :])
        else:
            kept.append(line)
    return "\n".join(kept)


def build_recruit_great_person(individual_id: int) -> str:
    """Recruit a Great Person with accumulated GP points (InGame context)."""
    return f"""
local me = Game.GetLocalPlayer()
local gp = Game.GetGreatPeople()
if not gp:CanRecruitPerson(me, {individual_id}) then
    local ind = GameInfo.GreatPersonIndividuals[{individual_id}]
    local name = ind and Locale.Lookup(ind.Name) or "unknown"
    {_bail_lua('"ERR:CANNOT_RECRUIT|Not enough GP points to recruit " .. name')}
end
local kParams = {{}}
kParams[PlayerOperations.PARAM_GREAT_PERSON_INDIVIDUAL_TYPE] = {individual_id}
UI.RequestPlayerOperation(me, PlayerOperations.RECRUIT_GREAT_PERSON, kParams)
local ind = GameInfo.GreatPersonIndividuals[{individual_id}]
local name = ind and Locale.Lookup(ind.Name) or "unknown"
print("OK:RECRUITED|" .. name)
print("{SENTINEL}")
"""


def build_patronize_great_person(
    individual_id: int, yield_type: str = "YIELD_GOLD"
) -> str:
    """Buy a Great Person with gold or faith (InGame context)."""
    yield_idx = 2 if yield_type == "YIELD_GOLD" else 5  # YieldTypes.GOLD=2, FAITH=5
    return f"""
local me = Game.GetLocalPlayer()
local gp = Game.GetGreatPeople()
if not gp:CanPatronizePerson(me, {individual_id}, {yield_idx}) then
    local ind = GameInfo.GreatPersonIndividuals[{individual_id}]
    local name = ind and Locale.Lookup(ind.Name) or "unknown"
    local cost = gp:GetPatronizeCost(me, {individual_id}, {yield_idx})
    {_bail_lua(f'"ERR:CANNOT_PATRONIZE|Cannot buy " .. name .. " (cost: " .. cost .. " {yield_type.replace("YIELD_", "").lower()})"')}
end
local kParams = {{}}
kParams[PlayerOperations.PARAM_GREAT_PERSON_INDIVIDUAL_TYPE] = {individual_id}
kParams[PlayerOperations.PARAM_YIELD_TYPE] = {yield_idx}
UI.RequestPlayerOperation(me, PlayerOperations.PATRONIZE_GREAT_PERSON, kParams)
local ind = GameInfo.GreatPersonIndividuals[{individual_id}]
local name = ind and Locale.Lookup(ind.Name) or "unknown"
local cost = gp:GetPatronizeCost(me, {individual_id}, {yield_idx})
print("OK:PATRONIZED|" .. name .. "|cost:" .. cost .. " {yield_type.replace("YIELD_", "").lower()}")
print("{SENTINEL}")
"""


def build_reject_great_person(individual_id: int) -> str:
    """Pass on a Great Person (costs faith). InGame context."""
    return f"""
local me = Game.GetLocalPlayer()
local gp = Game.GetGreatPeople()
if not gp:CanRejectPerson(me, {individual_id}) then
    local ind = GameInfo.GreatPersonIndividuals[{individual_id}]
    local name = ind and Locale.Lookup(ind.Name) or "unknown"
    {_bail_lua('"ERR:CANNOT_REJECT|Cannot reject " .. name')}
end
local cost = gp:GetRejectCost(me, {individual_id})
local kParams = {{}}
kParams[PlayerOperations.PARAM_GREAT_PERSON_INDIVIDUAL_TYPE] = {individual_id}
UI.RequestPlayerOperation(me, PlayerOperations.REJECT_GREAT_PERSON, kParams)
local ind = GameInfo.GreatPersonIndividuals[{individual_id}]
local name = ind and Locale.Lookup(ind.Name) or "unknown"
print("OK:REJECTED|" .. name .. "|faith_cost:" .. cost)
print("{SENTINEL}")
"""
