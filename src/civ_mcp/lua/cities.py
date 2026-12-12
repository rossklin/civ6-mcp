"""Cities domain — Lua builders and parsers."""

from __future__ import annotations

import logging

from civ_mcp.lua._helpers import (
    _ITEM_PARAM_MAP,
    _ITEM_TABLE_MAP,
    SENTINEL,
    _bail,
    _bail_lua,
    _int,
    _lua_get_city,
    load_lua_template,
    lua_attack_rules,
    lua_production_check,
    lua_quote,
)
from civ_mcp.lua.models import CitySnapshot

log = logging.getLogger(__name__)


def build_cities_query(only_city_ids: list[int] | None = None) -> str:
    """InGame context: the Cities section of the full game state, as text.

    The Lua lives in ``cities.lua`` and prints the section directly: per
    city a summary line, its buildings and its production options, then the
    distances between cities.

    ``only_city_ids`` limits the description to those cities (used to
    describe a city that was just founded); None describes all of them. With
    a filter the distance lines are limited to the pairs that include a
    described city, and the "City distance matrix" heading is left out.
    """
    if only_city_ids is None:
        id_filter = "nil"
    else:
        id_filter = "{" + ",".join(f"[{int(i)}]=true" for i in only_city_ids) + "}"
    return (
        load_lua_template("cities.lua")
        .replace("__LUA_PRODUCTION_CHECK__", lua_production_check())
        .replace("__ONLY_CITY_IDS__", id_filter)
        .replace("__MCP_SENTINEL_TAG__", SENTINEL)
    )


def build_city_attack(
    city_id: int,
    target_x: int,
    target_y: int,
    district_x: int | None = None,
    district_y: int | None = None,
) -> str:
    """InGame context: fire the ranged strike of a city center or encampment.

    The Lua lives in ``city_attack.lua`` and uses the shared attack rules
    (``lua_attack_rules``) that the "City and District Strikes" listing
    (``district_strikes.lua``) uses, so what is listed is what can be fired
    at: a hostile military unit in view on a tile the engine marks as a
    target. Without ``district_x``/``district_y`` the city center fires; with
    them, the city's defensible district (an encampment) on that tile.

    Prints ``OK:CITY_RANGE_ATTACK|...|pre_hp:hp/max`` or one ``ERR:`` line.
    """
    if (district_x is None) != (district_y is None):
        raise ValueError("district_x and district_y must be given together")
    dx = "nil" if district_x is None else str(int(district_x))
    dy = "nil" if district_y is None else str(int(district_y))
    return (
        load_lua_template("city_attack.lua")
        .replace("__LUA_ATTACK_RULES__", lua_attack_rules())
        .replace("__CITY_ID__", str(int(city_id)))
        .replace("__DISTRICT_X__", dx)
        .replace("__DISTRICT_Y__", dy)
        .replace("__TARGET_X__", str(int(target_x)))
        .replace("__TARGET_Y__", str(int(target_y)))
        .replace("__MCP_SENTINEL_TAG__", SENTINEL)
    )


def build_resolve_city_capture(action: str) -> str:
    """InGame context: resolve a 'Keep or Free City' / 'Raze City' blocker.

    action: 'keep', 'reject', 'raze', 'liberate_founder', 'liberate_previous'
    Tries GetNextRebelledCity first (loyalty flip), then GetNextCapturedCity (conquest).
    """
    directive_map = {
        "keep": "CityDestroyDirectives.KEEP",
        "reject": "CityDestroyDirectives.REJECT",
        "raze": "CityDestroyDirectives.RAZE",
        "liberate_founder": "CityDestroyDirectives.LIBERATE_FOUNDER",
        "liberate_previous": "CityDestroyDirectives.LIBERATE_PREVIOUS_OWNER",
    }
    directive = directive_map.get(action)
    if not directive:
        valid = ", ".join(directive_map.keys())
        return _bail(f"ERR:INVALID_ACTION|Valid actions: {valid}")

    return f"""
local me = Game.GetLocalPlayer()
local player = Players[me]
local city = player:GetCities():GetNextRebelledCity()
local source = "rebelled"
if city == nil then
    city = player:GetCities():GetNextCapturedCity()
    source = "captured"
end
if city == nil then {_bail("ERR:NO_PENDING_CITY|No rebelled or captured city pending decision")} end
local name = Locale.Lookup(city:GetName())
local pop = city:GetPopulation()
local cid = city:GetID()
local params = {{}}
params[UnitOperationTypes.PARAM_FLAGS] = {directive}
local canDo = CityManager.CanStartCommand(city, CityCommandTypes.DESTROY, params)
if not canDo then {_bail_lua(f'"ERR:CANNOT_{action.upper()}|Cannot {action} " .. name .. " (CanStartCommand returned false)"')} end
CityManager.RequestCommand(city, CityCommandTypes.DESTROY, params)
print("OK:{action.upper()}|" .. name .. " (pop " .. pop .. ", id:" .. cid .. ", " .. source .. ")")
print("{SENTINEL}")
"""

