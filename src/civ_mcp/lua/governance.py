"""Governance domain — Lua builders and parsers."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from civ_mcp.lua._helpers import (
    SENTINEL,
    _bail,
    _int,
    _lua_get_city,
    load_lua_template,
    lua_quote,
)
from civ_mcp.lua.models import (
    CityStateInfo,
    DedicationChoice,
    DedicationStatus,
    EnvoyStatus,
)

log = logging.getLogger(__name__)


def build_policies_query(slots_only: bool = False) -> str:
    """Government & policy status as ready-to-show text (InGame context).

    The template (policies.lua) prints the final text directly: current
    government, policy unlock cost, slots with their cards, every unlocked
    government (slot layout + bonuses) and every unlocked policy card. That
    is the Policies section of get_full_game_state. With ``slots_only`` it
    stops after the slots — the short report appended to a change_government
    result.
    """
    return (
        load_lua_template("policies.lua")
        .replace("__MCP_SLOTS_ONLY__", "true" if slots_only else "false")
        .replace("__MCP_SENTINEL_TAG__", SENTINEL)
    )


def build_set_policies(assignments: dict[int, str]) -> str:
    """Set policy cards in government slots (InGame context).

    assignments maps slot_index -> policy_type string and must cover every
    slot of the current government: a government is only valid with all
    slots filled, so all slots are cleared and refilled in one atomic
    RequestPolicyChanges batch. Partial assignments are refused by the Lua
    (ERR:MISSING_SLOT); slot indices and types for the current government
    come from the Policies section (policies.lua).

    The template (set_policies.lua) holds all the Lua — structural checks,
    per-slot pre-checks (CanSlotPolicy OR currently-active-in-any-slot: the
    engine's CanSlotPolicy rejects any active policy, but this batch clears
    every slot, so moving an already-slotted card is legal), and the
    commit. This builder only normalizes input and injects the
    {slot, PolicyType} pairs.
    """
    try:
        slot_map = {int(k): str(v).upper() for k, v in assignments.items()}
    except (TypeError, ValueError):
        raise ValueError("slot indices must be integers") from None
    if any(k < 0 for k in slot_map):
        raise ValueError("slot indices must be >= 0")

    # A policy fills one slot only; the any-slot rescue in the template
    # would let a duplicate slip through to a silent engine no-op, so
    # reject up front.
    values = list(slot_map.values())
    dupes = sorted({v for v in values if values.count(v) > 1})
    if dupes:
        raise ValueError(f"each policy fills one slot only: {', '.join(dupes)}")

    pairs = ", ".join(f"{{{k}, {lua_quote(v)}}}" for k, v in sorted(slot_map.items()))
    return (
        load_lua_template("set_policies.lua")
        .replace("__MCP_ASSIGNMENTS__", pairs)
        .replace("__MCP_SENTINEL_TAG__", SENTINEL)
    )


def build_governors_query(include_unappointed: bool = False) -> str:
    """Governor status as ready-to-show text (InGame context).

    The template (governors.lua) prints the final text directly: governor
    points, every appointed governor with its full promotion tree (each
    promotion tagged OWNED / AVAILABLE / LOCKED with its prerequisites), and
    optionally the governors not yet appointed. ``include_unappointed`` is
    False for the Governors section of get_full_game_state and True for the
    get_available_governors tool.
    """
    return (
        load_lua_template("governors.lua")
        .replace("__MCP_INCLUDE_UNAPPOINTED__", "true" if include_unappointed else "false")
        .replace("__MCP_SENTINEL_TAG__", SENTINEL)
    )


def build_appoint_governor(governor_type: str) -> str:
    """Appoint a new governor (InGame context)."""
    return f"""
local me = Game.GetLocalPlayer()
local pGovs = Players[me]:GetGovernors()
if not pGovs:CanAppoint() then {_bail("ERR:CANNOT_APPOINT|No governor points available")} end
local gov = GameInfo.Governors["{governor_type}"]
if gov == nil then {_bail(f"ERR:GOVERNOR_NOT_FOUND|{governor_type}")} end
if PlayerOperations.APPOINT_GOVERNOR == nil then {_bail("ERR:API_MISSING|PlayerOperations.APPOINT_GOVERNOR is nil")} end
if PlayerOperations.PARAM_GOVERNOR_TYPE == nil then {_bail("ERR:API_MISSING|PlayerOperations.PARAM_GOVERNOR_TYPE is nil")} end
local prePts = pGovs:GetGovernorPointsSpent()
local params = {{}}
params[PlayerOperations.PARAM_GOVERNOR_TYPE] = gov.Index
UI.RequestPlayerOperation(me, PlayerOperations.APPOINT_GOVERNOR, params)
local postPts = pGovs:GetGovernorPointsSpent()
if postPts > prePts then
    print("OK:APPOINTED|" .. Locale.Lookup(gov.Name) .. " (" .. Locale.Lookup(gov.Title) .. ")")
