"""Diplomacy domain — Lua builders and parsers."""

from __future__ import annotations

import logging
from dataclasses import dataclass

from civ_mcp.lua._helpers import (
    SENTINEL,
    _bail,
    _bail_lua,
    _lua_close_diplo_session,
    load_lua_template,
    lua_quote,
)
from civ_mcp.lua.models import (
    DealItem,
    DealOptions,
    DiplomacySession,
    OwnAbilities,
    PendingDeal,
    TradeableCity,
    TraitInfo,
    UniqueInfo,
)

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Deal durations
# ---------------------------------------------------------------------------

# Turns for gold-per-turn and non-accumulating (luxury) resource deal items.
# The native trade screen hard-codes the same number at every game speed
# (DiplomacyDealView.lua: ms_DefaultMultiTurnGoldDuration, and SetDuration(30)
# for resources). Accumulating (strategic) resources are a lump sum with
# duration 0 instead. Whether the engine scales 30 by game speed afterwards is
# not verified.
MULTI_TURN_DEAL_DURATION = 30

# Line prefix printed by mcpAgreementDuration (deal_agreement_duration.lua)
# when the engine offers no duration for an agreement.
DEAL_DURATION_WARN_PREFIX = "WARN:DEAL_DURATION|"
# Line prefix printed by lua_deal_validity_gate when the engine would not
# accept a deal (deal_validity.lua); the rest of the line is the reason.
DEAL_INVALID_PREFIX = "DEAL_INVALID|"


def lua_agreement_duration_helper() -> str:
    """Lua defining ``mcpAgreementDuration(deal, fromP, partyA, partyB, subType)``.

    Agreement items take their duration from the engine's list of possible
    deal items, as the native trade screen does. Put this at the top of any
    script that adds agreement items to a deal.
    """
    return load_lua_template("deal_agreement_duration.lua").replace(
        "__DEAL_DURATION_WARN_PREFIX__", DEAL_DURATION_WARN_PREFIX
    )


def log_deal_warnings(lines: list[str]) -> None:
    """Log the agreement durations ``mcpAgreementDuration`` printed that it
    could not set."""
    for line in lines:
        if line.startswith(DEAL_DURATION_WARN_PREFIX):
            log.warning(
                "Agreement duration not set: %s",
                line[len(DEAL_DURATION_WARN_PREFIX):],
            )


def deal_invalid_reason(lines: list[str]) -> str | None:
    """The reason a :func:`lua_deal_validity_gate` printed, or None when the
    deal passed it."""
    for line in lines:
        if line.startswith(DEAL_INVALID_PREFIX):
            return line[len(DEAL_INVALID_PREFIX):]
    return None


def lua_deal_validity_helper() -> str:
    """Lua defining ``mcpDealProblems(deal)`` (deal_validity.lua): nil when
    the engine would accept the deal, else a list of readable problems. Put
    this at the top of any script that uses :func:`lua_deal_validity_gate`."""
    return load_lua_template("deal_validity.lua")


def lua_deal_validity_gate(clear_lua: str) -> str:
    """Lua snippet, after a working deal's items are added: when the engine
    would not accept ``deal``, print ``DEAL_INVALID_PREFIX`` + the reason,
    run ``clear_lua`` (clear the working deal), print the sentinel and stop
    the script, so the deal is never sent."""
    return (
        "do local problems = mcpDealProblems(deal) "
        "if problems then "
        f'print("{DEAL_INVALID_PREFIX}" .. table.concat(problems, "; ")) '
        f"{clear_lua} "
        f'print("{SENTINEL}") return end end '
    )


def lua_resource_deal_item(
    from_var: str, value_type_expr: str, amount: int, duration: int
) -> str:
    """Lua snippet adding one resource item to ``deal``, as the native trade
    screen does.

    ``value_type_expr`` is a Lua expression for the ``GameInfo.Resources``
    index. ``amount``/``duration``: a lump sum (duration 0) for accumulating
    (strategic) resources, amount 1 for ``MULTI_TURN_DEAL_DURATION`` turns
    otherwise. Whether the item can be given is checked for the whole deal by
    :func:`lua_deal_validity_gate`.
    """
    return (
        f"do local ri = deal:AddItemOfType(DealItemTypes.RESOURCES, {from_var}) "
        f"if ri then ri:SetValueType({value_type_expr}) "
        f"ri:SetAmount({int(amount)}) ri:SetDuration({int(duration)}) end end "
    )


def build_trade_resources_check(
    proposer_id: int, target_id: int, entries: list[tuple[str, int]]
) -> str:
    """Lua reporting, for each ``(RESOURCE_TYPE, giver_player_id)`` entry,
    how the engine trades that resource and how much the giver can give
    (InGame context, where diplomacy state is fresh).

    Output: one ``RES|name|giver|lump|class|max|valid`` line per entry (see
    trade_resources_check.lua), then the sentinel.
    """
    items = ", ".join(
        f"{{name={lua_quote(name)}, from={int(giver)}}}" for name, giver in entries
    )
    return (
        load_lua_template("trade_resources_check.lua")
        .replace("__MCP_PROPOSER__", str(int(proposer_id)))
        .replace("__MCP_TARGET__", str(int(target_id)))
        .replace("__MCP_ITEMS__", "{" + items + "}")
        .replace("__MCP_SENTINEL_TAG__", SENTINEL)
    )


# ---------------------------------------------------------------------------
# Diplomatic-action constants (shared by the engine builder and the mailbox)
# ---------------------------------------------------------------------------

# Actions whose target gets to accept or reject. Only these are mailbox-routed
# to managed civs; one-way actions (denounce, war declarations) always go
# straight to the engine.
RESPONSEABLE_DIPLO_ACTIONS: frozenset[str] = frozenset(
    {"DECLARE_FRIENDSHIP", "DIPLOMATIC_DELEGATION", "RESIDENT_EMBASSY"}
)

# action_name -> DiplomacyManager.RequestSession string. Single source of truth
# for build_send_diplo_action and the diplo mailbox (which must open the same
# session type when the proposer later executes an accepted proposal).
DIPLO_SESSION_STRING_MAP: dict[str, str] = {
    "DECLARE_FRIENDSHIP": "DECLARE_FRIEND",
    "DIPLOMATIC_DELEGATION": "DIPLOMATIC_DELEGATION",
    "RESIDENT_EMBASSY": "RESIDENT_EMBASSY",
    "DENOUNCE": "DENOUNCE",
    # War declarations — session strings match action names.
    "DECLARE_SURPRISE_WAR": "DECLARE_SURPRISE_WAR",
    "DECLARE_FORMAL_WAR": "DECLARE_FORMAL_WAR",
    "DECLARE_HOLY_WAR": "DECLARE_HOLY_WAR",
    "DECLARE_LIBERATION_WAR": "DECLARE_LIBERATION_WAR",
    "DECLARE_RECONQUEST_WAR": "DECLARE_RECONQUEST_WAR",
    "DECLARE_PROTECTORATE_WAR": "DECLARE_PROTECTORATE_WAR",
    "DECLARE_COLONIAL_WAR": "DECLARE_COLONIAL_WAR",
    "DECLARE_TERRITORIAL_WAR": "DECLARE_TERRITORIAL_WAR",
}

# Inverse map: session string -> action_name. The diplo shim reports the
# session string the UI passed to RequestSession (e.g. "DECLARE_FRIEND"),
# which maps back to the mailbox's action_name (e.g. DECLARE_FRIENDSHIP).
SESSION_STRING_TO_ACTION: dict[str, str] = {
    v: k for k, v in DIPLO_SESSION_STRING_MAP.items()
}

# action_name -> DiplomacyActionTypes enum key (the InGame context's enum
# table) used by DiplomacyManager.SendAction to prime an orphan session so
# the DiplomacyActionView adopts it. Live-verified enum keys
# (DIPLO_EXECUTION_PLAN.md §2): DECLARE_FRIEND / SET_DELEGATION / SET_EMBASSY.
DIPLO_ACTION_TO_ENUM: dict[str, str] = {
    "DECLARE_FRIENDSHIP": "DECLARE_FRIEND",
    "DIPLOMATIC_DELEGATION": "SET_DELEGATION",
    "RESIDENT_EMBASSY": "SET_EMBASSY",
}


