"""Internal helpers — reduce boilerplate in Lua query/action builders."""

from __future__ import annotations

import logging
from collections.abc import Iterable
from pathlib import Path

log =logging.getLogger(__name__)

SENTINEL = "---END---"

_LUA_TEMPLATE_DIR = Path(__file__).resolve().parent
_LUA_TEMPLATE_CACHE: dict[str, str] = {}


def load_lua_template(filename: str) -> str:
    """Read and cache a Lua template file from the lua package directory.

    Templates live as ``.lua`` files next to this module and use distinctive
    ``__TOKEN__`` placeholders (e.g. ``__MCP_SENTINEL_TAG__``) that the caller
    substitutes via ``str.replace`` before sending the Lua to the game. Using
    ``__TOKEN__`` markers — rather than ``{name}`` — avoids collisions with
    Lua's own braces (table literals, ``gsub`` patterns).
    """
    cached = _LUA_TEMPLATE_CACHE.get(filename)
    if cached is None:
        cached = (_LUA_TEMPLATE_DIR / filename).read_text(encoding="utf-8")
        _LUA_TEMPLATE_CACHE[filename] = cached
    return cached


def lua_quote(s: str) -> str:
    """Produce a safe Lua double-quoted string literal.

    Escapes backslashes, double quotes and newlines so arbitrary text (chat
    messages) can be embedded in generated Lua without breaking the string.
    """
    s = s.replace("\\", "\\\\").replace('"', '\\"').replace("\r", "")
    s = s.replace("\n", "\\n")
    return '"' + s + '"'


def lua_string_set(items: Iterable[str]) -> str:
    """A Lua table literal with each string as a key, ``{["a"]=true}``."""
    return "{" + ", ".join(f"[{lua_quote(s)}]=true" for s in items) + "}"


class FreeText:
    """Untrusted free text (a chat message) that may end up in Lua source.

    The command executor hands free-text params to the rest of the server
    wrapped in this class instead of as a plain ``str``, so the text cannot
    be interpolated into Lua by accident: ``str()`` and f-string formatting
    raise. The two ways out are explicit:

    - :meth:`quoted` — a safe Lua string literal, for embedding in Lua.
    - :meth:`raw` — the text itself, for anything that is NOT Lua source
      (the message mailbox, tool results shown to an agent).
    """

    __slots__ = ("_raw",)

    def __init__(self, raw: str) -> None:
        if not isinstance(raw, str):
            raise TypeError(f"FreeText needs a str, got {type(raw).__name__}")
        self._raw = raw

    def raw(self) -> str:
        """The text as written. Never put this into Lua source."""
        return self._raw

    def quoted(self) -> str:
        """The text as a Lua double-quoted string literal."""
        return lua_quote(self._raw)

    def __bool__(self) -> bool:
        return bool(self._raw)

    def __eq__(self, other: object) -> bool:
        return isinstance(other, FreeText) and other._raw == self._raw

    def __hash__(self) -> int:
        return hash(self._raw)

    def __repr__(self) -> str:
        return f"FreeText({self._raw!r})"

    def __str__(self) -> str:
        raise TypeError(
            "FreeText cannot be used as a string: call .quoted() to embed it "
            "in Lua, or .raw() for non-Lua uses"
        )

    def __format__(self, format_spec: str) -> str:
        raise TypeError(
            "FreeText cannot be formatted into a string: call .quoted() to "
            "embed it in Lua, or .raw() for non-Lua uses"
        )

# Item type → GameInfo table name (shared by produce + purchase builders)
_ITEM_TABLE_MAP: dict[str, str] = {
    "UNIT": "Units",
    "BUILDING": "Buildings",
    "DISTRICT": "Districts",
    "PROJECT": "Projects",
}

# Item type → CityOperationTypes param key (shared by produce + purchase builders)
_ITEM_PARAM_MAP: dict[str, str] = {
    "UNIT": "PARAM_UNIT_TYPE",
    "BUILDING": "PARAM_BUILDING_TYPE",
    "DISTRICT": "PARAM_DISTRICT_TYPE",
    "PROJECT": "PARAM_PROJECT_TYPE",
}


