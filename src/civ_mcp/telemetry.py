"""Telemetry emitter — writes the server's JSONL logs to ~/.civ6-mcp/.

GameLogger (tool calls, game over) and SpatialTracker (attention) emit
structured events through a TelemetryEmitter, which appends them to one file
per game and run:

  log_{civ}_{seed}_{run_id}.jsonl      — tool call and game-over events
  spatial_{civ}_{seed}_{run_id}.jsonl  — attention tracking

Events emitted before the game identity is known are buffered and written
once bind_game() is called.
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

LOCAL_DIR = Path.home() / ".civ6-mcp"

# Event types emitted by the MCP server
EVENT_TOOL_CALL = "tool_call"
EVENT_SPATIAL = "spatial"
EVENT_GAME_OVER = "game_over"

# The file each event type is appended to.
_EVENT_FILES = {
    EVENT_TOOL_CALL: "log",
    EVENT_GAME_OVER: "log",
    EVENT_SPATIAL: "spatial",
}


def _new_run_id() -> str:
    """A run id that sorts by start time, e.g. ``20261217_143502_a1b2c3``."""
    return f"{datetime.now():%Y%m%d_%H%M%S}_{uuid.uuid4().hex[:6]}"


class TelemetryEmitter:
    """Appends events to the JSONL files of the current game."""

    def __init__(self, directory: Path | None = None) -> None:
        self._dir = directory or LOCAL_DIR
        self._run_id: str = ""
        self._game_id: str | None = None
        self._lock = asyncio.Lock()
        # Events received before bind_game()
        self._buffer: list[tuple[str, dict[str, Any]]] = []
        self._log_seq: int = 0

    @property
    def run_id(self) -> str:
        return self._run_id

    def start(self, run_id: str | None = None) -> None:
        """Set the run id (a new one unless given) and create the log folder."""
        self._run_id = run_id or _new_run_id()
        self._dir.mkdir(parents=True, exist_ok=True)

    def bind_game(self, civ: str, seed: int) -> None:
        """Direct events to the files of this game and write the buffered ones."""
        game_id = f"{civ}_{seed}"
        if self._game_id == game_id:
            return
        self._game_id = game_id
        self._dir.mkdir(parents=True, exist_ok=True)

        # Continue the log sequence of an existing file.
        log_path = self._path("log")
        if log_path.exists():
            with open(log_path, "rb") as f:
                self._log_seq = sum(1 for _ in f)
        else:
            self._log_seq = 0

        for event_type, data in self._buffer:
            self._write(event_type, data)
        self._buffer.clear()

    async def emit(self, event_type: str, data: dict[str, Any]) -> None:
        """Write one event. Errors are logged, never raised."""
        try:
            async with self._lock:
                if self._game_id is None:
                    self._buffer.append((event_type, data))
                    return
                self._write(event_type, data)
        except Exception:
            log.warning("Telemetry: failed to write %s event", event_type, exc_info=True)

    def _write(self, event_type: str, data: dict[str, Any]) -> None:
        file_type = _EVENT_FILES.get(event_type)
        if file_type is None:
            log.warning("Telemetry: unknown event type %s", event_type)
            return
        if file_type == "log":
            data["seq"] = self._log_seq
            self._log_seq += 1
        with open(self._path(file_type), "a") as f:
            f.write(json.dumps(data, separators=(",", ":")) + "\n")

    def _path(self, file_type: str) -> Path:
        return self._dir / f"{file_type}_{self._game_id}_{self._run_id}.jsonl"

    async def close(self) -> None:
        """Nothing to flush: every event is written as it arrives."""
