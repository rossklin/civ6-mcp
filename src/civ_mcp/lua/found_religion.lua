-- found_religion: found a religion with its two beliefs (InGame context). It is
-- the command part of command_start.lua, which explains start() and report().
-- Placeholders set by religion.build_found_religion, all quoted type names:
--   __MCP_RELIGION__ / __MCP_FOLLOWER__ / __MCP_FOUNDER__
--
-- Covers the whole flow: first the Great Prophet's unit operation
-- UNITOPERATION_FOUND_RELIGION (what the game sends when the prophet's Found
-- Religion button is pressed), then the player operations that pick the
-- religion and its beliefs (what ReligionScreen.lua sends on confirm). GameCore
-- carries the requests out in the order they are sent.

local me = Game.GetLocalPlayer()
local RELIGION, FOLLOWER, FOUNDER = __MCP_RELIGION__, __MCP_FOLLOWER__, __MCP_FOUNDER__

-- A prophet of ours that can found a religion now.
local function readyProphet(opHash)
    for _, unit in Players[me]:GetUnits():Members() do
        local info = GameInfo.Units[unit:GetType()]
        if unit:GetX() ~= -9999 and info and info.UnitType == "UNIT_GREAT_PROPHET" then
            local params = {}
            params[UnitOperationTypes.PARAM_X] = unit:GetX()
            params[UnitOperationTypes.PARAM_Y] = unit:GetY()
            local ok, can = pcall(function()
                return UnitManager.CanStartOperation(unit, opHash, nil, params, true)
            end)
            if not ok then
                print("MCP_TRACE|found_religion: prophet check failed: " .. tostring(can))
            elseif can then
                return unit, params
            end
        end
    end
    return nil
end

local function start()
    if Players[me]:GetReligion():GetReligionTypeCreated() >= 0 then
        return nil, "ALREADY_FOUNDED|You already have a religion"
    end
    local religion = GameInfo.Religions[RELIGION]
    if religion == nil then return nil, "RELIGION_NOT_FOUND|" .. RELIGION end
    local beliefs = {}
    for i, name in ipairs({ FOLLOWER, FOUNDER }) do
        beliefs[i] = GameInfo.Beliefs[name]
        if beliefs[i] == nil then return nil, "BELIEF_NOT_FOUND|" .. name end
    end
    local op = GameInfo.UnitOperations["UNITOPERATION_FOUND_RELIGION"]
    local prophet, prophetParams = readyProphet(op.Hash)
    if prophet == nil then
        return nil, "NO_PROPHET_READY|No Great Prophet on a completed Holy Site with movement remaining. Move the prophet onto a Holy Site, then call found_religion in the same turn."
    end

    local before = { religion = religion.Index, name = Locale.Lookup(religion.Name), beliefs = {} }
    local requests = {}
    local function add(operation, key, hash)
        local params = {}
        params[key] = hash
        params[PlayerOperations.PARAM_INSERT_MODE] = PlayerOperations.VALUE_EXCLUSIVE
        table.insert(requests, { operation, params })
    end
    add(PlayerOperations.FOUND_RELIGION, PlayerOperations.PARAM_RELIGION_TYPE, religion.Hash)
    for i, belief in ipairs(beliefs) do
        before.beliefs[i] = { index = belief.Index, name = Locale.Lookup(belief.Name) }
        add(PlayerOperations.ADD_BELIEF, PlayerOperations.PARAM_BELIEF_TYPE, belief.Hash)
    end

    UnitManager.RequestOperation(prophet, op.Hash, prophetParams)
    for _, r in ipairs(requests) do UI.RequestPlayerOperation(me, r[1], r[2]) end
    return before
end

local function report(before)
    if Players[me]:GetReligion():GetReligionTypeCreated() ~= before.religion then
        return nil, "RELIGION_NOT_FOUNDED|The game did not found " .. before.name
            .. ". Another civilization may have it, or no religion is left to found (see get_religion_beliefs). Check whether your Great Prophet is still there."
    end
    local held = {}
    for _, rel in ipairs(Game.GetReligion():GetReligions()) do
        if rel.Founder == me and rel.Religion == before.religion then
            for _, index in ipairs(rel.Beliefs) do held[index] = true end
        end
    end
    local text, missing = "RELIGION_FOUNDED|" .. before.name, {}
    for _, belief in ipairs(before.beliefs) do
        if held[belief.index] then
            text = text .. "|" .. belief.name
        else
            table.insert(missing, belief.name)
        end
    end
    if #missing > 0 then
        text = text .. "|WARNING: the religion does not have " .. table.concat(missing, " and ")
            .. ". Another religion may hold that belief (see get_religion_beliefs)."
    end
    return text
end