def _bail(msg: str) -> str:
    """Python-side helper that expands to the Lua bail pattern.

    Usage in f-strings: ``if cond then {_bail("ERR:REASON")} end``
    Generates: ``print("ERR:REASON"); print("---END---"); return``
    """
    return f'print("{msg}"); print("{SENTINEL}"); return'


def _bail_lua(lua_expr: str) -> str:
    """Like _bail but the argument is a raw Lua expression (for string concatenation).

    Usage in f-strings: ``if cond then {_bail_lua('"ERR:REASON|" .. luaVar')} end``
    Generates: ``print("ERR:REASON|" .. luaVar); print("---END---"); return``
    """
    return f'print({lua_expr}); print("{SENTINEL}"); return'


def _lua_close_diplo_session() -> str:
    """Lua snippet: close any open diplomacy session with ``target``.

    Engine-side session close only — deliberately NO view dismissal: raw
    hide events (ShowIngameUI/HideLeaderScreen) skip the
    DiplomacyActionView's teardown and unbalance the engine's bulk-hide
    bookkeeping (live-observed frozen UI).  If the session popped the
    leader screen, the caller schedules the delayed DAV-context Close()
    instead (GameState._cleanup_diplo_screen).

    Expects ``me`` and ``target`` to be defined in scope.
    """
    return (
        "for r = 1, 5 do "
        "sid = DiplomacyManager.FindOpenSessionID(me, target) "
        "if not sid or sid < 0 then break end "
        'DiplomacyManager.AddResponse(sid, me, "NEGATIVE") '
        "sid = DiplomacyManager.FindOpenSessionID(me, target) "
        "if not sid or sid < 0 then break end "
        "DiplomacyManager.CloseSession(sid) "
        "end"
    )


def unit_not_found_msg(unit_id: int | str) -> str:
    """The ERR line for a unit id that names none of our units.

    ``unit_id`` may be a template token (``__UNIT_ID__``) that the caller
    substitutes later.
    """
    return (
        f"ERR:UNIT_NOT_FOUND|You have no unit with id {unit_id}. Use the "
        "[id:N] value shown for the unit in the Units section of "
        "get_full_game_state."
    )


def _lua_get_unit(unit_id: int) -> str:
    """Lua snippet: look up a unit in InGame context or bail.

    ``unit_id`` is the engine's per-player unit ID (``u:GetID()``); together
    with the owning player it forms the game's canonical ComponentID pair.
    All commanded units belong to the local player.

    The lookup result is checked against the requested id: the engine
    resolves an id by its low bits only, so ``GetUnit(me, 0)`` returns the
    unit whose real id is e.g. 589824 (live-verified, see
    docs/engine-and-project-notes.md). Without the check a wrong or stale id
    silently acts on a different unit.
    """
    return (
        f"local me = Game.GetLocalPlayer() "
        f"local unit = UnitManager.GetUnit(me, {unit_id}) "
        f"if unit == nil or unit:GetID() ~= {unit_id} then "
        f"{_bail(unit_not_found_msg(unit_id))} end"
    )


def _lua_get_unit_gamecore(unit_id: int) -> str:
    """Lua snippet: look up a unit in GameCore context or bail.

    ``FindID`` resolves ids by their low bits like ``UnitManager.GetUnit``
    (see :func:`_lua_get_unit`), so the result's id is checked.
    """
    return (
        f"local me = Game.GetLocalPlayer() "
        f"local unit = Players[me]:GetUnits():FindID({unit_id}) "
        f"if unit == nil or unit:GetID() ~= {unit_id} then "
        f"{_bail(unit_not_found_msg(unit_id))} end"
    )


def _lua_get_city(city_id: int) -> str:
    """Lua snippet: look up a city in InGame context or bail."""
    return (
        f"local me = Game.GetLocalPlayer() "
        f"local pCity = CityManager.GetCity(me, {city_id}) "
        f"if pCity == nil then {_bail('ERR:CITY_NOT_FOUND')} end"
    )


# ---------------------------------------------------------------------------
# Parser helpers — reduce noise in pipe-delimited response parsers
# ---------------------------------------------------------------------------


def _int(s: str) -> int:
    """Parse a string that may be a float representation to int.

    Lua prints integers as floats (e.g. ``3.0``).  This avoids the
    ``int(float(x))`` pattern repeated across every parser.
    """
    return int(float(s))


