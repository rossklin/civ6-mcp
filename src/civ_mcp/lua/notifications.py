"""Notifications domain — Lua builders and parsers."""

from __future__ import annotations

import logging

from civ_mcp.lua._helpers import SENTINEL, load_lua_template
from civ_mcp.game_text import clean_game_text
from civ_mcp.lua.models import GameNotification

log = logging.getLogger(__name__)


def build_end_turn_blocking_query() -> str:
    """Check for ALL EndTurnBlocking notifications (InGame context).

    Iterates every notification and emits a BLOCKING| line for each unique
    blocking type found.  This lets the caller see everything that needs
    resolving in a single round-trip instead of peeling one blocker at a time.
    """
    return """
local me = Game.GetLocalPlayer()
local list = NotificationManager.GetList(me)
local seen = {}
local found = 0
if list then
    for _, nid in ipairs(list) do
        local entry = NotificationManager.Find(me, nid)
        if entry and not entry:IsDismissed() then
            local bt = entry:GetEndTurnBlocking()
            if bt and bt ~= 0 then
                local typeName = "UNKNOWN"
                for k, v in pairs(EndTurnBlockingTypes) do
                    if v == bt then typeName = k; break end
                end
                if not seen[typeName] then
                    seen[typeName] = true
                    local msg = (entry:GetMessage() or ""):gsub("|", "/")
                    print("BLOCKING|" .. typeName .. "|" .. msg)
                    found = found + 1
                end
            end
        end
    end
end
if found == 0 then print("NONE") end
print("{SENTINEL}")
""".replace("{SENTINEL}", SENTINEL)


def build_end_turn() -> str:
    return """
UI.RequestAction(ActionTypes.ACTION_ENDTURN)
print("OK:TURN_ENDED")
print("{SENTINEL}")
""".replace("{SENTINEL}", SENTINEL)


def build_end_turn_probe(
    seat_player: int,
    turn_before: int | None,
    resend: bool,
    resend_in_flight: bool = False,
) -> str:
    """Report whether a sent ACTION_ENDTURN took effect (InGame context).

    With ``resend`` the script re-sends the request itself when the engine
    swallowed it, and with ``resend_in_flight`` also when it still looks in
    flight. Run it with ``perspective=False``. See end_turn_probe.lua for the
    states it reports.
    """
    seat = str(int(seat_player))
    turn = "Game.GetCurrentGameTurn()" if turn_before is None else str(int(turn_before))
    return (
        load_lua_template("end_turn_probe.lua")
        .replace("__MCP_SENTINEL_TAG__", SENTINEL)
        .replace("__MCP_SEAT__", seat)
        .replace("__MCP_TURN_BEFORE__", turn)
        .replace("__MCP_RESEND__", "true" if resend else "false")
        .replace("__MCP_RESEND_IN_FLIGHT__", "true" if resend_in_flight else "false")
    )


def parse_end_turn_probe(lines: list[str]) -> tuple[str, int | None]:
    """Parse build_end_turn_probe output into ``(state, game_turn)``.

    ``state`` is one of ADVANCED, ENDED, IN_FLIGHT, SWALLOWED, RESENT, or
    UNKNOWN when the probe failed or printed nothing usable.
    """
    state = "UNKNOWN"
    turn: int | None = None
    for line in lines:
        if line.startswith("ENDTURN|"):
            state = line.split("|", 1)[1].strip()
        elif line.startswith("TURN|"):
            try:
                turn = int(line.split("|", 1)[1])
            except ValueError:
                turn = None
    return state, turn


def build_notifications_query() -> str:
    """Query NotificationManager for active notifications (InGame context).

    See notifications_query.lua for the lines it prints.
    """
    return load_lua_template("notifications_query.lua").replace(
        "__MCP_SENTINEL_TAG__", SENTINEL
    )