else
    print("OK:APPOINT_REQUESTED|" .. Locale.Lookup(gov.Name) .. " — check the Governors section of the game state")
end
print("{SENTINEL}")
"""


def build_assign_governor(governor_type: str, city_id: int) -> str:
    """Assign a governor to a city (InGame context)."""
    return f"""
{_lua_get_city(city_id)}
local gov = GameInfo.Governors["{governor_type}"]
if gov == nil then {_bail(f"ERR:GOVERNOR_NOT_FOUND|{governor_type}")} end
if PlayerOperations.ASSIGN_GOVERNOR == nil then {_bail("ERR:API_MISSING|PlayerOperations.ASSIGN_GOVERNOR is nil")} end
local params = {{}}
params[PlayerOperations.PARAM_GOVERNOR_TYPE] = gov.Index
params[PlayerOperations.PARAM_CITY_DEST] = pCity:GetID()
params[PlayerOperations.PARAM_PLAYER_ONE] = me
UI.RequestPlayerOperation(me, PlayerOperations.ASSIGN_GOVERNOR, params)
print("OK:ASSIGNED|" .. Locale.Lookup(gov.Name) .. " to " .. Locale.Lookup(pCity:GetName()))
print("{SENTINEL}")
"""


def build_promote_governor(governor_type: str, promotion_type: str) -> str:
    """Promote a governor with a new ability (InGame context).

    Uses PROMOTE_GOVERNOR operation (NOT APPOINT_GOVERNOR).
    Both governor and promotion use .Index (NOT .Hash).
    Source: GovernorDetailsPanel.lua — SetVoid1(m_GovernorIndex), SetVoid2(kPromotion.Index)
    """
    return f"""
local me = Game.GetLocalPlayer()
local pGovs = Players[me]:GetGovernors()
local gov = GameInfo.Governors["{governor_type}"]
if gov == nil then {_bail(f"ERR:GOVERNOR_NOT_FOUND|{governor_type}")} end
if not pGovs:HasGovernor(gov.Hash) then {_bail(f"ERR:NOT_APPOINTED|{governor_type} not appointed")} end
local promo = GameInfo.GovernorPromotions["{promotion_type}"]
if promo == nil then {_bail(f"ERR:PROMOTION_NOT_FOUND|{promotion_type}")} end
local g = pGovs:GetGovernor(gov.Hash)
-- Check HasPromotion BEFORE CanPromoteGovernor so the agent gets
-- a specific "already earned" error instead of a generic "can't promote"
if g:HasPromotion(promo.Index) then {_bail(f"ERR:ALREADY_PROMOTED|{promotion_type} already earned")} end
local pts = pGovs:GetGovernorPoints() - pGovs:GetGovernorPointsSpent()
if pts <= 0 then {_bail("ERR:CANNOT_PROMOTE|No governor points available (0 remaining)")} end
if not pGovs:CanPromoteGovernor(gov.Hash) then {_bail("ERR:CANNOT_PROMOTE|Governor has no available promotions")} end
-- Check prerequisites (OR-based: need at least one satisfied)
local prereqs = {{}}
for row in GameInfo.GovernorPromotionPrereqs() do
    if row.GovernorPromotionType == "{promotion_type}" then
        table.insert(prereqs, row.PrereqGovernorPromotion)
    end
end
if #prereqs > 0 then
    local anyMet = false
    local names = {{}}
    for _, reqType in ipairs(prereqs) do
        local reqRow = GameInfo.GovernorPromotions[reqType]
        if reqRow and g:HasPromotion(reqRow.Index) then anyMet = true; break end
        if reqRow then table.insert(names, Locale.Lookup(reqRow.Name)) end
    end
    if not anyMet then print("ERR:PREREQ_NOT_MET|{promotion_type} requires one of: " .. table.concat(names, ", ")); print("{SENTINEL}"); return end