def drop_trace_lines(lines: list[str], what: str) -> list[str]:
    """Log a query's ``MCP_TRACE|`` lines as warnings and return the rest.

    For templates that print finished text: they print such a line when a
    read fails, and it must not reach the agent. ``what`` names the query in
    the log.
    """
    kept: list[str] = []
    for line in lines:
        if line.startswith("MCP_TRACE|"):
            log.warning("%s: %s", what, line[len("MCP_TRACE|") :])
        else:
            kept.append(line)
    return kept


# ---------------------------------------------------------------------------
# Shared Lua snippet constants — compose into builders via string concat.
# These are plain strings (NOT f-strings), so Lua braces are unescaped.
# Interpolate into f-string builders with {_LUA_RES_VISIBLE} etc.
# ---------------------------------------------------------------------------

# Resource visibility check — expects ``pTech`` in scope.
_LUA_RES_VISIBLE = """\
local function resVisible(resEntry)
    if not resEntry.PrereqTech then return true end
    local t = GameInfo.Technologies[resEntry.PrereqTech]
    return t and pTech:HasTech(t.Index)
end"""

# Effective occupancy class — shared by build_move_unit.lua and units.lua via
# the __LUA_OCCUPANCY_CLASS__ token so the rule is defined once. Religious
# units are FORMATION_CLASS_CIVILIAN in the data but are treated as their own
# class: they co-locate with civilians and military but conflict with each
# other. Detection (ReligiousStrength > 0) mirrors the game's own UI test
# (UnitFlagManager.lua). Units may share a tile iff classes differ.
_LUA_OCCUPANCY_CLASS = """\
local function occupancyClass(info)
    if info == nil then return nil end
    if (info.ReligiousStrength or 0) > 0 then return "RELIGIOUS" end
    return info.FormationClass
end"""


def lua_attack_rules() -> str:
    """Lua snippet: the attack rules shared by the attack listing and command.

    The :func:`lua_game_text` helpers and the occupancyClass helper, followed
    by ``attack_rules.lua``, which defines
    ``attackProfile``, ``classifyAttackTile`` and ``simulateAttack`` (see
    that file). Builders substitute it for a template's
    ``__LUA_ATTACK_RULES__`` line, so ``units.lua`` and ``attack_unit.lua``
    decide what is a target, and how it is fought, by one definition.
    """
    return (
        lua_game_text()
        + "\n"
        + _LUA_OCCUPANCY_CLASS
        + "\n"
        + load_lua_template("attack_rules.lua")
    )


def lua_game_text() -> str:
    """Lua snippet defining ``mcpCleanText(s)`` and ``mcpLocText(key)``.

    They make game text safe for line and ``|`` field parsing and leave its
    markup in; the server cleans markup in every tool result
    (:func:`civ_mcp.game_text.strip_markup`). Builders substitute it for a
    template's ``__LUA_GAME_TEXT__`` line. See ``game_text.lua``.
    """
    return load_lua_template("game_text.lua")


def lua_production_check() -> str:
    """Lua snippet: the production start check shared by table and command.

    ``production_check.lua`` defines ``mcpProductionStartCheck`` (whether a
    city can start an item now, with the engine's reasons when it cannot),
    ``mcpFailureReasons`` and ``mcpTraderCap``, and comes with the
    :func:`lua_game_text` helpers. Builders substitute it for a template's
    ``__LUA_PRODUCTION_CHECK__`` line, so the production tables
    (``cities.lua``) and ``set_city_production`` (``produce_item.lua``) give
    the same verdict and reasons.
    """
    return lua_game_text() + "\n" + load_lua_template("production_check.lua")


def lua_city_citizens() -> str:
    """Lua snippet: what a city's citizens do and what comes of it.

    ``city_citizens.lua`` defines ``mcpCityFocus``, ``mcpCityYields``,
    ``mcpCityGrowth`` and ``mcpWorkedTiles``. Builders substitute it for a
    template's ``__LUA_CITY_CITIZENS__`` line, so the city list
    (``cities.lua``) and ``set_city_focus`` (``city_focus.lua``) report a
    city the same way.
    """
    return load_lua_template("city_citizens.lua")