# Lua helper injected into queries that emit trait/unique text. Strips the raw
# ``[ICON_*]``, ``[NEWLINE]`` and ``[COLOR]`` markup tokens that Locale.Lookup
# leaves in ability/unique descriptions, and collapses whitespace, so the
# rendered text is readable for the LLM. Each section runs inside its own
# pcall(function() ... end) scope in the unified query, so the ``local``
# declaration does not collide across sections.
_LUA_CLEAN_TEXT = """
local function _cleanText(s)
    if s == nil then return "" end
    s = tostring(s)
    s = s:gsub("%[ICON_[%w_]+%]", "")
    s = s:gsub("%[NEWLINE%]", " ")
    s = s:gsub("%[COLOR[%w_]*%]", "")
    s = s:gsub("%[/COLOR%]", "")
    s = s:gsub("|", "/")
    s = s:gsub("%s+", " ")
    return s
end
-- Nil-safe localized lookup: GameInfo rows may have nil Name/Description
-- (e.g. marker traits, or rows lacking a Description column), and
-- Locale.Lookup(nil) raises an error that would kill the whole section.
local function _loc(rawKey)
    if rawKey == nil then return "" end
    return _cleanText(Locale.Lookup(rawKey))
end
"""

# Lua snippet that builds a ``traitUniques`` map: traitType -> list of
# "CATEGORY|name|description" strings for the unique units/buildings/
# districts/improvements granted by that trait. Used by the own-abilities
# query (diplomacy.lua, the per-rival uniques consumer, builds its own
# record-shaped copy inline).
_LUA_BUILD_TRAIT_UNIQUES = _LUA_CLEAN_TEXT + """
local traitUniques = {}
local function addUnique(t, kind, name, desc)
    if t == nil then return end
    if traitUniques[t] == nil then traitUniques[t] = {} end
    table.insert(traitUniques[t], kind .. "|" .. name .. "|" .. desc)
end
for u in GameInfo.Units() do addUnique(u.TraitType, "UNIT", _loc(u.Name), _loc(u.Description)) end
for b in GameInfo.Buildings() do addUnique(b.TraitType, "BUILDING", _loc(b.Name), _loc(b.Description)) end
for d in GameInfo.Districts() do addUnique(d.TraitType, "DISTRICT", _loc(d.Name), _loc(d.Description)) end
for imp in GameInfo.Improvements() do addUnique(imp.TraitType, "IMPROVEMENT", _loc(imp.Name), _loc(imp.Description)) end
"""


def build_own_abilities_query() -> str:
    """Resolve the local player's own civ/leader abilities and uniques.

    Emits ``CIV|civName|leaderName``, then ``TRAIT|kind|name|desc`` and
    ``UNIQUE|category|name|desc`` lines. Runs in InGame context (works in
    GameCore too — only uses GameInfo + PlayerConfigurations).
    """
    return """
local me = Game.GetLocalPlayer()
local cfg = PlayerConfigurations[me]
local civName = Locale.Lookup(cfg:GetCivilizationShortDescription())
local leaderName = Locale.Lookup(cfg:GetLeaderName())
print("CIV|" .. civName:gsub("|","/") .. "|" .. leaderName:gsub("|","/"))
{TRAIT_UNIQUES}
local civType = cfg:GetCivilizationTypeName()
local leaderType = cfg:GetLeaderTypeName()
local traitSeen = {}
for ct in GameInfo.CivilizationTraits() do
    if ct.CivilizationType == civType and traitSeen[ct.TraitType] == nil then
        traitSeen[ct.TraitType] = true
        local tDef = GameInfo.Traits[ct.TraitType]
        if tDef and tDef.Description and tDef.Description ~= "" then
            local tName = _loc(tDef.Name)
            if tName == "" then tName = ct.TraitType end
            local tDesc = _loc(tDef.Description)
            print("TRAIT|CIVILIZATION|" .. tName .. "|" .. tDesc)
        end
    end
end
for lt in GameInfo.LeaderTraits() do
    if lt.LeaderType == leaderType and traitSeen[lt.TraitType] == nil then
        traitSeen[lt.TraitType] = true
        local tDef = GameInfo.Traits[lt.TraitType]
        if tDef and tDef.Description and tDef.Description ~= "" then
            local tName = _loc(tDef.Name)
            if tName == "" then tName = lt.TraitType end
            local tDesc = _loc(tDef.Description)
            print("TRAIT|LEADER|" .. tName .. "|" .. tDesc)
        end
    end
end
for t in pairs(traitSeen) do
    local list = traitUniques[t]
    if list then
        for _, u in ipairs(list) do
            print("UNIQUE|" .. u)
        end
    end
end
print("{SENTINEL}")
""".replace("{SENTINEL}", SENTINEL).replace("{TRAIT_UNIQUES}", _LUA_BUILD_TRAIT_UNIQUES)


def build_diplomacy_session_query() -> str:
    """Scan for open diplomacy sessions targeting the local player (InGame).

    Emits one minimal line per session — ``SESSION|<pid>|<civ>|<leader>`` —
    the only consumer being end_turn's auto-resolve, which closes sessions
    silently.  No relationship/war flag: it cannot distinguish "war
    declared" from "peace offer from a wartime rival" — war declarations
    and denouncements reach the agent as the game's own notifications.
    Must run in the InGame context — ``DiplomacyManager`` is nil in GameCore.
    """
    return f"""
local me = Game.GetLocalPlayer()
local found = false
for i = 0, 62 do
    if i ~= me and Players[i] and Players[i]:IsAlive() then
        local sid = DiplomacyManager.FindOpenSessionID(me, i)
        if sid and sid >= 0 then
            local cfg = PlayerConfigurations[i]
            local civName = Locale.Lookup(cfg:GetCivilizationShortDescription())
            local leaderName = Locale.Lookup(cfg:GetLeaderName())
            print("SESSION|" .. i .. "|" .. civName:gsub("|","/") .. "|" .. leaderName:gsub("|","/"))
            found = true
        end
    end
end
if not found then print("NONE") end
print("{SENTINEL}")
"""


def build_diplomacy_overview_query(
    managed_ids: tuple[int, ...], only_player_ids: list[int] | None = None
) -> str:
    """The "Known Civilizations" text, printed by diplomacy.lua (InGame).

    *managed_ids* are the civs played through this server: their attitude,
    modifiers and agendas are hidden. With *only_player_ids* only the blocks
    of those civs are printed, without the count line, and a listed civ we
    have not met prints nothing (the world watch uses this for a civ that
    was just met).
    """

    def lua_set(ids) -> str:
        return "{" + ",".join(f"[{int(pid)}]=true" for pid in ids) + "}"

    only = "nil" if only_player_ids is None else lua_set(only_player_ids)
    return (
        load_lua_template("diplomacy.lua")
        .replace("__MCP_MANAGED_IDS_TAG__", lua_set(managed_ids))
        .replace("__MCP_ONLY_IDS_TAG__", only)
        .replace("__MCP_SENTINEL_TAG__", SENTINEL)
    )


def build_diplomacy_choices_query(other_player_id: int) -> str:
    """Get available dialogue choices for an open session with a specific player."""
    return f"""
local me = Game.GetLocalPlayer()
local sid = DiplomacyManager.FindOpenSessionID(me, {other_player_id})
if sid == nil or sid < 0 then {_bail("ERR:NO_SESSION")} end
print("SESSION|" .. sid)
local ctrl = ContextPtr:LookUpControl("/InGame/DiplomacyActionView")
local isVisible = ctrl and not ctrl:IsHidden() or false
print("VISIBLE|" .. tostring(isVisible))
for row in GameInfo.DiplomacySelections() do
    if string.find(row.Type, "FIRST_MEET") or string.find(row.Type, "GREETING") or string.find(row.Type, "DECLARE_FRIEND") or string.find(row.Type, "DENOUNCE") then
        local text = Locale.Lookup(row.Text)
        print("CHOICE|" .. row.Type .. "|" .. row.Key .. "|" .. text)
    end
end
print("{SENTINEL}")
"""


