-- Whether the leader screen is showing. Runs in the DiplomacyActionView state,
-- whose context it is.
--
-- This file is a TEMPLATE loaded by build_leader_screen_up() in diplomacy.py.
--
-- Emits LEADER_SCREEN|up or LEADER_SCREEN|hidden.
print("LEADER_SCREEN|" .. (ContextPtr:IsHidden() and "hidden" or "up"))
print("__MCP_SENTINEL_TAG__")