def build_produce_item(
    city_id: int,
    item_type: str,
    item_name: str,
    target_x: int | None = None,
    target_y: int | None = None,
) -> str:
    """Set production for a city via CityManager.RequestOperation (InGame context).

    item_type is UNIT/BUILDING/DISTRICT/PROJECT, item_name is e.g.
    UNIT_WARRIOR. Districts and wonders need target_x/target_y for the
    placement tile. The Lua lives in ``produce_item.lua`` (which documents
    the result lines) and uses the shared start check
    (``lua_production_check``) that the production tables use, so an item
    the tables mark CANNOT START is refused here with the same reasons.
    """
    itype = item_type.upper()
    table_name = _ITEM_TABLE_MAP.get(itype)
    param_key = _ITEM_PARAM_MAP.get(itype)
    if table_name is None or param_key is None:
        return _bail(
            "ERR:INVALID_TYPE|item_type must be UNIT, BUILDING, DISTRICT or PROJECT"
        )
    if (target_x is None) != (target_y is None):
        return _bail("ERR:MISSING_COORDS|target_x and target_y must be given together")
    # Districts require placement coordinates
    if itype == "DISTRICT" and target_x is None:
        return _bail_lua(
            lua_quote(
                f"ERR:MISSING_COORDS|{item_name} is a district and requires "
                "target_x/target_y for placement. Use place_map_tack to compare "
                "tiles."
            )
        )
    tx = "nil" if target_x is None else str(int(target_x))
    ty = "nil" if target_y is None else str(int(target_y))
    return (
        load_lua_template("produce_item.lua")
        .replace("__LUA_PRODUCTION_CHECK__", lua_production_check())
        .replace("__CITY_ID__", str(int(city_id)))
        .replace("__ITEM_KIND__", itype)
        .replace("__ITEM_TABLE__", table_name)
        .replace("__PARAM_KEY__", param_key)
        .replace("__ITEM_NAME__", lua_quote(item_name))
        .replace("__TARGET_X__", tx)
        .replace("__TARGET_Y__", ty)
        .replace("__MCP_SENTINEL_TAG__", SENTINEL)
    )


def build_verify_production(city_id: int, item_name: str) -> str:
    """GameCore readback: verify production was set after RequestOperation.

    Uses CurrentlyBuilding() (GameCore) instead of GetCurrentProductionTypeHash()
    which is InGame-only and returns nil in GameCore context.
    """
    return f"""
local me = Game.GetLocalPlayer()
local pCity = Players[me]:GetCities():FindID({city_id})
if pCity == nil then print("NOT_FOUND"); print("{SENTINEL}"); return end
local bq = pCity:GetBuildQueue()
local cur = bq:CurrentlyBuilding()
if cur == "{item_name}" then
    print("CONFIRMED")
else
    print("NOT_SET|current=" .. tostring(cur) .. "|expected={item_name}")
end
print("{SENTINEL}")
"""


