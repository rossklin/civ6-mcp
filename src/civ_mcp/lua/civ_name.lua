-- The seat's civilization type (GameCore context).
--
-- Template tokens (substituted by build_civ_name_query in game_key.py):
--   __MCP_SENTINEL_TAG__ -> the response sentinel (see _helpers.SENTINEL)
--
-- Runs in GameCore because update_diary needs it right after end_turn, while
-- the other players move: InGame queries are to be avoided then.
--
-- Emits:
--   CIVTYPE|CIVILIZATION_MAYA

local me = Game.GetLocalPlayer()
print("CIVTYPE|" .. PlayerConfigurations[me]:GetCivilizationTypeName())
print("__MCP_SENTINEL_TAG__")