def build_diplomacy_respond(other_player_id: int, response: str) -> str:
    """Respond to a diplomacy session.

    response is 'POSITIVE', 'NEGATIVE', or 'EXIT'.
    EXIT closes the session directly (last-resort for orphaned sessions).
    POSITIVE/NEGATIVE sends AddResponse only — does NOT call CloseSession.
    The C++ engine handles session lifecycle through its own callbacks.
    Caller must check session state in a SEPARATE call to allow the engine
    time to process the response (same-frame checks see stale state).

    View dismissal is deliberately NOT part of this builder: raw hide
    events (ShowIngameUI/HideLeaderScreen) skip the DiplomacyActionView's
    teardown and unbalance the engine's bulk-hide bookkeeping (live-observed
    frozen UI).  If the session popped the leader screen, the caller
    schedules the delayed DAV-context Close() instead (see
    GameState._cleanup_diplo_screen).
    """
    return f"""
local me = Game.GetLocalPlayer()
local sid = DiplomacyManager.FindOpenSessionID(me, {other_player_id})
if sid == nil or sid < 0 then {_bail("ERR:NO_SESSION")} end
if "{response}" == "EXIT" then
    DiplomacyManager.CloseSession(sid)
    print("OK:SESSION_CLOSED")
    print("{SENTINEL}"); return
end
DiplomacyManager.AddResponse(sid, me, "{response}")
print("OK:RESPONSE_SENT|{response}")
print("{SENTINEL}")
"""


def _diplo_action_validity_lua(acting: str = "me") -> str:
    """Lua snippet: validate ``DIPLOACTION_<action>`` against ``target`` and
    bail with ``ERR:INVALID|<reasons>`` when it fails.

    Expects the locals ``me``, ``target``, ``action`` and ``pDiplo`` to be
    defined in scope.  ``acting`` is the Lua expression for the acting
    player id — the local player by default (``me``), but the accept-time
    recipe passes the *proposer's* id because the proposer's diplomacy
    object owns the action's validity while the target is the local player.
    Shared by :func:`build_send_diplo_action` (pre-check before opening a
    session) and :func:`build_check_diplo_action_validity` (standalone gate
    for mailbox filing).
    """
    return f"""local fullAction = "DIPLOACTION_" .. action
local valid, results = pDiplo:IsDiplomaticActionValid(fullAction, target, true)
if not valid then
    local reasons = "unknown"
    if results and results.FailureReasons then
        local parts = {{}}
        for _, r in ipairs(results.FailureReasons) do
            local s = tostring(r or "")
            if s:find("OBSOLETE_CIVIC") or s:find("ObsoleteCivic") then
                table.insert(parts, "obsolete (Diplomatic Service civic researched — use embassy instead)")
            else
                local loc = Locale.Lookup(s)
                if loc and loc ~= "" then table.insert(parts, loc) else table.insert(parts, s) end
            end
        end
        if #parts > 0 then reasons = table.concat(parts, "; ") end
    end
    if reasons == "unknown" and action == "DIPLOMATIC_DELEGATION" then
        local dipSvcCivic = GameInfo.Civics["CIVIC_DIPLOMATIC_SERVICE"]
        if dipSvcCivic then
            local hasCivic = false
            pcall(function() hasCivic = Players[{acting}]:GetCulture():HasCivic(dipSvcCivic.Index) end)
            if hasCivic then
                reasons = "obsolete (Diplomatic Service civic researched — use embassy instead)"
            end
        end
    end
    {_bail_lua('"ERR:INVALID|" .. reasons')}
end"""


def build_check_diplo_action_validity(
    other_player_id: int,
    action_name: str,
    acting_player_id: int | None = None,
) -> str:
    """Pure validity check for a response-able diplo action (InGame context).

    Prints ``OK|<action>`` when ``IsDiplomaticActionValid`` passes, otherwise
    bails with ``ERR:INVALID|<reasons>``.  Does NOT open a session or change
    any state — used to gate mailbox filing of agent→human proposals so the
    human is never asked to answer a doomed proposal (already friends,
    delegation obsolete after Diplomatic Service, missing capital path, ...).

    ``acting_player_id`` overrides whose diplomacy object is queried (the
    proposer's for the accept-time recipe, which runs while the *target* is
    the local player); it defaults to the local player.
    """
    me_expr = (
        "Game.GetLocalPlayer()"
        if acting_player_id is None
        else str(int(acting_player_id))
    )
    return f"""
local me = {me_expr}
local pDiplo = Players[me]:GetDiplomacy()
local target = {other_player_id}
local action = "{action_name}"
{_diplo_action_validity_lua()}
print("OK|" .. action)
print("{SENTINEL}")
"""


def build_send_diplo_action(other_player_id: int, action_name: str) -> str:
    """Send a proactive diplomatic action — dispatch to the flow template.

    Three flows, three templates (each linear, no in-chunk branching):

    - ``build_send_diplo_proposal.lua`` — the three response-able actions
      (DECLARE_FRIENDSHIP, DIPLOMATIC_DELEGATION, RESIDENT_EMBASSY) toward
      NON-MANAGED (built-in AI) players: validate, then only what the native
      UI's button does — a bare ``RequestSession``
      (DiplomacyActionView.lua ``OnSelectInitialDiplomacyStatement``; the
      UI sends no SendAction and no AddResponse). The engine's AI answers on
      later frames and applies the effect from its own response; the chunk
      prints ``OK:SESSION_OPENED|<sid>|<localPlayer>|<name>`` and stops.
      Python (``GameState._await_diplo_ai_answer``) polls the validity-flip
      oracle and tears the session + leader screen down. The old
      proposer-side 2x AddResponse flow was silently ignored by the engine
      (live-verified — its OK:ACCEPTED print was a false positive; see
      DIPLO_EXECUTION_PLAN.md §1). Managed targets never reach this builder
      (server routing → diplo mailbox, executed target-local at accept
      time).
    - ``build_send_war_declaration.lua`` — DECLARE_*_WAR: CanDeclareWarOn
      check, open + playback, session left open for the leader animation;
      Python schedules the delayed close + dismiss
      (``_cleanup_war_diplomacy`` in game_state).
    - ``build_send_diplo_statement.lua`` — one-way statements (DENOUNCE and
      any pass-through): validate, open, playback, same-chunk close + sweep;
      Python schedules the delayed DAV dismiss (``_cleanup_diplo_screen``).

    Open Borders is NOT supported here — it's a trade deal, not a diplomatic
    action. Use propose_trade with AGREEMENT/OPEN_BORDERS items instead.
    """
    # Map action_name to the correct RequestSession string
    # Game source: DiplomacyActionView.lua line 472 uses "DECLARE_FRIEND"
    is_war = action_name.endswith("_WAR") and action_name.startswith("DECLARE_")
    if action_name in RESPONSEABLE_DIPLO_ACTIONS:
        template = "build_send_diplo_proposal.lua"
    elif is_war:
        template = "build_send_war_declaration.lua"
    else:
        template = "build_send_diplo_statement.lua"
    return (
        load_lua_template(template)
        .replace("__MCP_TARGET_TAG__", str(other_player_id))
        .replace("__MCP_ACTION_TAG__", action_name)
        .replace(
            "__MCP_SESSION_STRING_TAG__",
            DIPLO_SESSION_STRING_MAP.get(action_name, action_name),
        )
        # The war template has no validity slot (it carries its own
        # CanDeclareWarOn checks); the replace is then a no-op.
        .replace(
            "__MCP_VALIDITY_BLOCK_TAG__",
            "" if is_war else _diplo_action_validity_lua(),
        )
        .replace("__MCP_SENTINEL_TAG__", SENTINEL)
    )


# ---------------------------------------------------------------------------
# Accept-time execution recipe (DIPLO_EXECUTION_PLAN.md §3). The individual
# engine steps as Lua builders; the orchestration (round-trips, delays,
# adoption polls) lives in server._execute_diplo_agreement because the engine
# needs real frames between steps. Runs while the TARGET is the local player.
# ---------------------------------------------------------------------------


