-- Assign a governor to one of our cities, to a city-state or to the capital
-- of another major civ (InGame context).
--
-- This file is a TEMPLATE loaded by build_assign_governor() in governance.py.
--   __MCP_SENTINEL_TAG__   the response sentinel (see _helpers.SENTINEL)
--   __MCP_GOVERNOR_TYPE__  the governor type as a quoted Lua string
--   __MCP_TARGET_KIND__    OWN_CITY | CITY_STATE | MAJOR_CIV
--   __MCP_TARGET_ID__      our city's id (OWN_CITY), else the player id
--   LUA_GAME_TEXT          mcpCleanText / mcpLocText (see _helpers.lua_game_text)
--
-- Follows the game's GovernorAssignmentChooser.lua (Expansion2): which
-- governors can leave our own cities (IsGovernCityState, CanAssignToMajorCiv),
-- which foreign cities are offered, and CanAssignGovernor for the refusal
-- reasons. That screen does not call CanAssignGovernor for our own cities, so
-- neither do we. The effect of the request is NOT visible in this script: the
-- caller confirms it with governor_assignment_status.lua.
--
-- Output, one line:
--   OK:ASSIGN_REQUESTED|<city owner>|<city id>|<governor>|<target>|<replaced governor or empty>
--   ERR:<CODE>|<reason>
__LUA_GAME_TEXT__
local me = Game.GetLocalPlayer()
local govType = __MCP_GOVERNOR_TYPE__
local kind = "__MCP_TARGET_KIND__"
local targetId = __MCP_TARGET_ID__

-- The target city and how to name it; or nil and the error line.
local function ownCity()
    local city = CityManager.GetCity(me, targetId)
    if city == nil or city:GetID() ~= targetId then
        return nil, "ERR:CITY_NOT_FOUND|You have no city with id " .. targetId .. "."
    end
    return city, mcpLocText(city:GetName())
end

local function foreignCity(g, govName)
    local p = Players[targetId]
    if p == nil or not p:IsAlive() then
        return nil, "ERR:PLAYER_NOT_FOUND|There is no living player with id " .. targetId .. "."
    end
    if targetId == me then
        return nil, "ERR:OWN_PLAYER|Player " .. targetId .. " is yourself. Use city_id for your own cities."
    end
    -- Players 62 (free cities) and 63 (barbarians) are neither.
    if targetId >= 62 or p:IsBarbarian() then
        return nil, "ERR:NOT_A_CIV|Player " .. targetId .. " is not a civilization or a city-state."
    end
    if not Players[me]:GetDiplomacy():HasMet(targetId) then
        return nil, "ERR:NOT_MET|You have not met player " .. targetId .. "."
    end

    if kind == "CITY_STATE" then
        if p:IsMajor() then
            return nil, "ERR:NOT_A_CITY_STATE|Player " .. targetId .. " is a major civilization. Use other_player_id for its capital."
        end
        if not g:IsGovernCityState() then
            return nil, "ERR:NOT_FOR_CITY_STATES|" .. govName .. " cannot be assigned to a city-state."
        end
        local influence = p:GetInfluence()
        if influence == nil or not influence:CanReceiveInfluence() then
            return nil, "ERR:CANNOT_ASSIGN|Player " .. targetId .. " does not accept envoys or governors."
        end
        local city = p:GetCities():GetCapitalCity()
        if city == nil then
            for _, c in p:GetCities():Members() do
                city = c
                break
            end
        end
        if city == nil then
            return nil, "ERR:CITY_NOT_FOUND|Player " .. targetId .. " has no city."
        end
        return city, mcpLocText(city:GetName()) .. " (city-state)"
    end

    if not p:IsMajor() then
        return nil, "ERR:NOT_A_MAJOR_CIV|Player " .. targetId .. " is a city-state. Use city_state_player_id for it."
    end
    if not g:CanAssignToMajorCiv() then
        return nil, "ERR:NOT_FOR_MAJOR_CIVS|" .. govName .. " cannot be assigned to another civilization's capital."
    end
    local city = p:GetCities():GetCapitalCity()
    if city == nil then
        return nil, "ERR:CITY_NOT_FOUND|Player " .. targetId .. " has no capital."
    end
    local civName = mcpLocText(PlayerConfigurations[targetId]:GetCivilizationShortDescription())
    return city, mcpLocText(city:GetName()) .. " (capital of " .. civName .. ")"
end

local function run()
    local gov = GameInfo.Governors[govType]
    if gov == nil then
        return "ERR:GOVERNOR_NOT_FOUND|" .. govType
    end
    local govName = mcpLocText(gov.Name)
    local pGovs = Players[me]:GetGovernors()
    if not pGovs:HasGovernor(gov.Hash) then
        return "ERR:NOT_APPOINTED|" .. govName .. " is not appointed. Use appoint_governor first."
    end
    local g = pGovs:GetGovernor(gov.Hash)
    local neutralized = g:GetNeutralizedTurns()
    if neutralized > 0 then
        return "ERR:NEUTRALIZED|" .. govName .. " is neutralized for " .. neutralized .. " more turn(s)."
    end

    local city, target
    if kind == "OWN_CITY" then
        city, target = ownCity()
    else
        city, target = foreignCity(g, govName)
    end
    if city == nil then return target end

    local current = pGovs:GetAssignedGovernor(city)
    if current ~= nil and current:GetType() == g:GetType() then
        return "ERR:ALREADY_THERE|" .. govName .. " is already assigned to " .. target .. "."
    end

    if kind ~= "OWN_CITY" then
        local canAssign, results = pGovs:CanAssignGovernor(gov.Hash, city, true)
        if not canAssign then
            local reasons = {}
            local failures = results and results[PlayerOperationResults.FAILURE_REASONS]
            for _, reason in ipairs(failures or {}) do
                table.insert(reasons, mcpLocText(reason))
            end
            local why = #reasons > 0 and table.concat(reasons, "; ") or "The game gives no reason."
            return "ERR:CANNOT_ASSIGN|" .. govName .. " cannot be assigned to " .. target .. ": " .. why
        end
    end

    local replaced = ""
    if current ~= nil then
        replaced = mcpLocText(GameInfo.Governors[current:GetType()].Name)
    end
    local params = {}
    params[PlayerOperations.PARAM_GOVERNOR_TYPE] = gov.Index
    params[PlayerOperations.PARAM_PLAYER_ONE] = city:GetOwner()
    params[PlayerOperations.PARAM_CITY_DEST] = city:GetID()
    UI.RequestPlayerOperation(me, PlayerOperations.ASSIGN_GOVERNOR, params)
    return "OK:ASSIGN_REQUESTED|" .. city:GetOwner() .. "|" .. city:GetID() .. "|" .. govName .. "|" .. target .. "|" .. replaced
end

local ok, res = pcall(run)
if ok then
    print(res)
else
    print("ERR:ASSIGN_GOVERNOR_FAILED|" .. mcpCleanText(res))
end
print("__MCP_SENTINEL_TAG__")