def build_purchase_item(
    city_id: int, item_type: str, item_name: str, yield_type: str = "YIELD_GOLD"
) -> str:
    """Purchase a unit or building with gold/faith via CityManager.RequestCommand (InGame context)."""
    itype = item_type.upper()
    table_name = _ITEM_TABLE_MAP.get(itype)
    param_key = _ITEM_PARAM_MAP.get(itype)
    if table_name is None or param_key is None:
        return _bail(
            f"ERR:INVALID_TYPE|Can only purchase UNIT or BUILDING, got {item_type}"
        )
    return f"""
{_lua_get_city(city_id)}
local item = GameInfo.{table_name}["{item_name}"]
if item == nil then {_bail(f"ERR:ITEM_NOT_FOUND|{item_name}")} end
local yieldRow = GameInfo.Yields["{yield_type}"]
if yieldRow == nil then {_bail(f"ERR:YIELD_NOT_FOUND|{yield_type}")} end
local tParams = {{}}
tParams[CityCommandTypes.{param_key}] = item.Hash
tParams[CityCommandTypes.PARAM_YIELD_TYPE] = yieldRow.Index
if "{itype}" == "UNIT" then
    tParams[CityCommandTypes.PARAM_MILITARY_FORMATION_TYPE] = MilitaryFormationTypes.STANDARD_MILITARY_FORMATION
    local cx, cy = pCity:GetX(), pCity:GetY()
    local targetClass = item.FormationClass
    local existing = Map.GetUnitsAt(cx, cy)
    if existing and existing:GetCount() > 0 then
        for u in existing:Units() do
            if u:GetOwner() == me then
                local uDef = GameInfo.Units[u:GetType()]
                if uDef and uDef.FormationClass == targetClass then
                    local uid = u:GetID()
                    {_bail_lua(f'"ERR:STACKING_CONFLICT|Cannot purchase {item_name} — " .. uDef.UnitType .. " (unit_id=" .. uid .. ") is on the city tile. Move it with move_unit(unit_id=" .. uid .. ", target_x, target_y) first, then retry the purchase."')}
                end
            end
        end
    end
end
local cost = pCity:GetGold():GetPurchaseCost(yieldRow.Index, item.Hash, MilitaryFormationTypes.STANDARD_MILITARY_FORMATION)
local isFaith = ("{yield_type}" == "YIELD_FAITH")
local balance
if isFaith then
    balance = Players[me]:GetReligion():GetFaithBalance()
else
    balance = Players[me]:GetTreasury():GetGoldBalance()
end
local suffix = isFaith and "f" or "g"
local canBuy, results = CityManager.CanStartCommand(pCity, CityCommandTypes.PURCHASE, false, tParams, true)
if not canBuy then
    local reasons = {{}}
    if results then
        for _,v in pairs(results) do
            if type(v) == "table" then
                for _,msg in pairs(v) do if type(msg) == "string" then table.insert(reasons, msg) end end
            elseif type(v) == "string" then table.insert(reasons, v)
            end
        end
    end
    if cost > balance then
        table.insert(reasons, 1, "costs " .. math.floor(cost) .. suffix .. " but you only have " .. math.floor(balance) .. suffix)
    end
    local reason = #reasons > 0 and table.concat(reasons, "; ") or "unknown"
    {_bail_lua('"ERR:CANNOT_PURCHASE|" .. reason')}
end
CityManager.RequestCommand(pCity, CityCommandTypes.PURCHASE, tParams)
print("OK:PURCHASED|{item_name}|cost=" .. math.floor(cost) .. suffix .. " (had " .. math.floor(balance) .. suffix .. ")")
print("{SENTINEL}")
"""


def build_city_yield_focus_query(city_id: int) -> str:
    """Get current yield focus settings for a city (InGame context)."""
    return f"""
{_lua_get_city(city_id)}
local citz = pCity:GetCitizens()
local yields = {{"YIELD_FOOD", "YIELD_PRODUCTION", "YIELD_GOLD", "YIELD_SCIENCE", "YIELD_CULTURE", "YIELD_FAITH"}}
for _, yName in ipairs(yields) do
    local yRow = GameInfo.Yields[yName]
    if yRow then
        local favored = citz:IsFavoredYield(yRow.Index)
        local disfavored = citz:IsDisfavoredYield(yRow.Index)
        local status = "neutral"
        if favored then status = "favored" elseif disfavored then status = "disfavored" end
        print("FOCUS|" .. yName .. "|" .. status)
    end
end
print("{SENTINEL}")
"""


