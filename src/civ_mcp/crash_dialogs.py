"""Detect Civ 6 crash dialogs (Windows only), without touching them.

A crash reporter or unhandled-exception dialog on top of the game means Lua
queries return degraded data. end_turn checks for one and tells the agent to
stop; the dialog is left for the human to read and close.
"""

from __future__ import annotations

import asyncio
import logging
import sys

log = logging.getLogger(__name__)

# Substrings of the titles of the dialogs the game shows when it crashes.
_CRASH_DIALOG_TITLES = ("Unhandled Exception", "Firaxis Crash Reporter")


def _detect_crash_dialogs_sync() -> list[str]:
    """Titles of the visible crash dialogs, empty off Windows."""
    if sys.platform != "win32":
        return []

    try:
        import win32gui
    except ImportError:
        log.warning("win32gui is not installed; crash dialogs cannot be detected")
        return []

    found: list[str] = []

    def _enum_callback(hwnd: int, results: list) -> bool:
        if not win32gui.IsWindowVisible(hwnd):
            return True
        title = win32gui.GetWindowText(hwnd)
        if title and any(t in title for t in _CRASH_DIALOG_TITLES):
            results.append(title)
        return True

    try:
        win32gui.EnumWindows(_enum_callback, found)
    except Exception:
        log.warning("Crash-dialog window enumeration failed", exc_info=True)
        return []
    return found


async def detect_crash_dialogs() -> list[str]:
    """Titles of the visible crash dialogs (never dismisses them)."""
    return await asyncio.to_thread(_detect_crash_dialogs_sync)