def build_diplo_open_step(from_player: int, to_player: int, session_str: str) -> str:
    """Recipe steps 2+3 (InGame ctx): bare-close a stale session for this
    pair, then ``RequestSession(from, to, str)``.

    Prints ``OK|OPENED|<sid>`` — the sid is found via
    ``FindOpenSessionID(to, from)`` because the target is the responder —
    or bails with ``ERR:...``.
    """
    return f"""
local from = {from_player}
local to = {to_player}
local stale = DiplomacyManager.FindOpenSessionID(to, from)
if stale and stale >= 0 then
    DiplomacyManager.CloseSession(stale)
    print("MCP_TRACE|diplo_open: closed stale session " .. tostring(stale))
end
local okRS, errRS = pcall(function()
    DiplomacyManager.RequestSession(from, to, "{session_str}")
end)
if not okRS then {_bail_lua('"ERR:REQUEST_FAILED|" .. tostring(errRS)')} end
local sid = DiplomacyManager.FindOpenSessionID(to, from)
if not sid or sid < 0 then {_bail("ERR:NO_SESSION|RequestSession opened no session")} end
print("OK|OPENED|" .. sid)
print("{SENTINEL}")
"""


def build_diplo_prime_step(from_player: int, to_player: int, enum_key: str) -> str:
    """Recipe step 4 (InGame ctx): ``SendAction(from, to, DiplomacyActionTypes.<enum>, {})``.

    The prime applies nothing by itself (live-verified — ``TestAction``
    returns false even for valid actions, and SendAction alone registers no
    effect); it exists so the DiplomacyActionView adopts the session once
    nudged. Prints ``OK|PRIMED|<ret>|sid=<sid>`` or bails with ``ERR:...``.
    """
    return f"""
local from = {from_player}
local to = {to_player}
local sid = DiplomacyManager.FindOpenSessionID(to, from)
if not sid or sid < 0 then {_bail("ERR:NO_SESSION|no open session to prime")} end
local okSA, resSA = pcall(function()
    return DiplomacyManager.SendAction(from, to, DiplomacyActionTypes.{enum_key}, {{}})
end)
if not okSA then {_bail_lua('"ERR:PRIME_FAILED|" .. tostring(resSA)')} end
print("OK|PRIMED|" .. tostring(resSA) .. "|sid=" .. sid)
print("{SENTINEL}")
"""


def build_diplo_response_step(sid: int, to_player: int) -> str:
    """Recipe steps 5+7 (DiplomacyActionView ctx): ``AddResponse(sid, to,
    "POSITIVE")`` from the target.

    The first call is the adoption nudge — it does NOT complete the orphan
    session (live-verified), it triggers the statement delivery the view
    adopts. Once ``ms_ActiveSessionID == sid``, the second call completes
    the proposal. Prints ``OK|RESPONSE_SENT|<sid>`` or
    ``ERR:RESPONSE_FAILED|...``.
    """
    return f"""
local okAR, errAR = pcall(function()
    DiplomacyManager.AddResponse({sid}, {to_player}, "POSITIVE")
end)
if not okAR then {_bail_lua('"ERR:RESPONSE_FAILED|" .. tostring(errAR)')} end
print("OK|RESPONSE_SENT|{sid}")
print("{SENTINEL}")
"""


def build_diplo_adoption_check(sid: int) -> str:
    """Recipe step 6 (DiplomacyActionView ctx): has the view adopted the
    session yet?

    Prints ``ADOPTED|true``/``ADOPTED|false`` by comparing the file-scope
    global ``ms_ActiveSessionID`` to the expected sid. ``ms_Mode`` may stay
    nil even after adoption (observed live) — never gate on it.

    Also prints ``ADOPT_STATE|ms_ActiveSessionID=..|ms_Mode=..`` for the
    caller's log. It is a plain reply line, not an ``MCP_TRACE`` one: the
    check is polled several times a second, and a trace line per poll filled
    the server log. Callers log the last state once per attempt
    (:func:`parse_diplo_adoption`).
    """
    return f"""
print("ADOPTED|" .. tostring(ms_ActiveSessionID == {sid}))
pcall(function()
    print("ADOPT_STATE|ms_ActiveSessionID=" .. tostring(ms_ActiveSessionID)
        .. "|ms_Mode=" .. tostring(ms_Mode))
end)
print("{SENTINEL}")
"""


def parse_diplo_adoption(lines: list[str]) -> tuple[bool, str]:
    """Parse :func:`build_diplo_adoption_check`: ``(adopted, state)``.

    ``state`` is the view's session state as text, for one log line when the
    polling ends ("" when the reply had none).
    """
    adopted = any(line == "ADOPTED|true" for line in lines)
    state = next(
        (
            line[len("ADOPT_STATE|") :].replace("|", " ")
            for line in lines
            if line.startswith("ADOPT_STATE|")
        ),
        "",
    )
    return adopted, state


def build_diplo_effect_check(from_player: int, to_player: int, action_name: str) -> str:
    """Recipe step 8 (InGame ctx, separate round-trip — same-frame reads are
    stale): did the effect register?

    Prints ``VALID|<bool>`` (the step-1 oracle re-read: valid-before +
    invalid-after means applied), ``HAS_DELEGATION|<bool>`` (delegations
    only — ``Players[from]:GetDiplomacy():HasDelegationAt(to)`` is the
    direction the action creates) and ``STATE|<idx>|<idx>`` (diagnostics:
    both diplomatic state indices flip to 1/FRIENDS on friendship).
    """
    return f"""
local from = {from_player}
local to = {to_player}
local action = "{action_name}"
local valid = true
pcall(function()
    valid = Players[from]:GetDiplomacy():IsDiplomaticActionValid(
        "DIPLOACTION_" .. action, to, true)
end)
print("VALID|" .. tostring(valid))
if action == "DIPLOMATIC_DELEGATION" then
    local hasDel = false
    pcall(function()
        hasDel = Players[from]:GetDiplomacy():HasDelegationAt(to)
    end)
    print("HAS_DELEGATION|" .. tostring(hasDel))
end
local sFrom, sTo = -1, -1
pcall(function() sFrom = Players[from]:GetDiplomaticAI():GetDiplomaticStateIndex(to) end)
pcall(function() sTo = Players[to]:GetDiplomaticAI():GetDiplomaticStateIndex(from) end)
print("STATE|" .. sFrom .. "|" .. sTo)
print("{SENTINEL}")
"""


def build_diplo_close_step(from_player: int, to_player: int) -> str:
    """Recipe step 9 teardown (InGame ctx): bare ``CloseSession`` of any open
    session for this pair — no hide events, no responses.

    Closing + firing hide events in the same instant leaves the view with a
    stale ``ms_ActiveSessionID`` that swallows the next session's statement
    event (live-observed); the leader-screen dismiss is a separate, delayed
    round-trip (``handoff.build_dismiss_leader_screen_lua``).
    """
    return f"""
local sid = DiplomacyManager.FindOpenSessionID({to_player}, {from_player})
if sid and sid >= 0 then
    DiplomacyManager.CloseSession(sid)
    print("OK|CLOSED|" .. sid)
else
    print("OK|NO_OPEN_SESSION")
end
print("{SENTINEL}")
"""


def build_war_close_session(other_player_id: int) -> str:
    """Phase 1: close the war diplomacy session (InGame context).

    After this, DiplomacyActionView transitions to OVERVIEW_MODE (intel screen).
    Must wait ~1s for the engine event to process before phase 2 — which is
    now the DAV-context Close() (``handoff.build_dismiss_leader_screen_lua``);
    the old NaturalWonderPopup trick could not release a frozen view.
    """
    sentinel = SENTINEL
    return f"""
local me = Game.GetLocalPlayer()
local target = {other_player_id}
local sid = DiplomacyManager.FindOpenSessionID(me, target)
if sid and sid >= 0 then
    DiplomacyManager.CloseSession(sid)
end
print("OK:SESSION_CLOSED")
print("{sentinel}")
"""


