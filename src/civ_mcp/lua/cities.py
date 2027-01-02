"""Cities domain — Lua builders and parsers."""

from __future__ import annotations

from civ_mcp.lua._helpers import (
    _ITEM_PARAM_MAP,
    _ITEM_TABLE_MAP,
    SENTINEL,
    drop_trace_lines,
    load_lua_template,
    lua_attack_rules,
    lua_city_citizens,
    lua_command_common,
    lua_production_check,
    lua_quote,
)


def build_cities_query(only_city_ids: list[int] | None = None) -> str:
    """InGame context: the Cities section of the full game state, as text.

    The Lua lives in ``cities.lua`` and prints the section directly: first
    the game's tooltip of every item in the cities' production options,
    once per type, then per city a summary line, its buildings, its yield focus, the tiles its
    citizens work, the tiles it can buy and its production options, then the
    distances between cities.

    ``only_city_ids`` limits the description to those cities (used to
    describe a city that was just founded); None describes all of them. With
    a filter the distance lines are limited to the pairs that include a
    described city, and the "City distance matrix" heading is left out.

    Its ``MCP_TRACE|`` lines are removed by :func:`cities_text`.
    """
    if only_city_ids is None:
        id_filter = "nil"
    else:
        id_filter = "{" + ",".join(f"[{int(i)}]=true" for i in only_city_ids) + "}"
    return (
        load_lua_template("cities.lua")
        .replace("__LUA_PRODUCTION_CHECK__", lua_production_check())
        .replace("__LUA_CITY_CITIZENS__", lua_city_citizens())
        .replace("__ONLY_CITY_IDS__", id_filter)
        .replace("__MCP_SENTINEL_TAG__", SENTINEL)
    )


def cities_text(lines: list[str]) -> str:
    """Log the query's ``MCP_TRACE|`` lines and return the rest as text."""
    return "\n".join(drop_trace_lines(lines, "cities query"))


def build_city_attack(
    city_id: int,
    target_x: int,
    target_y: int,
    district_x: int | None = None,
    district_y: int | None = None,
) -> str:
    """The city_attack command, for :func:`civ_mcp.command_runner.run_command`:
    fire the ranged strike of a city center or encampment.

    The Lua lives in ``city_attack.lua`` and uses the shared attack rules
    (``lua_attack_rules``) that the "City and District Strikes" listing
    (``district_strikes.lua``) uses, so what is listed is what can be fired
    at: a hostile military unit in view on a tile the engine marks as a
    target. Without ``district_x``/``district_y`` the city center fires; with
    them, the city's defensible district (an encampment) on that tile.
    """
    if (district_x is None) != (district_y is None):
        raise ValueError("district_x and district_y must be given together")
    dx = "nil" if district_x is None else str(int(district_x))
    dy = "nil" if district_y is None else str(int(district_y))
    return (
        load_lua_template("city_attack.lua")
        .replace("__LUA_ATTACK_RULES__", lua_attack_rules())
        .replace("__LUA_COMMAND_COMMON__", lua_command_common())
        .replace("__CITY_ID__", str(int(city_id)))
        .replace("__DISTRICT_X__", dx)
        .replace("__DISTRICT_Y__", dy)
        .replace("__TARGET_X__", str(int(target_x)))
        .replace("__TARGET_Y__", str(int(target_y)))
    )


def build_resolve_city_capture(action: str) -> str:
    """The resolve_city_capture command, for
    :func:`civ_mcp.command_runner.run_command`: decide on a city that was
    conquered or that joined us through loyalty.

    ``action`` is keep, reject, raze, liberate_founder or liberate_previous;
    ``resolve_city_capture.lua`` refuses anything else.
    """
    return load_lua_template("resolve_city_capture.lua").replace(
        "__MCP_CHOICE__", lua_quote(action.lower())
    )


def _item_template(filename: str, city_id: int, item_type: str, item_name: str) -> str:
    """A template about one item of a city, with the placeholders that
    produce_item.lua and purchase_item.lua share filled in."""
    kind = item_type.upper()
    if kind not in _ITEM_TABLE_MAP:
        raise ValueError(
            f"item_type must be {', '.join(_ITEM_TABLE_MAP)}, got {item_type!r}"
        )
    return (
        load_lua_template(filename)
        .replace("__LUA_COMMAND_COMMON__", lua_command_common())
        .replace("__CITY_ID__", str(int(city_id)))
        .replace("__ITEM_KIND__", kind)
        .replace("__ITEM_TABLE__", _ITEM_TABLE_MAP[kind])
        .replace("__PARAM_KEY__", _ITEM_PARAM_MAP[kind])
        .replace("__ITEM_NAME__", lua_quote(item_name.upper()))
    )


def build_produce_item(
    city_id: int,
    item_type: str,
    item_name: str,
    target_x: int | None = None,
    target_y: int | None = None,
) -> str:
    """The set_city_production command, for
    :func:`civ_mcp.command_runner.run_command`.

    item_type is UNIT/BUILDING/DISTRICT/PROJECT, item_name is e.g.
    UNIT_WARRIOR. Districts and wonders need target_x/target_y for the
    placement tile, unless the city has already placed them (only the game
    knows, so the Lua checks it). The Lua lives in ``produce_item.lua``
    (which documents the refusals) and uses the shared start check
    (``lua_production_check``) that the production tables use, so an item
    the tables mark CANNOT START is refused here with the same reasons.

    Raises ValueError for another item type or half a tile.
    """
    if (target_x is None) != (target_y is None):
        raise ValueError("target_x and target_y must be given together")
    return (
        _item_template("produce_item.lua", city_id, item_type, item_name)
        .replace("__LUA_PRODUCTION_CHECK__", lua_production_check())
        .replace("__TARGET_X__", "nil" if target_x is None else str(int(target_x)))
        .replace("__TARGET_Y__", "nil" if target_y is None else str(int(target_y)))
    )


def build_purchase_item(
    city_id: int, item_type: str, item_name: str, yield_type: str = "YIELD_GOLD"
) -> str:
    """The purchase_item command, for
    :func:`civ_mcp.command_runner.run_command`: buy an item with gold or faith
    (``purchase_item.lua``). Raises ValueError for another item type."""
    return _item_template(
        "purchase_item.lua", city_id, item_type, item_name
    ).replace("__YIELD_TYPE__", lua_quote(yield_type.upper()))


def build_city_focus(city_id: int, wanted: dict[str, str]) -> str:
    """The set_city_focus command, for
    :func:`civ_mcp.command_runner.run_command` (``city_focus.lua``).

    ``wanted`` is the whole focus, yield type to "focused", "ignored" or
    "normal"; a yield that is not in it becomes normal.
    """
    table = ", ".join(f"[{lua_quote(y)}] = {lua_quote(s)}" for y, s in wanted.items())
    return (
        load_lua_template("city_focus.lua")
        .replace("__LUA_CITY_CITIZENS__", lua_city_citizens())
        .replace("__LUA_COMMAND_COMMON__", lua_command_common())
        .replace("__CITY_ID__", str(int(city_id)))
        .replace("__WANTED__", "{" + table + "}")
    )
