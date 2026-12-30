"""Diplomacy domain — Lua builders and parsers."""

from __future__ import annotations

import logging
from dataclasses import dataclass

from civ_mcp.deal_mailbox import SerializedDealItem
from civ_mcp.lua._helpers import (
    SENTINEL,
    _bail,
    _bail_lua,
    _lua_close_diplo_session,
    drop_trace_lines,
    load_lua_template,
    lua_game_text,
    lua_quote,
)
from civ_mcp.lua.models import (
    DealItem,
    DiplomacySession,
    OwnAbilities,
    PendingDeal,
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
# accept a deal (mcpDealProblems in deal_helpers.lua); the rest of the line is
# the reason.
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


def lua_deal_helpers() -> str:
    """Lua defining the shared deal helpers (deal_helpers.lua):
    ``mcpEnumName``, ``mcpItemText``, ``mcpDealItemValue``,
    ``mcpDealItemText``, ``mcpDealSignature`` and ``mcpDealProblems``. Put this at the top of any
    script that builds, checks, answers or lists deals."""
    return load_lua_template("deal_helpers.lua")


def lua_deal_validity_gate(clear_lua: str, party_a: str, party_b: str) -> str:
    """Lua snippet, after a working deal's items are added: when the engine
    would not accept ``deal``, print ``DEAL_INVALID_PREFIX`` + the reason,
    run ``clear_lua`` (clear the working deal), print the sentinel and stop
    the script, so the deal is never sent. ``party_a``/``party_b`` are the
    Lua variables of the deal's two players."""
    return (
        f"do local problems = mcpDealProblems(deal, {party_a}, {party_b}) "
        "if problems then "
        f'print("{DEAL_INVALID_PREFIX}" .. table.concat(problems, "; ")) '
        f"{clear_lua} "
        f'print("{SENTINEL}") return end end '
    )


def lua_add_deal_item(item: SerializedDealItem, from_var: str, to_var: str) -> str:
    """Lua snippet adding one deal item to ``deal``, as the native trade
    screen does (DiplomacyDealView.lua, OnClickAvailable*). The single item
    builder for every deal path: agent proposals to AI civs, and mailbox
    deals shown to the human or executed for an agent.

    ``from_var``/``to_var`` are the Lua expressions of the giving and the
    receiving player. Items an agent named carry the values the engine's
    possible-items entry gave (:func:`build_trade_items_check`); items the
    human built carry the values read off the engine (deal_shim.lua).

    Agreement ``subtype`` has two encodings (see :class:`SerializedDealItem`):
    agent-built items carry the enum *name* (``DealAgreementTypes.<name>``);
    human-built items the enum's integer value. Alliance items need
    ``SetValueType`` with the alliance type, or the engine drops them: agent
    items carry the type name, human items the type's hash as ``value_type``.
    """
    t = item.item_type.upper()
    amount = int(item.amount)
    duration = int(item.duration)
    value = item.value_type
    has_value = value is not None
    if not has_value and t in ("CITY", "GREAT_WORK", "CAPTIVE"):
        log.error("%s deal item without a value left out of the deal: %s", t, item)
        return f"-- {t} item without a value\n"

    if t == "GOLD":
        return (
            f"do local gi = deal:AddItemOfType(DealItemTypes.GOLD, {from_var}) "
            f"if gi then gi:SetAmount({amount}) gi:SetDuration({duration}) end end "
        )
    if t == "RESOURCE":
        if has_value:
            vt = str(int(value))
        elif item.name:
            q = lua_quote(item.name)
            vt = f"(GameInfo.Resources[{q}] and GameInfo.Resources[{q}].Index or -1)"
        else:
            vt = "-1"
        return (
            f"do local ri = deal:AddItemOfType(DealItemTypes.RESOURCES, {from_var}) "
            f"if ri then ri:SetValueType({vt}) "
            f"ri:SetAmount({amount}) ri:SetDuration({duration}) end end "
        )
    if t == "FAVOR":
        return (
            f"do local fi = deal:AddItemOfType(DealItemTypes.FAVOR, {from_var}) "
            f"if fi then fi:SetAmount({amount}) end end "
        )
    if t == "CITY":
        # OnClickAvailableCity: the 5-argument form, then subtype and value.
        sub = int(item.subtype)
        return (
            f"do local ci = deal:AddItemOfType(DealItemTypes.CITIES, {from_var}, "
            f"{to_var}, {sub}, {int(value)}) "
            f"if ci then ci:SetSubType({sub}) ci:SetValueType({int(value)}) end end "
        )
    if t == "GREAT_WORK":
        # OnClickAvailableGreatWork: subtype = the great work's type
        # (entry.ForTypeDescriptionID), value = its index.
        return (
            f"do local gw = deal:AddItemOfType(DealItemTypes.GREATWORK, {from_var}) "
            f"if gw then gw:SetSubType({int(item.subtype)}) "
            f"gw:SetValueType({int(value)}) end end "
        )
    if t == "CAPTIVE":
        # OnClickAvailableBasic: value only.
        return (
            f"do local cp = deal:AddItemOfType(DealItemTypes.CAPTIVE, {from_var}) "
            f"if cp then cp:SetValueType({int(value)}) end end "
        )
    if t == "AGREEMENT":
        sub = item.subtype
        sub_expr = f"DealAgreementTypes.{sub}" if isinstance(sub, str) and sub else str(sub)
        # Duration: read from the engine's list of possible deal items before
        # the item is added, as the native screen does (OnClickAvailableAgreement).
        # The item's own duration (engine-reported) is only a fallback.
        dur_expr = f"mcpAgreementDuration(deal, {from_var}, {from_var}, {to_var}, {sub_expr})"
        if duration > 0:
            dur_expr += f" or {duration}"
        parts = [f"ai:SetSubType({sub_expr})", "if dur then ai:SetDuration(dur) end"]
        if item.alliance_type:
            parts.append(
                f'local r = GameInfo.Alliances["ALLIANCE_{item.alliance_type.upper()}"] '
                "if r then ai:SetValueType(r.Index) end"
            )
        elif has_value:
            # OnSelectAgreementOption: the option's value (alliance type,
            # war target, research tech), plus the WarType parameter of a
            # war agreement.
            parts.append(f"ai:SetValueType({int(value)})")
            if item.war_type is not None and item.war_type != -1:
                parts.append(
                    f'pcall(function() ai:SetParameterValue("WarType", {int(item.war_type)}) end)'
                )
            else:
                parts.append(
                    f"if {sub_expr} == DealAgreementTypes.JOINT_WAR then "
                    'pcall(function() local w = GameInfo.Wars["JOINT_WAR"] '
                    'if w then ai:SetParameterValue("WarType", w.Index) end end) end'
                )
        return (
            f"do local dur = {dur_expr} "
            f"local ai = deal:AddItemOfType(DealItemTypes.AGREEMENTS, {from_var}) "
            f"if ai then {' '.join(parts)} end end "
        )
    log.error("Deal item of unsupported type %r left out of the deal", t)
    return f"-- unsupported deal item type: {t}\n"


def build_trade_items_check(refs: list[dict]) -> str:
    """Lua resolving the items an agent named for a deal against the
    engine's possible deal items (trade_items_check.lua, InGame context).

    Each ref is ``{"kind", "from", "to", ...}`` with ``name`` (RESOURCE),
    ``owner`` and ``id`` (CITY), ``id`` (GREATWORK, CAPTIVE), or ``sub`` and
    ``value`` or ``tech`` (AGREEMENT). Output: one ``REF|<index>|...`` line
    per ref, then the sentinel.
    """

    def field(key: str, value) -> str:
        if isinstance(value, str):
            return f"{key}={lua_quote(value)}"
        return f"{key}={int(value)}"

    entries = []
    for i, ref in enumerate(refs):
        fields = [f"i={i}"] + [field(k, v) for k, v in ref.items()]
        entries.append("{" + ", ".join(fields) + "}")
    return (
        load_lua_template("trade_items_check.lua")
        .replace("__MCP_DEAL_HELPERS__", lua_deal_helpers())
        .replace("__MCP_REFS__", "{" + ", ".join(entries) + "}")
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


# Lua snippet that builds a ``traitUniques`` map: traitType -> list of
# "CATEGORY|name|description" strings for the unique units/buildings/
# districts/improvements granted by that trait. Used by the own-abilities
# query (diplomacy.lua, the per-rival uniques consumer, builds its own
# record-shaped copy inline). ``_loc`` is the nil-safe localized lookup of
# the shared game text helpers.
_LUA_BUILD_TRAIT_UNIQUES = lua_game_text() + """
local _loc = mcpLocText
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
        .replace("__LUA_GAME_TEXT__", lua_game_text())
        .replace("__MCP_MANAGED_IDS_TAG__", lua_set(managed_ids))
        .replace("__MCP_ONLY_IDS_TAG__", only)
        .replace("__MCP_SENTINEL_TAG__", SENTINEL)
    )


def build_gossip_query() -> str:
    """Gossip about the other civs from the previous turn (InGame context).

    The template (gossip.lua) prints the Gossip section of
    get_full_game_state as finished text. Its ``MCP_TRACE|`` lines are
    removed by :func:`gossip_text`.
    """
    return (
        load_lua_template("gossip.lua")
        .replace("__LUA_GAME_TEXT__", lua_game_text())
        .replace("__MCP_SENTINEL_TAG__", SENTINEL)
    )


def gossip_text(lines: list[str]) -> str:
    """Log the query's ``MCP_TRACE|`` lines and return the rest as text."""
    return "\n".join(drop_trace_lines(lines, "gossip query"))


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


def build_trade_options_query(other_player_id: int) -> str:
    """Lua (InGame) listing what each side can put into a deal with the
    player: the engine's possible deal items (trade_options.lua). Read the
    output with :func:`format_trade_options`."""
    return (
        load_lua_template("trade_options.lua")
        .replace("__MCP_DEAL_HELPERS__", lua_deal_helpers())
        .replace("__MCP_TARGET__", str(int(other_player_id)))
        .replace("__MCP_SENTINEL_TAG__", SENTINEL)
    )


# How an agent puts each agreement into a deal command: {side} is offer or
# request. None means the agreement has its own command.
_AGREEMENT_PARAMS: dict[str, str | None] = {
    "OPEN_BORDERS": "{side}_open_borders: true",
    "JOINT_WAR": "joint_war_target: <player ID>",
    "THIRD_PARTY_WAR": "{side}_third_party_war: <player ID>",
    "RESEARCH_AGREEMENT": "research_agreement_tech: <TECH type>",
    "MAKE_PEACE": None,
    "ALLIANCE": None,
}
_AGREEMENT_COMMANDS = {"MAKE_PEACE": "propose_peace", "ALLIANCE": "form_alliance"}


def format_trade_options(lines: list[str], other_player_id: int) -> str:
    """The agent's text for :func:`build_trade_options_query`: per side, each
    tradeable item with the deal param that puts it into a deal."""
    civ = f"P{other_player_id}"
    at_war = False
    errors: list[str] = []
    by_side: dict[str, list[str]] = {"offer": [], "request": []}
    options: dict[tuple[str, str], list[str]] = {}
    cede_occupied = False
    for line in lines:
        if line.startswith("ERR:"):
            if line.startswith(("ERR:INVALID_PLAYER", "ERR:NOT_MET", "ERR:NOT_MAJOR")):
                return f"Error: {line[4:]}"
            log.warning("Trade options: %s", line)
            errors.append(line[4:])
            continue
        parts = line.split("|")
        if parts[0] == "CIV" and len(parts) >= 3:
            civ = f"{parts[1]} (P{other_player_id})"
            at_war = parts[2] == "1"
        elif parts[0] == "OPT" and len(parts) >= 4 and parts[1] in by_side:
            side, kind, f = parts[1], parts[2], parts[3:]
            out = by_side[side]
            if kind == "GOLD":
                if int(float(f[1])) > 0:
                    out.append(f"Gold per turn: up to {f[0]} ({side}_gold_per_turn)")
                else:
                    out.append(f"Gold: up to {f[0]} ({side}_gold)")
            elif kind == "FAVOR":
                out.append(f"Diplomatic favor: up to {f[0]} ({side}_favor)")
            elif kind == "RESOURCE":
                res, lump, max_amount, valid = f[0], f[1] == "1", f[2], f[3] == "1"
                ref = f"{res}:<1-{max_amount}>" if lump else res
                note = "strategic, one-off amount" if lump else f"luxury, {MULTI_TURN_DEAL_DURATION} turns"
                if not valid:
                    note += "; the receiver has no room for it now"
                out.append(f"{ref} ({note}) ({side}_resources)")
            elif kind == "AGREEMENT":
                name, duration, usable = f[0], f[1], f[2] == "1"
                if name in _AGREEMENT_PARAMS and _AGREEMENT_PARAMS[name] is None:
                    how = f"use {_AGREEMENT_COMMANDS[name]}"
                else:
                    how = (_AGREEMENT_PARAMS.get(name) or "not supported by the tools").format(side=side)
                dur = f", {duration} turns" if duration not in ("", "0") else ""
                note = "" if usable else " — not possible now"
                out.append(f"{name}{dur} ({how}){note}")
                options[(side, name)] = []
            elif kind == "AGREEMENT_OPTION":
                options.setdefault((side, f[0]), []).append(f"{f[1]} ({f[2]})")
            elif kind == "CITY":
                owner, city_id, usable, text = f[0], f[1], f[2] == "1", "|".join(f[3:])
                cede_occupied = cede_occupied or "formally ceded" in text
                note = "" if usable else " — not possible now"
                out.append(f"[{owner}, {city_id}] {text} ({side}_cities){note}")
            elif kind in ("GREATWORK", "CAPTIVE"):
                ident, usable, text = f[0], f[1] == "1", "|".join(f[2:])
                key = "great_works" if kind == "GREATWORK" else "captives"
                note = "" if usable else " — not possible now"
                out.append(f"{ident}: {text} ({side}_{key}){note}")

    for (side, name), opts in options.items():
        if opts:
            for i, line in enumerate(by_side[side]):
                if line.startswith(name):
                    by_side[side][i] = line + "; options: " + ", ".join(opts)

    out = [f"Trade options with {civ}:"]
    if at_war:
        out.append(
            "At war: only a peace deal is possible (propose_peace, with the items "
            "below as trade items)."
        )
    if cede_occupied:
        out.append(
            "A city one side holds that the other side owned before (occupied) "
            "is formally ceded in a peace deal by default; to get it back "
            "instead, request its return item."
        )
    for side, title in (
        ("offer", "You can give (offer_* params)"),
        ("request", f"{civ} can give you (request_* params)"),
    ):
        out.append(f"{title}:")
        if by_side[side]:
            out.extend(f"  {line}" for line in by_side[side])
        else:
            out.append("  nothing")
    if errors:
        out.append("Could not read: " + "; ".join(errors))
    return "\n".join(out)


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


def build_propose_trade(
    other_player_id: int,
    offer_items: list[dict],
    request_items: list[dict],
) -> str:
    """Build a trade deal proposal and send it (InGame context, step 1 of 2).

    offer_items: items we give to them (from us).
    request_items: items we want from them.
    Each item is a dict built by ``server._parse_trade_params`` (see
    :meth:`SerializedDealItem.from_params`).
    """
    precheck = (
        f'if not pDiplo:HasMet(target) then {_bail("ERR:NOT_MET|Have not met player " + str(other_player_id))} end '
        f'if not Players[target]:IsMajor() then {_bail("ERR:NOT_MAJOR|P" + str(other_player_id) + " is not a major civilization: only major civilizations trade")} end '
        f'if pDiplo:IsAtWarWith(target) then {_bail("ERR:AT_WAR|Cannot trade while at war")} end'
    )
    return _build_propose_deal(
        other_player_id, precheck, _trade_items_lua(offer_items, request_items)
    )


def _trade_items_lua(offer_items: list[dict], request_items: list[dict]) -> str:
    """Lua adding the trade items of a proposal to ``deal``: ``offer_items``
    from us (``me``), ``request_items`` from ``target``."""
    return " ".join(
        [
            lua_add_deal_item(SerializedDealItem.from_params(item, -1), "me", "target")
            for item in offer_items
        ]
        + [
            lua_add_deal_item(SerializedDealItem.from_params(item, -1), "target", "me")
            for item in request_items
        ]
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
        '.. table.concat(problems, "; "))',
        "me",
        "target",
    )
    return (
        load_lua_template("propose_deal.lua")
        .replace("__MCP_AGREEMENT_DURATION_HELPER__", lua_agreement_duration_helper())
        .replace("__MCP_DEAL_HELPERS__", lua_deal_helpers())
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
        .replace("__MCP_DEAL_HELPERS__", lua_deal_helpers())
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


@dataclass(frozen=True)
class ReplyItem:
    """One ``DEAL_ITEM`` line of deal_answer.lua: an item of the AI's reply."""

    text: str
    giver: int
    item_type: str  # DealItemTypes name: GOLD, RESOURCES, CITIES, ...
    name: str  # resource type or agreement type
    value: int
    amount: int
    duration: int
    extra: str  # city owner (CITIES) or tech type (RESEARCH_AGREEMENT)


def _counter_offer_command(
    command: DealCommand, target: int, items: list[ReplyItem], me: int
) -> tuple[dict, list[str]]:
    """The command that proposes ``items`` (the AI's reply), and the texts of
    the items it cannot express. The params are those of
    ``server._parse_trade_params``."""
    params: dict = {"other_player_id": target, **dict(command.params)}
    lists: dict[str, list] = {}
    left_out: list[str] = []

    def add(key: str, value) -> None:
        lists.setdefault(key, []).append(value)

    for it in items:
        side = "offer" if it.giver == me else "request"
        if it.item_type == "AGREEMENTS" and it.name == command.own_agreement:
            continue
        if it.item_type == "GOLD":
            key = f"{side}_gold_per_turn" if it.duration > 0 else f"{side}_gold"
            params[key] = params.get(key, 0) + it.amount
        elif it.item_type == "RESOURCES" and it.name:
            add(f"{side}_resources", it.name if it.duration > 0 else f"{it.name}:{it.amount}")
        elif it.item_type == "FAVOR":
            params[f"{side}_favor"] = params.get(f"{side}_favor", 0) + it.amount
        elif it.item_type == "CITIES" and it.extra:
            add(f"{side}_cities", [int(it.extra), it.value])
        elif it.item_type == "GREATWORK":
            add(f"{side}_great_works", it.value)
        elif it.item_type == "CAPTIVE":
            add(f"{side}_captives", it.value)
        elif it.item_type == "AGREEMENTS" and it.name == "OPEN_BORDERS":
            params[f"{side}_open_borders"] = True
        elif it.item_type == "AGREEMENTS" and it.name == "JOINT_WAR":
            params["joint_war_target"] = it.value
        elif it.item_type == "AGREEMENTS" and it.name == "THIRD_PARTY_WAR":
            params[f"{side}_third_party_war"] = it.value
        elif it.item_type == "AGREEMENTS" and it.name == "RESEARCH_AGREEMENT" and it.extra:
            params["research_agreement_tech"] = it.extra
        else:
            left_out.append(it.text)
    for key, values in lists.items():
        if key.endswith("_resources"):
            params[key] = ",".join(values)
        elif key.endswith("_cities"):
            # Both sides' copies of a mutual item come back once per side.
            params[key] = [list(v) for v in dict.fromkeys(tuple(v) for v in values)]
        else:
            params[key] = list(dict.fromkeys(values))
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
    items: list[ReplyItem] = []
    for line in lines:
        if line.startswith("ERR:"):
            return f"Error: {line[4:]}"
        parts = line.split("|")
        if parts[0] == "DEAL_ANSWER" and len(parts) >= 5:
            answer, civ = parts[1], "|".join(parts[4:])
            me, target = int(float(parts[2])), int(float(parts[3]))
        elif parts[0] == "DEAL_ITEM" and len(parts) >= 9:
            items.append(
                ReplyItem(
                    text="|".join(parts[8:]),
                    giver=int(float(parts[1])),
                    item_type=parts[2],
                    name=parts[3],
                    value=int(float(parts[4])),
                    amount=int(float(parts[5])),
                    duration=int(float(parts[6])),
                    extra=parts[7],
                )
            )
    if not answer:
        log.warning("Deal proposal gave no answer line: %s", lines)
        return "Error: the proposal gave no result: " + " ".join(lines)

    def terms(prefix: str) -> str:
        give = [it.text for it in items if it.giver == me]
        get = [it.text for it in items if it.giver != me]
        return (
            f"\n  {prefix} give: {', '.join(give) or 'nothing'}"
            f"\n  {civ} gives: {', '.join(get) or 'nothing'}"
        )

    # AGREED: the AI answered ADJUSTED with our own terms (deal_answer.lua).
    if answer in ("ACCEPTED", "AGREED"):
        return f"ACCEPTED|{civ} accepted the {what}.{terms('You')}"
    if answer == "ADJUSTED" and len(items) > 0:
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
        lua_add_deal_item(SerializedDealItem.from_params(item, -1), "me", "target")
        + _trade_items_lua(offer_items, request_items),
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