end
local params = {{}}
params[PlayerOperations.PARAM_GOVERNOR_TYPE] = gov.Index
params[PlayerOperations.PARAM_GOVERNOR_PROMOTION_TYPE] = promo.Index
UI.RequestPlayerOperation(me, PlayerOperations.PROMOTE_GOVERNOR, params)
print("OK:PROMOTED|" .. Locale.Lookup(gov.Name) .. " with " .. Locale.Lookup(promo.Name))
print("{SENTINEL}")
"""


def build_city_states_query() -> str:
    """List known city-states with envoy info (InGame context)."""
    return """
local me = Game.GetLocalPlayer()
local pInfluence = Players[me]:GetInfluence()
local pDiplo = Players[me]:GetDiplomacy()
print("TOKENS|" .. pInfluence:GetTokensToGive())
local csTypeMap = {}
csTypeMap["LEADER_MINOR_CIV_SCIENTIFIC"] = "Scientific"
csTypeMap["LEADER_MINOR_CIV_CULTURAL"] = "Cultural"
csTypeMap["LEADER_MINOR_CIV_MILITARISTIC"] = "Militaristic"
csTypeMap["LEADER_MINOR_CIV_RELIGIOUS"] = "Religious"
csTypeMap["LEADER_MINOR_CIV_TRADE"] = "Trade"
csTypeMap["LEADER_MINOR_CIV_INDUSTRIAL"] = "Industrial"
for i = 0, 61 do
    if Players[i] and Players[i]:IsAlive() and Players[i]:IsMajor() == false and Players[i]:IsBarbarian() == false and pDiplo:HasMet(i) then
        local cfg = PlayerConfigurations[i]
        local name = Locale.Lookup(cfg:GetPlayerName())
        local leaderType = cfg:GetLeaderTypeName() or ""
        local csType = "Unknown"
        local leader = GameInfo.Leaders[leaderType]
        if leader and leader.InheritFrom then
            csType = csTypeMap[leader.InheritFrom] or leader.InheritFrom
        end
        local csInfluence = Players[i]:GetInfluence()
        local envoys = csInfluence:GetTokensReceived(me)
        local suzID = csInfluence:GetSuzerain() or -1
        local suzName = "None"
        if suzID >= 0 and suzID ~= 63 then
            local sCfg = PlayerConfigurations[suzID]
            if sCfg then suzName = Locale.Lookup(sCfg:GetCivilizationShortDescription()) end
        end
        local canSend = pInfluence:CanGiveTokensToPlayer(i) and "1" or "0"
        -- War and levy state, as the game's CityStates.lua reads them.
        -- levyLeft is the turns left on a running levy, -1 when none runs.
        local atWar, canLevy, levyCost, levyLeft = "0", "0", -1, -1
        local okLevy, errLevy = pcall(function()
            atWar = pDiplo:IsAtWarWith(i) and "1" or "0"
            canLevy = pInfluence:CanLevyMilitary(i) and "1" or "0"
            levyCost = pInfluence:GetLevyMilitaryCost(i)
            local counter = csInfluence:GetLevyTurnCounter()
            if counter ~= nil and counter >= 0 then
                levyLeft = csInfluence:GetLevyTurnLimit() - counter
            end
        end)
        if not okLevy then print("WARN|levy lookup failed for player " .. i .. ": " .. tostring(errLevy):gsub("|", "/")) end
        -- The unique bonus its suzerain gets, as the game's CityStates.lua
        -- (GetSuzerainBonusText) reads it: the Description of every trait
        -- of the city-state's leader. Markup and line breaks are removed.
        local suzBonus = ""
        local okBonus, errBonus = pcall(function()
            local texts = {}
            for lt in GameInfo.LeaderTraits() do
                if lt.LeaderType == leaderType then
                    local trait = GameInfo.Traits[lt.TraitType]
                    if trait and trait.Description ~= nil then
                        local t = Locale.Lookup(trait.Description)
                        -- The game's texts spell the icon tag both [ICON_x] and [Icon_x].
                        t = t:gsub("%[NEWLINE%]", " "):gsub("%[[Ii][Cc][Oo][Nn]_[%w_]+%]%s*", ""):gsub("%[COLOR[^%]]*%]", ""):gsub("%[ENDCOLOR%]", ""):gsub("|", "/"):gsub("%s+", " ")
                        if t ~= "" then texts[#texts + 1] = t end
                    end
                end
            end
            suzBonus = table.concat(texts, " ")
        end)
        if not okBonus then print("WARN|suzerain bonus lookup failed for player " .. i .. ": " .. tostring(errBonus):gsub("|", "/")) end
        -- Envoys of the other major civs, as the game's CityStates.lua
        -- collects them (GetTokensReceived for every alive major). A civ we
        -- have not met is listed without its name, like the game's "Unknown".
        -- Emitted as "name:count;name:count", most envoys first.
        local others = ""
        local okOthers, errOthers = pcall(function()
            local rows = {}
            for _, pid in ipairs(PlayerManager.GetAliveMajorIDs()) do
                if pid ~= me then
                    local n = csInfluence:GetTokensReceived(pid)
                    if n and n > 0 then
                        local who = "an unmet civ"
                        if pDiplo:HasMet(pid) then
                            who = Locale.Lookup(PlayerConfigurations[pid]:GetCivilizationShortDescription()):gsub("[|:;]", "/")
                        end
                        rows[#rows + 1] = {who = who, n = n}
                    end
                end
            end
            table.sort(rows, function(a, b) return a.n > b.n end)
            local parts = {}
            for _, r in ipairs(rows) do parts[#parts + 1] = r.who .. ":" .. r.n end
            others = table.concat(parts, ";")
        end)
        if not okOthers then
            others = "?"
            print("WARN|other civs' envoys lookup failed for player " .. i .. ": " .. tostring(errOthers):gsub("|", "/"))
        end
        print("CS|" .. i .. "|" .. name:gsub("|","/") .. "|" .. csType .. "|" .. envoys .. "|" .. suzID .. "|" .. suzName:gsub("|","/") .. "|" .. canSend .. "|" .. atWar .. "|" .. canLevy .. "|" .. levyCost .. "|" .. levyLeft .. "|" .. suzBonus .. "|" .. others)
    end
end
print("{SENTINEL}")
""".replace("{SENTINEL}", SENTINEL)


CITY_STATE_OPS = ("KIND", "LEVY", "WAR", "PEACE")


def build_city_state_op(player_id: int, op: str) -> str:
    """InGame context: one city-state operation, or a player classification.

    ``op`` is ``KIND`` (is this player a major civ, a city-state or neither),
    ``LEVY`` (levy its military), ``WAR`` (declare war) or ``PEACE`` (make
    peace). City-states take plain player operations, not diplomacy
    sessions; see ``city_state_op.lua`` for the operations and the output
    lines. The request's effect is confirmed with
    :func:`build_city_state_status` on a later round-trip.
    """
    if op not in CITY_STATE_OPS:
        raise ValueError(f"Unknown city-state op: {op!r}")
    return (
        load_lua_template("city_state_op.lua")
        .replace("__MCP_PLAYER_ID__", str(int(player_id)))
        .replace("__MCP_OP__", op)
        .replace("__MCP_SENTINEL_TAG__", SENTINEL)
    )


def build_city_state_status(player_id: int) -> str:
    """InGame context: war state, levy state and levied units for one
    city-state (``city_state_status.lua``)."""
    return (
        load_lua_template("city_state_status.lua")
        .replace("__MCP_PLAYER_ID__", str(int(player_id)))
        .replace("__MCP_SENTINEL_TAG__", SENTINEL)
    )


@dataclass
class CityStateState:
    """Parsed output of :func:`build_city_state_status`."""

    at_war: bool = False
    levy_counter: int = -1  # -1 = no levy running
    levy_limit: int = 0
    gold: int = 0
    # (unit id, unit type, x, y) of our units levied from the city-state
    levied_units: list[tuple[int, str, int, int]] = field(default_factory=list)
    error: str = ""
    seen: bool = False  # a CSSTATE line was parsed


def parse_city_state_status(lines: list[str]) -> CityStateState:
    state = CityStateState()
    for line in lines:
        parts = line.split("|")
        try:
            if line.startswith("CSSTATE|") and len(parts) >= 5:
                state.at_war = parts[1] == "1"
                state.levy_counter = int(float(parts[2]))
                state.levy_limit = int(float(parts[3]))
                state.gold = int(float(parts[4]))
                state.seen = True
            elif line.startswith("LEVIED|") and len(parts) >= 5:
                state.levied_units.append(
                    (int(parts[1]), parts[2], int(parts[3]), int(parts[4]))
                )
            elif line.startswith("ERR:"):
                state.error = line[4:]
        except ValueError:
            log.warning("parse_city_state_status: malformed line: %s", line)
    return state


def build_send_envoy(city_state_player_id: int) -> str:
    """Send an envoy to a city-state (InGame context)."""
    return f"""
local me = Game.GetLocalPlayer()
local pInfluence = Players[me]:GetInfluence()
if pInfluence:GetTokensToGive() <= 0 then {_bail("ERR:NO_ENVOYS|No envoy tokens available")} end
if not pInfluence:CanGiveTokensToPlayer({city_state_player_id}) then
    {_bail(f"ERR:CANNOT_SEND|Cannot send envoy to player {city_state_player_id}")}
end
local params = {{}}
params[PlayerOperations.PARAM_PLAYER_ONE] = {city_state_player_id}
params[PlayerOperations.PARAM_FLAGS] = 0
UI.RequestPlayerOperation(me, PlayerOperations.GIVE_INFLUENCE_TOKEN, params)
local cfg = PlayerConfigurations[{city_state_player_id}]
local name = cfg and Locale.Lookup(cfg:GetPlayerName()) or "Unknown"
print("OK:ENVOY_SENT|" .. name)
print("{SENTINEL}")
"""

def build_dedications_query() -> str:
    """Read current era age, available dedications, and active ones."""
    return """
local me = Game.GetLocalPlayer()
local pEras = Game.GetEras()
local age = "Normal"
if pEras:HasHeroicGoldenAge(me) then age = "Heroic"
elseif pEras:HasGoldenAge(me) then age = "Golden"
elseif pEras:HasDarkAge(me) then age = "Dark" end
local era = pEras:GetCurrentEra()
local darkT = pEras:GetPlayerDarkAgeThreshold(me) or 0
local goldT = pEras:GetPlayerGoldenAgeThreshold(me) or 0
local allowed = pEras:GetPlayerNumAllowedCommemorations(me)
local score = pEras:GetPlayerCurrentScore(me)
print("STATUS|" .. age .. "|" .. era .. "|" .. score .. "|" .. darkT .. "|" .. goldT .. "|" .. allowed)
-- Active commemorations
local active = pEras:GetPlayerActiveCommemorations(me)
if active then
    for _, a in ipairs(active) do
        local row = GameInfo.CommemorationTypes[a]
        if row then print("ACTIVE|" .. row.CommemorationType) end
    end
end
-- Available choices
local choices = pEras:GetPlayerCommemorateChoices(me)
if choices then
    for _, idx in ipairs(choices) do
        local row = GameInfo.CommemorationTypes[idx]
        if row then
            local norm = row.NormalAgeBonusDescription and Locale.Lookup(row.NormalAgeBonusDescription) or ""
            local gold = row.GoldenAgeBonusDescription and Locale.Lookup(row.GoldenAgeBonusDescription) or ""
            local dark = row.DarkAgeBonusDescription and Locale.Lookup(row.DarkAgeBonusDescription) or ""
            print("CHOICE|" .. idx .. "|" .. row.CommemorationType .. "|" .. norm .. "|" .. gold .. "|" .. dark)
        end
    end
end
print("{SENTINEL}")
""".replace("{SENTINEL}", SENTINEL)


def build_choose_dedication(dedication_index: int) -> str:
    """Select a dedication/commemoration by its index."""
    return f"""
local me = Game.GetLocalPlayer()
local pEras = Game.GetEras()
local allowed = pEras:GetPlayerNumAllowedCommemorations(me)
if allowed <= 0 then {_bail("ERR:NO_DEDICATION_NEEDED|No dedication selection required (already chosen or not available)")} end
local row = GameInfo.CommemorationTypes[{dedication_index}]
if not row then {_bail(f"ERR:INVALID_INDEX|Dedication index {dedication_index} not found")} end
local params = {{}}
params[PlayerOperations.PARAM_COMMEMORATION_TYPE] = {dedication_index}
UI.RequestPlayerOperation(me, PlayerOperations.COMMEMORATE, params)
print("OK:DEDICATION_CHOSEN|" .. row.CommemorationType)
print("{SENTINEL}")
"""


def build_change_government(gov_type: str) -> str:
    """Switch government type (InGame context)."""
    return f"""
local me = Game.GetLocalPlayer()
local pCulture = Players[me]:GetCulture()
local row = GameInfo.Governments["{gov_type}"]
if row == nil then {_bail(f"ERR:GOV_NOT_FOUND|{gov_type}")} end
if not pCulture:IsGovernmentUnlocked(row.Index) then {_bail(f"ERR:GOV_LOCKED|{gov_type} is not unlocked")} end
if row.Index == pCulture:GetCurrentGovernment() then {_bail(f"ERR:ALREADY_CURRENT|{gov_type} is already your government")} end
pCulture:SetGovernmentChangeConsidered(true)
pCulture:RequestChangeGovernment(row.Index)
print("OK:GOVERNMENT_CHANGED|{gov_type}|" .. Locale.Lookup(row.Name))
print("{SENTINEL}")
"""


def _parse_other_envoys(raw: str) -> list[tuple[str, int]] | None:
    """Parse ``"name:count;name:count"`` (other civs' envoys at a
    city-state). Returns None when the query could not read them ("?")."""
    if raw == "?":
        return None
    result: list[tuple[str, int]] = []
    for entry in raw.split(";"):
        name, sep, count = entry.rpartition(":")
        if not sep:
            continue
        try:
            result.append((name, _int(count)))
        except ValueError:
            log.warning("city-states query: malformed envoy entry %r", entry)
    return result


def parse_city_states_response(lines: list[str]) -> EnvoyStatus:
    """Parse TOKENS| and CS| lines from build_city_states_query."""
    tokens = 0
    city_states: list[CityStateInfo] = []

    for line in lines:
        if line.startswith("TOKENS|"):
            tokens = int(line.split("|")[1])
        elif line.startswith("CS|"):
            parts = line.split("|")
            if len(parts) >= 8:
                city_states.append(
                    CityStateInfo(
                        player_id=int(parts[1]),
                        name=parts[2],
                        city_state_type=parts[3],
                        envoys_sent=int(parts[4]),
                        suzerain_id=int(parts[5]),
                        suzerain_name=parts[6],
                        can_send_envoy=parts[7] == "1",
                        at_war=len(parts) > 8 and parts[8] == "1",
                        can_levy=len(parts) > 9 and parts[9] == "1",
                        levy_cost=_int(parts[10]) if len(parts) > 10 else -1,
                        levy_turns_left=_int(parts[11]) if len(parts) > 11 else -1,
                        suzerain_bonus=parts[12] if len(parts) > 12 else "",
                        other_envoys=(
                            _parse_other_envoys(parts[13])
                            if len(parts) > 13
                            else None
                        ),
                    )
                )
        elif line.startswith("WARN|"):
            log.warning("city-states query: %s", line[5:])

    return EnvoyStatus(tokens_available=tokens, city_states=city_states)


def parse_dedications_response(lines: list[str]) -> DedicationStatus:
    """Parse STATUS|, ACTIVE|, and CHOICE| lines from build_dedications_query."""
    age_type = "Normal"
    era = 0
    era_score = 0
    dark_threshold = 0
    golden_threshold = 0
    selections_allowed = 0
    active: list[str] = []
    choices: list[DedicationChoice] = []

    for line in lines:
        if line.startswith("STATUS|"):
            parts = line.split("|")
            if len(parts) >= 7:
                age_type = parts[1]
                era = int(parts[2])
                era_score = int(parts[3])
                dark_threshold = int(parts[4])
                golden_threshold = int(parts[5])
                selections_allowed = int(parts[6])
        elif line.startswith("ACTIVE|"):
            active.append(line.split("|", 1)[1])
        elif line.startswith("CHOICE|"):
            parts = line.split("|", 5)
            if len(parts) >= 6:
                choices.append(
                    DedicationChoice(
                        index=int(parts[1]),
                        name=parts[2],
                        normal_desc=parts[3],
                        golden_desc=parts[4],
                        dark_desc=parts[5],
                    )
                )

    return DedicationStatus(
        age_type=age_type,
        era=era,
        era_score=era_score,
        dark_threshold=dark_threshold,
        golden_threshold=golden_threshold,
        selections_allowed=selections_allowed,
        active=active,
        choices=choices,
    )
