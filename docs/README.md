# Documentation

## For Users

- [Getting Started](../README.md#quick-start) — Setup and first game

## For Developers

- [Architecture](architecture-diagrams.md) — Full stack from tool call to game engine, wire protocol, Lua contexts
- [Engine and Project Notes](engine-and-project-notes.md) — Live-verified engine behavior: Lua context staleness, diplomacy session recipe, end-turn gating, nil-returning APIs
- [Command Refactoring Plan](COMMAND_REFACTOR_PLAN.md) — Moving every `execute_commands` command onto one shared runner: design, status and next steps (in progress)
- [Observability](observability.md) — Tool logging and spatial attention tracking

## Design & Research

- [Human vs Agent](human-vs-agent.md) — Play against one or more agents in your own game, via turn-boundary local-player handoff (implemented)
- [Managed Player Messaging](managed-player-messaging.md) — Free-text chat between the human and agent players
- [Agent vs Agent](agent-vs-agent.md) — Multi-agent play design (proposal, not implemented; superseded by [Human vs Agent](human-vs-agent.md))
- [MCP Design Report](research/game_mcp_design_report.md) — Initial design research and best practices

## Archive

- [Idea Research](research/idea_research.md) — Pre-implementation research (2025), superseded by [Architecture](architecture-diagrams.md)