def parse_notifications_response(lines: list[str]) -> list[GameNotification]:
    """Parse NOTIF| lines from build_notifications_query.

    A notification needs action when the engine gives it an end-turn blocking
    type. That is the rule of the native UI: those notifications go on the
    main action button and the others in the list on the right.
    """
    notifs = []
    for line in lines:
        if line.startswith("NOTIF_ERR|"):
            log.warning("Notification could not be read: %s", line)
            continue
        if not line.startswith("NOTIF|"):
            continue
        parts = line.split("|")
        if len(parts) < 5:
            log.warning("Skipping malformed notification line: %s", line)
            continue
        x_str, y_str = parts[4].split(",")
        type_name = parts[1]
        blocking = parts[6] if len(parts) > 6 else ""
        if blocking in ("", "ERR"):
            log.warning(
                "No end-turn blocking type for %s (%r); listing it as not "
                "needing action",
                type_name,
                blocking,
            )
            blocking_type = None
        elif blocking == "NONE":
            blocking_type = None
        else:
            if blocking.startswith("UNKNOWN_"):
                log.warning(
                    "%s has an end-turn blocking type with no name: %s",
                    type_name,
                    blocking,
                )
            blocking_type = blocking
        hint = NOTIFICATION_TOOL_MAP.get(type_name)
        if hint is None and blocking_type is not None:
            hint = BLOCKING_TOOL_MAP.get(blocking_type)
        notifs.append(
            GameNotification(
                type_name=type_name,
                message=parts[2],
                turn=int(parts[3]),
                x=int(x_str),
                y=int(y_str),
                is_action_required=blocking_type is not None,
                resolution_hint=hint,
                summary=clean_game_text(parts[5]) if len(parts) > 5 else "",
                blocking_type=blocking_type,
            )
        )
    return notifs


def parse_end_turn_blocking(lines: list[str]) -> list[tuple[str, str]]:
    """Parse blocking query response.

    Returns a list of (blocking_type, message) tuples — one per unique blocker.
    Empty list means no blockers.
    """
    blockers: list[tuple[str, str]] = []
    for line in lines:
        if line == "NONE":
            return []
        if line.startswith("BLOCKING|"):
            parts = line.split("|")
            blocking_type = parts[1] if len(parts) > 1 else "UNKNOWN"
            msg = parts[2] if len(parts) > 2 else ""
            blockers.append((blocking_type, msg))
    return blockers


NOTIFICATION_TOOL_MAP: dict[str, str] = {
    "NOTIFICATION_CHOOSE_TECH": "Use set_research(tech_name)",
    "NOTIFICATION_CHOOSE_CIVIC": "Use set_civic(civic_name)",
    "NOTIFICATION_CHOOSE_CITY_PRODUCTION": "Use set_city_production(city_id, item_type, item_name, target_x?, target_y?)",
    "NOTIFICATION_FILL_CIVIC_SLOT": "Use set_policies(assignments)",
    "NOTIFICATION_CONSIDER_GOVERNMENT_CHANGE": "Use change_government(government_type), then set_policies(assignments)",
    "NOTIFICATION_CHOOSE_PANTHEON": "Use get_pantheon_beliefs() then choose_pantheon(belief_type=...)",
    "NOTIFICATION_CHOOSE_RELIGION": "Use get_religion_beliefs() then found_religion(religion_type=..., follower_belief=..., founder_belief=...)",
    "NOTIFICATION_CHOOSE_BELIEF": "Use get_religion_beliefs() then found_religion(religion_type=..., follower_belief=..., founder_belief=...)",
    "NOTIFICATION_DIPLOMACY_SESSION": "no action needed — resolved automatically at end_turn",
    "NOTIFICATION_UNIT_PROMOTION_AVAILABLE": "Use unit_action(unit_id, UNITCOMMAND_PROMOTE, promotion_type=...)",
    "NOTIFICATION_CLAIM_GREAT_PERSON": "Use recruit_great_person(individual_id=...) or patronize_great_person(individual_id=..., yield_type=...) or reject_great_person(individual_id=...)",
    "NOTIFICATION_GIVE_INFLUENCE_TOKEN": "Use send_envoy(city_state_player_id=...) — ids are in the City-States section",
    "NOTIFICATION_GOVERNOR_APPOINTMENT_AVAILABLE": "Use get_available_governors() then appoint_governor()",
    "NOTIFICATION_GOVERNOR_PROMOTION_AVAILABLE": "Use get_available_governors() then promote_governor(governor_type, promotion_type)",
    "NOTIFICATION_WORLD_CONGRESS_BLOCKING": "no action possible: end_turn() closes the session",
    "NOTIFICATION_WORLD_CONGRESS_RESULTS": "no action needed: the outcome and every player's votes are in the World Congress section",
    "NOTIFICATION_WORLD_CONGRESS_SPECIAL_SESSION_BLOCKING": "no action possible: end_turn() closes the session",
    "NOTIFICATION_COMMAND_UNITS": "Units have moves remaining — move them or use skip_remaining_units()",
}