def build_deal_options_query(other_player_id: int) -> str:
    """Show what both sides can trade — resources, gold, favor, agreements (InGame)."""
    return f"""
local me = Game.GetLocalPlayer()
local target = {other_player_id}
local pDiplo = Players[me]:GetDiplomacy()
if not Players[target] or not Players[target]:IsAlive() then {_bail(f"ERR:INVALID_PLAYER|Player {other_player_id} not found")} end
if not pDiplo:HasMet(target) then {_bail(f"ERR:NOT_MET|Have not met player {other_player_id}")} end
local name = Locale.Lookup(PlayerConfigurations[target]:GetCivilizationShortDescription())
print("CIV|" .. target .. "|" .. name:gsub("|","/"))
local ourGold = math.floor(Players[me]:GetTreasury():GetGoldBalance())
local ourGPT = math.floor(Players[me]:GetTreasury():GetGoldYield() - Players[me]:GetTreasury():GetTotalMaintenance())
local ourFavor = 0
pcall(function() ourFavor = math.floor(Players[me]:GetFavor() or 0) end)
local theirGold = math.floor(Players[target]:GetTreasury():GetGoldBalance())
local theirGPT = math.floor(Players[target]:GetTreasury():GetGoldYield() - Players[target]:GetTreasury():GetTotalMaintenance())
local theirFavor = 0
pcall(function() theirFavor = math.floor(Players[target]:GetFavor() or 0) end)
print("ECON|" .. ourGold .. "|" .. ourGPT .. "|" .. ourFavor .. "|" .. theirGold .. "|" .. theirGPT .. "|" .. theirFavor)
for row in GameInfo.Resources() do
    local ourAmt = Players[me]:GetResources():GetResourceAmount(row.Index)
    local theirAmt = Players[target]:GetResources():GetResourceAmount(row.Index)
    if ourAmt > 0 or theirAmt > 0 then
        local rClass = row.ResourceClassType or ""
        local rName = Locale.Lookup(row.Name)
        print("RES|" .. rName:gsub("|","/") .. "|" .. row.ResourceType .. "|" .. rClass .. "|" .. ourAmt .. "|" .. theirAmt)
    end
end
local hasOB = false
pcall(function() hasOB = pDiplo:HasOpenBordersFrom(target) end)
if not hasOB then pcall(function() hasOB = pDiplo:GetVisibilityOn(target) >= 2 end) end
print("OB|" .. (hasOB and "1" or "0"))
local ai = Players[target]:GetDiplomaticAI()
local stateIdx = ai:GetDiplomaticStateIndex(me)
{_lua_alliance_civics()}
local myMissingCivic, theirMissingCivic = mcpAllianceMissingCivics(me, target)
local allianceEligible = (stateIdx == 1 and myMissingCivic == nil and theirMissingCivic == nil)
local currentAlliance = ""
if stateIdx == 0 then
    local ok3, aType = pcall(function() return pDiplo:GetAllianceType(target) end)
    if ok3 and aType and aType >= 0 then
        local aNames = {{"RESEARCH","CULTURAL","ECONOMIC","MILITARY","RELIGIOUS"}}
        currentAlliance = aNames[aType+1] or ""
    end
end
print("ALLIANCE|" .. (allianceEligible and "1" or "0") .. "|" .. currentAlliance)
for _, city in Players[me]:GetCities():Members() do
    local cName = Locale.Lookup(city:GetName()):gsub("|", "/")
    local cid = city:GetID()
    local pop = city:GetPopulation()
    local isCapital = city:IsCapital() and "1" or "0"
    print("CITY|OURS|" .. cid .. "|" .. cName .. "|" .. pop .. "|" .. isCapital)
end
for _, city in Players[target]:GetCities():Members() do
    local cName = Locale.Lookup(city:GetName()):gsub("|", "/")
    local cid = city:GetID()
    local pop = city:GetPopulation()
    local isCapital = city:IsCapital() and "1" or "0"
    print("CITY|THEIRS|" .. cid .. "|" .. cName .. "|" .. pop .. "|" .. isCapital)
end
print("{SENTINEL}")
"""


def parse_deal_options_response(lines: list[str]) -> DealOptions:
    """Parse the deal options query response."""
    opts = DealOptions(other_player_id=0, other_civ_name="")
    for line in lines:
        if line.startswith("CIV|"):
            parts = line.split("|")
            if len(parts) >= 3:
                opts.other_player_id = int(parts[1])
                opts.other_civ_name = parts[2]
        elif line.startswith("ECON|"):
            parts = line.split("|")
            if len(parts) >= 7:
                opts.our_gold = int(parts[1])
                opts.our_gpt = int(parts[2])
                opts.our_favor = int(parts[3])
                opts.their_gold = int(parts[4])
                opts.their_gpt = int(parts[5])
                opts.their_favor = int(parts[6])
        elif line.startswith("RES|"):
            parts = line.split("|")
            if len(parts) >= 6:
                name = parts[1]
                res_type = parts[2]
                res_class = parts[3]
                our_amt = int(parts[4])
                their_amt = int(parts[5])
                is_luxury = "LUXURY" in res_class
                is_strategic = "STRATEGIC" in res_class
                if our_amt > 0:
                    label = f"{name} x{our_amt}" if our_amt > 1 else name
                    if is_luxury:
                        opts.our_luxuries.append(label)
                    elif is_strategic:
                        opts.our_strategics.append(label)
                if their_amt > 0:
                    label = f"{name} x{their_amt}" if their_amt > 1 else name
                    if is_luxury:
                        opts.their_luxuries.append(label)
                    elif is_strategic:
                        opts.their_strategics.append(label)
        elif line.startswith("OB|"):
            opts.has_open_borders = line.split("|")[1] == "1"
        elif line.startswith("ALLIANCE|"):
            parts = line.split("|")
            if len(parts) >= 3:
                opts.alliance_eligible = parts[1] == "1"
                if parts[2]:
                    opts.current_alliance = parts[2]
        elif line.startswith("CITY|"):
            parts = line.split("|")
            if len(parts) >= 6:
                city = TradeableCity(
                    city_id=int(parts[2]),
                    name=parts[3],
                    population=int(parts[4]),
                    is_capital=parts[5] == "1",
                )
                if parts[1] == "OURS":
                    opts.our_cities.append(city)
                else:
                    opts.their_cities.append(city)
    return opts


def build_pending_deals_query() -> str:
    """Scan all met players for incoming trade deal offers (InGame context)."""
    return """
local me = Game.GetLocalPlayer()
local pDiplo = Players[me]:GetDiplomacy()
for i = 0, 62 do
    if i ~= me and Players[i] and Players[i]:IsAlive() and Players[i]:IsMajor() and pDiplo:HasMet(i) then
        local sid = DiplomacyManager.FindOpenSessionID(me, i)
        if sid and sid >= 0 then
        local ok, deal = pcall(function() return DealManager.GetWorkingDeal(DealDirection.INCOMING, me, i) end)
        if ok and deal then
            local count = deal:GetItemCount()
            if count and count > 0 then
                local cfg = PlayerConfigurations[i]
                local civName = Locale.Lookup(cfg:GetCivilizationShortDescription())
                local leaderName = Locale.Lookup(cfg:GetLeaderName())
                print("DEAL|" .. i .. "|" .. civName:gsub("|","/") .. "|" .. leaderName:gsub("|","/"))
                for item in deal:Items() do
                    local fromID = item:GetFromPlayerID()
                    local iType = item:GetType()
                    local subType = item:GetSubType()
                    local amount = item:GetAmount() or 0
                    local duration = item:GetDuration() or 0
                    local valueType = item:GetValueType() or -1
                    local typeName = "UNKNOWN"
                    local itemName = "Unknown"
                    if iType == DealItemTypes.GOLD then
                        typeName = "GOLD"
                        if duration > 0 then itemName = "Gold per turn" else itemName = "Gold (lump sum)" end
                    elseif iType == DealItemTypes.RESOURCES then
                        typeName = "RESOURCE"
                        local res = GameInfo.Resources[valueType]
                        if res then itemName = Locale.Lookup(res.Name) else itemName = "Resource#" .. tostring(valueType) end
                    elseif iType == DealItemTypes.AGREEMENTS then
                        typeName = "AGREEMENT"
                        if subType == DealAgreementTypes.OPEN_BORDERS then itemName = "Open Borders"
                        elseif subType == DealAgreementTypes.JOINT_WAR then
                            -- ValueType = target player ID (native convention,
                            -- see _lua_deal_item) — resolve it to the civ name.
                            local tName = ""
                            if valueType and valueType >= 0 and Players[valueType] then
                                tName = Locale.Lookup(PlayerConfigurations[valueType]:GetCivilizationShortDescription())
                            end
                            if tName == "" then tName = "Player " .. tostring(valueType) end
                            itemName = "Joint War vs " .. tName
                        elseif subType == DealAgreementTypes.ALLIANCE then
                            local aNames = {"Research","Cultural","Economic","Military","Religious"}
                            itemName = (valueType >= 0 and valueType < 5 and aNames[valueType+1] or "Unknown") .. " Alliance"
                        else itemName = "" end
                    elseif iType == DealItemTypes.FAVOR then
                        typeName = "FAVOR"
                        itemName = "Diplomatic Favor"
                    elseif iType == DealItemTypes.CITIES then
                        typeName = "CITY"
                        itemName = "City"
                    elseif iType == DealItemTypes.GREATWORK then
                        typeName = "GREAT_WORK"
                        itemName = "Great Work"
                    end
                    if itemName ~= "" and itemName ~= "Unknown" then
                        local fromTag = "THEM"
                        if fromID == me then fromTag = "US" end
                        print("ITEM|" .. i .. "|" .. fromTag .. "|" .. typeName .. "|" .. itemName:gsub("|","/") .. "|" .. amount .. "|" .. duration)
                    end
                end
            end
        end
        end
    end
end
print("{SENTINEL}")
""".replace("{SENTINEL}", SENTINEL)


