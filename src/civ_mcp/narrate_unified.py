"""Format a ``FullGameState`` into a single LLM-readable text block.

Each section gets a ``## Header`` and delegates to the existing
``narrate_*()`` functions in ``civ_mcp.narrate``.
"""

from __future__ import annotations

from civ_mcp import narrate as nr
from civ_mcp.lua.models import FullGameState


def narrate_full_state(
    state: FullGameState, foreign_units: str | None = None
) -> str:
    """Render a FullGameState into a single formatted string.

    Sections with no data are omitted.  The output is designed for
    modern LLMs with large context windows — verbose but complete.

    ``foreign_units`` is the ready-to-show text of the "Foreign Units"
    section (rendered by foreign_units.lua); it is placed after "Units".
    """
    parts: list[str] = []

    # ── Game Overview ──────────────────────────────────────────────
    if state.overview is not None:
        parts.append("## Game Overview\n")
        parts.append(nr.narrate_overview(state.overview))

    # ── Our Civilization ──────────────────────────────────────────
    if state.own_abilities is not None:
        parts.append("\n## Our Civilization\n")
        parts.append(nr.narrate_own_abilities(state.own_abilities))

    # ── Units ──────────────────────────────────────────────────────
    if state.units:
        parts.append("\n## Units\n")
        parts.append(nr.narrate_units(state.units, None, state.trade_routes))

    # ── City and District Strikes ──────────────────────────────────
    if state.district_strikes:
        parts.append("\n## City and District Strikes\n")
        parts.append(nr.narrate_district_strikes(state.district_strikes))

    # ── Foreign Units ──────────────────────────────────────────────
    if foreign_units is not None:
        parts.append("\n## Foreign Units")
        parts.append(
            "Units of other players that are in view right now"
            " (the Map section shows them on their tiles).\n"
        )
        parts.append(foreign_units)

    # ── Spies ──────────────────────────────────────────────────────
    if state.spies:
        parts.append("\n## Spies\n")
        parts.append(nr.narrate_spies(state.spies))

    # NOTE: no "Pending Diplomacy"/"Pending Trades" sections — AI-initiated
    # diplomacy toward the agent is auto-resolved by end_turn (silently
    # declined/dismissed; wars reported in the turn report), and surfacing
    # pending items here would invite the agent to hunt for an interaction
    # path that does not exist.

    # ── Trade Routes ───────────────────────────────────────────────
    if state.trade_routes is not None:
        parts.append("\n## Trade Routes\n")
        parts.append(nr.narrate_trade_routes(state.trade_routes))

    # ── Empire Resources ───────────────────────────────────────────
    if state.empire_resources is not None:
        parts.append("\n## Empire Resources\n")
        stockpiles, owned, luxuries = state.empire_resources
        parts.append(nr.narrate_empire_resources(stockpiles, owned, luxuries))

    # ── Builder Tasks ──────────────────────────────────────────────
    if state.builder_tasks is not None:
        tasks, builders_info = state.builder_tasks
        if tasks or builders_info:
            parts.append("\n## Builder Tasks\n")
            parts.append(nr.narrate_builder_tasks(tasks, builders_info))

    # ── Governors ──────────────────────────────────────────────────
    # ── Policies ───────────────────────────────────────────────────
    # Both rendered directly by governors.lua / policies.lua and appended in
    # GameState.get_full_game_state (no parser/narrator roundtrip).

    # ── City-States ────────────────────────────────────────────────
    if state.city_states is not None:
        parts.append("\n## City-States\n")
        parts.append(nr.narrate_city_states(state.city_states))

    # ── Great People ───────────────────────────────────────────────
    if state.great_people:
        parts.append("\n## Great People\n")
        parts.append(nr.narrate_great_people(state.great_people))

    # ── Victory Progress ───────────────────────────────────────────
    if state.victory_progress is not None:
        parts.append("\n## Victory Progress\n")
        parts.append(nr.narrate_victory_progress(state.victory_progress))

    # ── Religion ───────────────────────────────────────────────────
    if state.religion_status is not None:
        parts.append("\n## Religion\n")
        parts.append(nr.narrate_religion_status(state.religion_status))

    # ── Pantheon ───────────────────────────────────────────────────
    if state.pantheon_status is not None:
        parts.append("\n## Pantheon\n")
        parts.append(nr.narrate_pantheon_status(state.pantheon_status))

    # ── World Congress ─────────────────────────────────────────────
    if state.world_congress is not None:
        parts.append("\n## World Congress\n")
        parts.append(nr.narrate_world_congress(state.world_congress))

    # ── Notifications ──────────────────────────────────────────────
    if state.notifications:
        parts.append("\n## Notifications\n")
        parts.append(nr.narrate_notifications(state.notifications))

    # ── Strategic Map ──────────────────────────────────────────────
    if state.strategic_map is not None:
        parts.append("\n## Strategic Map\n")
        parts.append(nr.narrate_strategic_map(state.strategic_map))

    return "\n".join(parts)