BLOCKING_TOOL_MAP: dict[str, str] = {
    "ENDTURN_BLOCKING_GOVERNOR_APPOINTMENT": "Use get_available_governors() then appoint_governor(governor_type)",
    "ENDTURN_BLOCKING_GOVERNOR_OPPORTUNITY": "Use get_available_governors() then appoint_governor(governor_type) or promote_governor(governor_type, promotion_type)",
    "ENDTURN_BLOCKING_GOVERNOR_PROMOTION": "Use get_available_governors() then promote_governor(governor_type, promotion_type)",
    "ENDTURN_BLOCKING_UNIT_PROMOTION": "Available promotions are shown in the Units section — use unit_action(unit_id, UNITCOMMAND_PROMOTE, promotion_type=...)",
    "ENDTURN_BLOCKING_FILL_CIVIC_SLOT": "set_policies(assignments) — slots and cards are in the Policies section",
    "ENDTURN_BLOCKING_PRODUCTION": "Use set_city_production(city_id, item_type, item_name)",
    "ENDTURN_BLOCKING_RESEARCH": "Use set_research(tech_name)",
    "ENDTURN_BLOCKING_CIVIC": "Use set_civic(civic_name)",
    "ENDTURN_BLOCKING_UNITS": "Move the units listed below, or give them orders with skip_remaining_units()",
    "ENDTURN_BLOCKING_PANTHEON": "Use get_pantheon_beliefs() then choose_pantheon(belief_type=...)",
    "ENDTURN_BLOCKING_STACKED_UNITS": "Move units — cannot stack military units",
    "ENDTURN_BLOCKING_CONSIDER_GOVERNMENT_CHANGE": "Consider changing governments: change_government(government_type), then set_policies(assignments)",
    # Not expected for an agent: the built-in AI has chosen by the time its
    # turn starts.
    "ENDTURN_BLOCKING_COMMEMORATION_AVAILABLE": "there is no command for choosing a dedication; use end_turn(force=true) and report it as an issue",
    "ENDTURN_BLOCKING_WORLD_CONGRESS_SESSION": "the World Congress is in session for your civ; there is no voting tool, call end_turn() again and it closes the session",
    "ENDTURN_BLOCKING_WORLD_CONGRESS_LOOK": "World Congress results (auto-resolved); see the World Congress section of get_full_game_state",
    "ENDTURN_BLOCKING_WORLD_CONGRESS_SPECIAL_SESSION": "World Congress special session (auto-resolved)",
    "ENDTURN_BLOCKING_CONSIDER_RAZE_CITY": "Use resolve_city_capture(action='keep') or 'raze'/'liberate_founder'/'liberate_previous'",
    "ENDTURN_BLOCKING_CONSIDER_DISLOYAL_CITY": "Use resolve_city_capture(action='keep') or 'reject'",
    "ENDTURN_BLOCKING_GIVE_INFLUENCE_TOKEN": "Use send_envoy(city_state_player_id=...) — ids are in the City-States section of get_full_game_state",
    "ENDTURN_BLOCKING_SPY_CHOOSE_ESCAPE_ROUTE": "Auto-resolved: spy chooses fastest escape route",
}