def build_respond_to_deal(other_player_id: int, accept: bool) -> str:
    """Accept or reject a pending trade deal (InGame context)."""
    action = "DealProposalAction.ACCEPTED" if accept else "DealProposalAction.REJECTED"
    verb = "ACCEPTED" if accept else "REJECTED"
    return f"""
local me = Game.GetLocalPlayer()
local target = {other_player_id}
local sid = DiplomacyManager.FindOpenSessionID(me, target)
if not sid or sid < 0 then {_bail(f"ERR:NO_DEAL|No active deal session with player {other_player_id}")} end
DealManager.SendWorkingDeal({action}, me, target)
{_lua_close_diplo_session()}
local name = Locale.Lookup(PlayerConfigurations[target]:GetCivilizationShortDescription())
print("OK:DEAL_{verb}|" .. name)
print("{SENTINEL}")
"""


def _lua_deal_item(from_var: str, item: dict) -> str:
    """Generate Lua snippet to add one item to the working deal.

    from_var: Lua variable name for the player ID (e.g. "me" or "target").
    item: dict with keys type, amount, and optionally name, duration.
    """
    t = item["type"].upper()
    amount = item.get("amount", 0)
    duration = item.get("duration", 0)

    if t == "GOLD":
        return (
            f"do local gi = deal:AddItemOfType(DealItemTypes.GOLD, {from_var}) "
            f"if gi then gi:SetAmount({amount}) gi:SetDuration({duration}) end end"
        )
    elif t == "RESOURCE":
        res_name = lua_quote(item["name"])
        return (
            f"if GameInfo.Resources[{res_name}] then "
            + lua_resource_deal_item(
                from_var,
                f"GameInfo.Resources[{res_name}].Index",
                item["amount"],
                item["duration"],
            )
            + "end"
        )
    elif t == "FAVOR":
        return (
            f"do local fi = deal:AddItemOfType(DealItemTypes.FAVOR, {from_var}) "
            f"if fi then fi:SetAmount({amount}) end end"
        )
    elif t == "AGREEMENT":
        subtype = item["subtype"]  # "OPEN_BORDERS", "JOINT_WAR", "ALLIANCE"
        # Every agreement takes its duration from the engine's list of
        # possible deal items, read before the item is added — the native
        # flow (DiplomacyDealView.lua PopulateAvailableAgreements ->
        # OnClickAvailableAgreement). mcpAgreementDuration comes from
        # lua_agreement_duration_helper(); me/target are the deal's parties.
        head = (
            f"do local dur = mcpAgreementDuration(deal, {from_var}, me, target, "
            f"DealAgreementTypes.{subtype}) "
            f"local ai = deal:AddItemOfType(DealItemTypes.AGREEMENTS, {from_var}) "
            f"if ai then ai:SetSubType(DealAgreementTypes.{subtype}) "
            f"if dur then ai:SetDuration(dur) end "
        )
        if subtype == "JOINT_WAR":
            # Native flow (DiplomacyDealView.lua OnSelectAgreementOption):
            # ValueType = the TARGET PLAYER ID of the war, plus a WarType
            # parameter (GameInfo.Wars row, display naming). Without the
            # ValueType the deal is a joint war against nobody.  Key is
            # "value_type" (the mailbox/filing convention); "value" kept as a
            # legacy fallback.
            target = item.get("value_type", item.get("value", 0))
            return (
                f"{head}"
                f"ai:SetValueType({target}) "
                f'local warRow = GameInfo.Wars["JOINT_WAR"] '
                f'if warRow then pcall(function() ai:SetParameterValue("WarType", warRow.Index) end) end '
                f"end end"
            )
        if subtype == "ALLIANCE":
            # ValueType = the alliance type index (GameInfo.Alliances row),
            # same as build_form_alliance. Without it the deal defaults to
            # index 0 (Research) regardless of the requested type.
            a_type = item.get("alliance_type", "")
            return (
                f"{head}"
                f'local aRow = GameInfo.Alliances["ALLIANCE_{a_type}"] '
                f"if aRow then pcall(function() ai:SetValueType(aRow.Index) end) end "
                f"end end"
            )
        return f"{head}end end"
    elif t == "CITY":
        city_id = item["city_id"]
        return (
            f"do local ci = deal:AddItemOfType(DealItemTypes.CITIES, {from_var}) "
            f"if ci then ci:SetValueType({city_id}) end end"
        )
    else:
        return f"-- unsupported deal item type: {t}"


def build_propose_trade(
    other_player_id: int,
    offer_items: list[dict],
    request_items: list[dict],
) -> str:
    """Build a trade deal proposal and send it (InGame context).

    offer_items: items we give to them (from us).
    request_items: items we want from them.
    Each item dict: {type: GOLD|RESOURCE|FAVOR|AGREEMENT|CITY, amount: int, name: str, duration: int, subtype: str, city_id: int}
    """
    precheck = (
        f'if not pDiplo:HasMet(target) then {_bail("ERR:NOT_MET|Have not met player " + str(other_player_id))} end '
        f'if pDiplo:IsAtWarWith(target) then {_bail("ERR:AT_WAR|Cannot trade while at war")} end'
    )
    return _build_propose_deal(
        other_player_id, precheck, _trade_items_lua(offer_items, request_items)
    )


def _trade_items_lua(offer_items: list[dict], request_items: list[dict]) -> str:
    """Lua adding the trade items of a proposal to ``deal``: ``offer_items``
    from us (``me``), ``request_items`` from ``target``."""
    return " ".join(
        [_lua_deal_item("me", item) for item in offer_items]
        + [_lua_deal_item("target", item) for item in request_items]
    )


def _build_propose_deal(other_player_id: int, precheck: str, items_lua: str) -> str:
    """Lua (InGame) sending a deal to an AI-answered player, step 1 of 2
    (propose_deal.lua): prints ``ERR:`` lines when nothing was sent, else
    ``DEAL_SENT``. The session stays open: follow with
    :func:`build_deal_answer_query` until it has the answer.

    ``precheck`` bails with ``ERR:`` lines when the proposal is not allowed;
    ``items_lua`` adds the items to ``deal``.
    """
    # The engine would refuse an invalid deal without a word; tell the agent.
    invalid_gate = lua_deal_validity_gate(
        "DealManager.ClearWorkingDeal(DealDirection.OUTGOING, me, target) "
        'print("ERR:INVALID_DEAL|The game would not accept this deal: " '
        '.. table.concat(problems, "; "))'
    )
    return (
        load_lua_template("propose_deal.lua")
        .replace("__MCP_AGREEMENT_DURATION_HELPER__", lua_agreement_duration_helper())
        .replace("__MCP_DEAL_VALIDITY_HELPER__", lua_deal_validity_helper())
        .replace("__MCP_TARGET__", str(int(other_player_id)))
        .replace("__MCP_PRECHECK__", precheck)
        .replace("__MCP_ITEMS__", items_lua)
        .replace("__MCP_VALIDITY_GATE__", invalid_gate)
        .replace("__MCP_CLOSE_SESSION__", _lua_close_diplo_session())
        .replace("__MCP_SENTINEL_TAG__", SENTINEL)
    )