#: The kinds of notification the server sends the human, by the prefix of
#: their hidden marker: (notification type, icon name). Each kind has a type
#: of its own, because the notification panel stacks by type and shows one
#: icon per stack. The base game defines no icon for the user-defined types,
#: so notification_icon_hook.lua sets these in the panel. The icons are the
#: game's own (Base/Assets/UI/Icons/Icons_Notifications.xml).
USER_NOTIFICATION_KINDS: dict[str, tuple[str, str]] = {
    "MCPDEAL": ("NOTIFICATION_USER_DEFINED_1", "ICON_NOTIFICATION_DIPLOMACY_SESSION"),
    "MCPDIPLO": ("NOTIFICATION_USER_DEFINED_2", "ICON_NOTIFICATION_PLAYER_MET"),
    "MCPCHAT": ("NOTIFICATION_USER_DEFINED_3", "ICON_NOTIFICATION_CITYSTATE_QUEST_COMPLETED"),
}


def lua_notification_kinds() -> str:
    """:data:`USER_NOTIFICATION_KINDS` as a Lua table literal,
    ``{MCPDEAL = {type = "...", icon = "..."}, ...}``."""
    rows = ", ".join(
        f'{prefix} = {{type = "{ntype}", icon = "{icon}"}}'
        for prefix, (ntype, icon) in USER_NOTIFICATION_KINDS.items()
    )
    return "{" + rows + "}"


def lua_user_notification() -> str:
    """Lua snippet defining ``mcpSendUserNotification(pid, marker, summary)``.

    The one way the server sends the human a clickable notification (deal,
    diplomacy and chat), with ``AlwaysUnique`` set so the engine does not
    drop it as a duplicate of another one of the same type. The type follows
    from the marker's prefix (:data:`USER_NOTIFICATION_KINDS`). See
    ``user_notification.lua``.
    """
    return load_lua_template("user_notification.lua").replace(
        "__MCP_NOTIFICATION_KINDS__", lua_notification_kinds()
    )


# Maximum number of religions in this game — defines maxReligions().
# Mirrors the game's own ReligionScreen.lua: the limit comes from the map
# size (Map_GreatPersonClasses.MaxWorldInstances for Great Prophets), NOT
# from the number of players. Returns 0 when the lookup finds nothing, same
# as the game UI; callers treat 0 as "unknown" and omit the slot count.
_LUA_MAX_RELIGIONS = """\
local function maxReligions()
    local found = nil
    pcall(function()
        local mapSize = GameInfo.Maps[Map.GetMapSize()]
        local mapSizeType = mapSize and mapSize.MapSizeType
        if mapSizeType then
            for row in GameInfo.Map_GreatPersonClasses() do
                if row.MapSizeType == mapSizeType and row.GreatPersonClassType == "GREAT_PERSON_CLASS_PROPHET" then
                    found = row.MaxWorldInstances
                end
            end
        end
    end)
    return found or 0
end"""

# Yield label table + formatters for trade route yield display.
# fmtY: format array of {YieldIndex, Amount} objects (from GetOutgoingRoutes).
# fmtFlat/sumFlat: format/sum flat 6-element arrays (from Calculate* APIs).
# Both share the yN label table.
_LUA_YIELD_LABELS = 'local yN = {"F","P","G","S","C","A"}'

_LUA_FMT_Y = """\
local function fmtY(tbl)
    if not tbl then return "" end
    local s = ""
    for _, e in ipairs(tbl) do
        if e.Amount and e.Amount > 0 then
            local idx = e.YieldIndex + 1
            if idx >= 1 and idx <= 6 then
                local amt = e.Amount
                if amt == math.floor(amt) then amt = math.floor(amt) end
                s = s .. yN[idx] .. amt
            end
        end
    end
    return s
end"""

_LUA_FMT_FLAT = """\
local function sumFlat(...)
    local s = {0,0,0,0,0,0}
    for _, t in ipairs({...}) do
        if t then for j = 1, 6 do s[j] = s[j] + (t[j] or 0) end end
    end
    return s
end
local function fmtFlat(arr)
    if not arr then return "" end
    local s = ""
    for j = 1, 6 do
        local v = arr[j]
        if v and v > 0 then
            if v == math.floor(v) then v = math.floor(v) end
            s = s .. yN[j] .. v
        end
    end
    return s
end"""