def build_set_yield_focus(city_id: int, yield_type: str) -> str:
    """Set or clear a yield focus for a city (InGame context).

    Uses CityManager.RequestCommand with CityCommandTypes.SET_FOCUS.
    yield_type="DEFAULT" clears all focus. Otherwise sets the given yield as favored.
    PARAM_FLAGS: 1 = toggle favored, 0 = toggle disfavored.
    """
    if yield_type.upper() == "DEFAULT":
        # Clear all focus by toggling off any currently favored/disfavored yields
        return f"""
{_lua_get_city(city_id)}
local citz = pCity:GetCitizens()
local cleared = false
for yRow in GameInfo.Yields() do
    if citz:IsFavoredYield(yRow.Index) then
        local tp = {{}}
        tp[CityCommandTypes.PARAM_YIELD_TYPE] = yRow.Index
        tp[CityCommandTypes.PARAM_FLAGS] = 1
        CityManager.RequestCommand(pCity, CityCommandTypes.SET_FOCUS, tp)
        cleared = true
    end
    if citz:IsDisfavoredYield(yRow.Index) then
        local tp = {{}}
        tp[CityCommandTypes.PARAM_YIELD_TYPE] = yRow.Index
        tp[CityCommandTypes.PARAM_FLAGS] = 0
        CityManager.RequestCommand(pCity, CityCommandTypes.SET_FOCUS, tp)
        cleared = true
    end
end
if cleared then print("OK:FOCUS_CLEARED|All yield focus cleared")
else print("OK:FOCUS_CLEARED|No focus was set") end
print("{SENTINEL}")
"""
    yield_name = yield_type.upper()
    if not yield_name.startswith("YIELD_"):
        yield_name = f"YIELD_{yield_name}"
    return f"""
{_lua_get_city(city_id)}
local yRow = GameInfo.Yields["{yield_name}"]
if yRow == nil then {_bail(f"ERR:YIELD_NOT_FOUND|{yield_name}")} end
local citz = pCity:GetCitizens()
-- Clear existing favored focus first
for yr in GameInfo.Yields() do
    if citz:IsFavoredYield(yr.Index) then
        local tp = {{}}
        tp[CityCommandTypes.PARAM_YIELD_TYPE] = yr.Index
        tp[CityCommandTypes.PARAM_FLAGS] = 1
        CityManager.RequestCommand(pCity, CityCommandTypes.SET_FOCUS, tp)
    end
end
-- Set new focus
local tParams = {{}}
tParams[CityCommandTypes.PARAM_YIELD_TYPE] = yRow.Index
tParams[CityCommandTypes.PARAM_FLAGS] = 1
CityManager.RequestCommand(pCity, CityCommandTypes.SET_FOCUS, tParams)
print("OK:FOCUS_SET|{yield_name}|favored")
print("{SENTINEL}")
"""


def parse_city_snapshot_response(lines: list[str]) -> list[CitySnapshot]:
    """Parse ``CITY|`` lines from cities_snapshot.lua into CitySnapshot models.

    Line format (see cities_snapshot.lua, which _take_snapshot in
    game_state.py loads via load_lua_template)::

        CITY|<id>|<name>|<population>|<producing>|<food_surplus>|<turns_to_grow>|<loyalty>|<loyalty_per_turn>|<turns_to_starve>|<housing_multiplier>|<occupied>

    ``<producing>`` is a UNIT_/BUILDING_/DISTRICT_/PROJECT_ type name or
    ``nothing``. Unrelated lines (unsolicited tuner prints) are skipped; a
    ``CITY|`` line with too few fields is skipped with a warning.
    """
    cities: list[CitySnapshot] = []
    for line in lines:
        if not line.startswith("CITY|"):
            continue
        parts = line.split("|")
        if len(parts) < 12:
            log.warning("Skipping malformed city snapshot line: %r", line)
            continue
        cities.append(
            CitySnapshot(
                city_id=_int(parts[1]),
                name=parts[2],
                population=_int(parts[3]),
                currently_building=parts[4],
                food_surplus=float(parts[5]),
                turns_to_grow=_int(parts[6]),
                loyalty=float(parts[7]),
                loyalty_per_turn=float(parts[8]),
                turns_to_starve=_int(parts[9]),
                housing_multiplier=float(parts[10]),
                occupied=parts[11] == "1",
            )
        )
    return cities