def build_deal_answer_query(other_player_id: int, final: bool) -> str:
    """Lua (InGame), step 2 of a deal proposal (deal_answer.lua): read the
    AI's answer recorded since :func:`_build_propose_deal`, enact the deal if
    the AI agreed, and close the session. Prints ``DEAL_WAITING`` (and leaves
    the session open) while no answer has come, unless ``final``. Read the
    output with :func:`format_deal_answer`.
    """
    return (
        load_lua_template("deal_answer.lua")
        .replace("__MCP_DEAL_VALIDITY_HELPER__", lua_deal_validity_helper())
        .replace("__MCP_TARGET__", str(int(other_player_id)))
        .replace("__MCP_FINAL__", "true" if final else "false")
        .replace("__MCP_CLOSE_SESSION__", _lua_close_diplo_session())
        .replace("__MCP_SENTINEL_TAG__", SENTINEL)
    )


@dataclass(frozen=True)
class DealCommand:
    """The command a deal proposal was made with, for reporting the AI's
    counter-offer as the same command with its terms."""

    action: str = "propose_trade"  # or propose_peace, form_alliance
    what: str = "trade"  # how the result names the proposal
    params: tuple[tuple[str, str], ...] = ()  # fixed params, e.g. alliance_type
    # The agreement the command itself adds (MAKE_PEACE, ALLIANCE): part of
    # every reply, so not a trade item of the counter-offer.
    own_agreement: str = ""


TRADE_COMMAND = DealCommand()


def _counter_offer_command(
    command: DealCommand,
    target: int,
    items: list[tuple[str, int, str, str, int, int, int]],
    me: int,
) -> tuple[dict, list[str]]:
    """The command that proposes ``items`` (the AI's reply), and the texts of
    the items it cannot express.

    ``items`` are ``(text, giver, item_type, name, value, amount, duration)``.
    """
    params: dict = {"other_player_id": target, **dict(command.params)}
    resources: dict[str, list[str]] = {"offer": [], "request": []}
    left_out: list[str] = []
    for text, giver, item_type, name, value, amount, duration in items:
        side = "offer" if giver == me else "request"
        if item_type == "AGREEMENTS" and name == command.own_agreement:
            continue
        if item_type == "GOLD":
            key = f"{side}_gold_per_turn" if duration > 0 else f"{side}_gold"
            params[key] = params.get(key, 0) + amount
        elif item_type == "RESOURCES" and name:
            resources[side].append(name if duration > 0 else f"{name}:{amount}")
        elif item_type == "FAVOR":
            params[f"{side}_favor"] = params.get(f"{side}_favor", 0) + amount
        elif item_type == "AGREEMENTS" and name == "OPEN_BORDERS":
            params[f"{side}_open_borders"] = True
        elif item_type == "AGREEMENTS" and name == "JOINT_WAR":
            params["joint_war_target"] = value
        else:
            left_out.append(text)
    for side, names in resources.items():
        if names:
            params[f"{side}_resources"] = ",".join(names)
    return {"action": command.action, "params": params}, left_out


def format_deal_answer(lines: list[str], command: DealCommand) -> str:
    """The agent's result for a deal proposal: the output of the
    :func:`_build_propose_deal` script when it sent nothing (``ERR:`` lines),
    else of the final :func:`build_deal_answer_query`.

    An answer other than ACCEPTED (or ADJUSTED to our own terms) leaves
    nothing traded; a counter-offer is reported with the command that
    proposes its terms.
    """
    import json

    what = command.what
    answer = civ = ""
    me = target = -1
    items: list[tuple[str, int, str, str, int, int, int]] = []
    for line in lines:
        if line.startswith("ERR:"):
            return f"Error: {line[4:]}"
        parts = line.split("|")
        if parts[0] == "DEAL_ANSWER" and len(parts) >= 5:
            answer, civ = parts[1], "|".join(parts[4:])
            me, target = int(float(parts[2])), int(float(parts[3]))
        elif parts[0] == "DEAL_ITEM" and len(parts) >= 8:
            items.append(
                (
                    "|".join(parts[7:]),
                    int(float(parts[1])),
                    parts[2],
                    parts[3],
                    int(float(parts[4])),
                    int(float(parts[5])),
                    int(float(parts[6])),
                )
            )
    if not answer:
        log.warning("Deal proposal gave no answer line: %s", lines)
        return "Error: the proposal gave no result: " + " ".join(lines)

    def terms(prefix: str) -> str:
        give = [t for t, giver, *_ in items if giver == me]
        get = [t for t, giver, *_ in items if giver != me]
        return (
            f"\n  {prefix} give: {', '.join(give) or 'nothing'}"
            f"\n  {civ} gives: {', '.join(get) or 'nothing'}"
        )

    # AGREED: the AI answered ADJUSTED with our own terms (deal_answer.lua).
    if answer in ("ACCEPTED", "AGREED"):
        return f"ACCEPTED|{civ} accepted the {what}.{terms('You')}"
    if answer == "ADJUSTED":
        result = (
            f"COUNTER_OFFER|{civ} did not accept the {what} as proposed and "
            f"counter-offered. Nothing was traded.{terms('You would')}"
        )
        counter, left_out = _counter_offer_command(command, target, items, me)
        result += "\nTo accept these terms, propose them: " + json.dumps(counter)
        if left_out:
            result += (
                f"\n{command.action} cannot include: " + ", ".join(left_out) + "."
            )
        return result
    if answer == "NONE":
        log.warning("No answer to a deal proposal was caught: %s", lines)
        return (
            f"NO_ANSWER|{civ} gave no answer the server could read. Nothing "
            "was accepted."
        )
    return f"REJECTED|{civ} rejected the {what} ({answer})."

def _eligibility_guard_lua(other_player_id: int, kind: str) -> str:
    """Lua guard that bails with ``ERR:...`` if a peace/alliance proposal is invalid.

    Assumes ``me``, ``target`` and ``pDiplo`` are already declared in scope.
    Single source of truth for the conditions also embedded in
    :func:`build_propose_peace` and :func:`build_form_alliance`, so the
    mailbox routing check (``build_check_proposal_eligibility``) and the
    engine-path builders can never drift apart.
    """
    if kind == "MAKE_PEACE":
        return (
            f'if not pDiplo:IsAtWarWith(target) then {_bail("ERR:NOT_AT_WAR|Not at war with player " + str(other_player_id))} end '
            "local canPeace = pDiplo:CanMakePeaceWith(target) "
            f'if not canPeace then {_bail("ERR:CANNOT_MAKE_PEACE|10-turn war cooldown or other restriction")} end'
        )
    # ALLIANCE
    return (
        f'if not Players[target] or not Players[target]:IsAlive() then {_bail("ERR:INVALID_PLAYER|Player not found")} end '
        f'if not pDiplo:HasMet(target) then {_bail("ERR:NOT_MET|Have not met this civilization")} end '
        f'if pDiplo:IsAtWarWith(target) then {_bail("ERR:AT_WAR|Cannot ally while at war")} end '
        "local ai = Players[target]:GetDiplomaticAI() "
        "local stateIdx = ai:GetDiplomaticStateIndex(me) "
        f'if stateIdx == 0 then {_bail("ERR:ALREADY_ALLIED|Already in an alliance")} end '
        f'if stateIdx ~= 1 then {_bail("ERR:NOT_FRIENDS|Must be declared friends first")} end '
        f"{_lua_alliance_civics()} "
        "local myMissing, theirMissing = mcpAllianceMissingCivics(me, target) "
        f'if myMissing then {_bail_lua(chr(34) + "ERR:NO_CIVIC|You need the " + chr(34) + " .. myMissing .. " + chr(34) + " civic for alliances" + chr(34))} end '
        f'if theirMissing then {_bail_lua(chr(34) + "ERR:TARGET_NO_CIVIC|Player " + str(other_player_id) + " does not have the " + chr(34) + " .. theirMissing .. " + chr(34) + " civic needed for alliances" + chr(34))} end'
    )


