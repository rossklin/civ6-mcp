"""Per-seat reading of the game feedback log.

The log itself lives in the game (``lua/effect_log.lua``). Each seat's
``GameState`` remembers the last sequence number it has reported in
``_effect_seq``, so a line is shown once: either under the command that
caused it (``command_executor``) or in the turn rollover report
(``end_turn.build_post_turn_report``).

Reading the log is never allowed to fail a command or a report: every
failure is logged and an empty result returned.
"""

from __future__ import annotations

import logging
from typing import Any

from civ_mcp import lua as lq

log = logging.getLogger(__name__)


async def mark_effects(gs: Any) -> bool:
    """Install the listeners and skip everything logged so far.

    Returns False when the log cannot be reached, so the caller can stop
    asking for the rest of its batch.
    """
    try:
        lines = await gs.conn.execute_write(
            lq.build_effect_log_query(lq.EFFECT_MARK_ONLY)
        )
        seq, _ = lq.parse_effect_log(lines)
    except Exception:
        log.warning("Could not mark the game feedback log", exc_info=True)
        return False
    if seq is None:
        log.warning("Game feedback log returned no sequence: %r", lines)
        return False
    gs._effect_seq = seq
    return True


async def collect_effects(gs: Any, rollover: bool = False) -> list[str] | None:
    """Text lines for what was logged since this seat last asked.

    ``rollover`` is for the turn rollover report, which has better sources
    for some entries (see ``effects.format_effects``).

    A seat that has never asked only marks its place: what is in the log
    from before it started watching is not its news.

    Returns None when the log cannot be reached, so a caller that reads
    repeatedly can stop asking.
    """
    since = getattr(gs, "_effect_seq", None)
    if since is None:
        return [] if await mark_effects(gs) else None
    try:
        lines = await gs.conn.execute_write(lq.build_effect_log_query(since))
        seq, effects = lq.parse_effect_log(lines)
    except Exception:
        log.warning("Could not read the game feedback log", exc_info=True)
        return None
    if seq is None:
        log.warning("Game feedback log returned no sequence: %r", lines)
        return None
    gs._effect_seq = seq
    return lq.format_effects(effects, rollover=rollover)