def _lua_alliance_civics() -> str:
    """Lua defining ``mcpAllianceMissingCivics(me, target)``: the names of
    the civics each side lacks for an alliance (nil when it has them), as
    the game data names them (DiplomaticActions.xml, DIPLOACTION_ALLIANCE
    Initiator/TargetPrereqCivic: Civil Service for both)."""
    return (
        "local function mcpAllianceMissingCivics(me, target) "
        '  local action = GameInfo.DiplomaticActions["DIPLOACTION_ALLIANCE"] '
        '  if action == nil then return "DIPLOACTION_ALLIANCE data", nil end '
        "  local function lacks(pid, civicType) "
        "    if civicType == nil then return nil end "
        "    local civic = GameInfo.Civics[civicType] "
        "    if civic == nil or not Players[pid]:GetCulture():HasCivic(civic.Index) then "
        "      return civic and Locale.Lookup(civic.Name) or civicType end "
        "    return nil "
        "  end "
        "  return lacks(me, action.InitiatorPrereqCivic), lacks(target, action.TargetPrereqCivic) "
        "end"
    )


def build_check_proposal_eligibility(other_player_id: int, kind: str) -> str:
    """Pure eligibility check for a peace/alliance proposal (InGame context).

    Prints ``OK|<kind>`` if the proposal is allowed, otherwise bails with
    ``ERR:REASON|...``.  Does NOT open a session or touch any working deal —
    used to gate mailbox routing of ``propose_peace``/``form_alliance`` to
    managed civs before converting them into ``propose_trade`` filings.

    ``kind`` is ``"MAKE_PEACE"`` or ``"ALLIANCE"``.
    """
    kind = kind.upper()
    return f"""
local me = Game.GetLocalPlayer()
local target = {other_player_id}
local pDiplo = Players[me]:GetDiplomacy()
{_eligibility_guard_lua(other_player_id, kind)}
print("OK|{kind}")
print("{SENTINEL}")
"""


def build_form_alliance(
    other_player_id: int,
    alliance_type: str,
    offer_items: list[dict],
    request_items: list[dict],
) -> str:
    """Propose an alliance with an AI civ, with trade items as in
    :func:`build_propose_trade` (InGame context, step 1 of 2).

    alliance_type: MILITARY, RESEARCH, CULTURAL, ECONOMIC, RELIGIOUS
    """
    item = {
        "type": "AGREEMENT",
        "subtype": "ALLIANCE",
        "alliance_type": alliance_type.upper(),
    }
    return _build_propose_deal(
        other_player_id,
        _eligibility_guard_lua(other_player_id, "ALLIANCE"),
        _lua_deal_item("me", item) + " " + _trade_items_lua(offer_items, request_items),
    )


def alliance_command(alliance_type: str) -> DealCommand:
    """The :class:`DealCommand` of a form_alliance proposal."""
    alliance_type = alliance_type.upper()
    return DealCommand(
        action="form_alliance",
        what=f"{alliance_type} alliance",
        params=(("alliance_type", alliance_type),),
        own_agreement="ALLIANCE",
    )


PEACE_COMMAND = DealCommand(
    action="propose_peace", what="peace", own_agreement="MAKE_PEACE"
)


def build_alliance_check(other_player_id: int) -> str:
    """Lua (InGame): whether we are allied with the player: prints
    ``ALLIANCE_FORMED|<AllianceType>`` or ``ALLIANCE_NOT_FORMED|diplomatic
    state <n>``. An alliance enacted with a deal shows on a later frame (live
    T126: the same-frame read gave state 1, declared friends), so this runs
    on its own round trip."""
    return (
        "local me = Game.GetLocalPlayer() "
        f"local target = {int(other_player_id)} "
        "local postState = Players[target]:GetDiplomaticAI():GetDiplomaticStateIndex(me) "
        "if postState == 0 then "
        "  local ok, aType = pcall(function() return Players[me]:GetDiplomacy():GetAllianceType(target) end) "
        "  local row = ok and aType and GameInfo.Alliances[aType] "
        '  print("ALLIANCE_FORMED|" .. (row and row.AllianceType or tostring(aType))) '
        "else "
        '  print("ALLIANCE_NOT_FORMED|diplomatic state " .. tostring(postState)) '
        "end "
        f'print("{SENTINEL}")'
    )


def build_propose_peace(
    other_player_id: int, offer_items: list[dict], request_items: list[dict]
) -> str:
    """Propose peace to an AI civ we are at war with, with trade items as in
    :func:`build_propose_trade` (InGame context, step 1 of 2).

    As the native screen makes peace (DiplomacyActionView.lua,
    CHOICE_MAKE_PEACE): a MAKE_DEAL deal holding a locked MAKE_PEACE
    agreement from us; ``Validate()`` puts peace on both sides.
    """
    peace_item = (
        "do local pi = deal:AddItemOfType(DealItemTypes.AGREEMENTS, me) "
        "if pi then pi:SetSubType(DealAgreementTypes.MAKE_PEACE) pi:SetLocked(true) end "
        "deal:Validate() end "
    )
    return _build_propose_deal(
        other_player_id,
        _eligibility_guard_lua(other_player_id, "MAKE_PEACE"),
        peace_item + _trade_items_lua(offer_items, request_items),
    )


def build_check_war_state(other_player_id: int) -> str:
    """Check if we're still at war with a player (InGame context)."""
    return f"""
local me = Game.GetLocalPlayer()
local atWar = Players[me]:GetDiplomacy():IsAtWarWith({other_player_id})
print(atWar and "AT_WAR" or "AT_PEACE")
print("{SENTINEL}")
"""


def parse_own_abilities_response(lines: list[str]) -> OwnAbilities:
    """Parse the local player's abilities from build_own_abilities_query."""
    own = OwnAbilities()
    for line in lines:
        if line.startswith("CIV|"):
            parts = line.split("|")
            if len(parts) >= 3:
                own.civ_name = parts[1]
                own.leader_name = parts[2]
        elif line.startswith("TRAIT|"):
            parts = line.split("|")
            if len(parts) >= 4:
                own.traits.append(
                    TraitInfo(
                        kind=parts[1],
                        name=parts[2],
                        description=parts[3],
                    )
                )
        elif line.startswith("UNIQUE|"):
            parts = line.split("|")
            if len(parts) >= 3:
                own.uniques.append(
                    UniqueInfo(
                        category=parts[1],
                        name=parts[2],
                        description=parts[3] if len(parts) > 3 else "",
                    )
                )
    return own


def parse_diplomacy_sessions(lines: list[str]) -> list[DiplomacySession]:
    """Parse open diplomacy session output (``SESSION|pid|civ|leader``)."""
    sessions = []
    for line in lines:
        if line == "NONE":
            break
        if line.startswith("SESSION|"):
            parts = line.split("|")
            if len(parts) >= 4:
                sessions.append(
                    DiplomacySession(
                        other_player_id=int(parts[1]),
                        other_civ_name=parts[2],
                        other_leader_name=parts[3],
                    )
                )
    return sessions


def parse_pending_deals_response(lines: list[str]) -> list[PendingDeal]:
    """Parse DEAL| and ITEM| lines from build_pending_deals_query."""
    deals: dict[int, PendingDeal] = {}
    for line in lines:
        if line.startswith("DEAL|"):
            parts = line.split("|")
            if len(parts) >= 4:
                pid = int(parts[1])
                deals[pid] = PendingDeal(
                    other_player_id=pid,
                    other_player_name=parts[2],
                    other_leader_name=parts[3],
                )
        elif line.startswith("ITEM|"):
            parts = line.split("|")
            if len(parts) >= 7:
                pid = int(parts[1])
                if pid not in deals:
                    continue
                is_from_us = parts[2] == "US"
                item = DealItem(
                    from_player_id=-1 if is_from_us else pid,
                    from_player_name="Us"
                    if is_from_us
                    else deals[pid].other_player_name,
                    item_type=parts[3],
                    name=parts[4],
                    amount=int(parts[5]),
                    duration=int(parts[6]),
                    is_from_us=is_from_us,
                )
                if is_from_us:
                    deals[pid].items_from_us.append(item)
                else:
                    deals[pid].items_from_them.append(item)
    return list(deals.values())
