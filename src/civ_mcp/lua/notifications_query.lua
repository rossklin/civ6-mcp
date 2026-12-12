-- InGame query: the local player's active notifications.
--
-- Template tokens (substituted by build_notifications_query in
-- notifications.py):
--   __MCP_SENTINEL_TAG__ -> the response sentinel (see _helpers.SENTINEL)
--
-- Emits one line per notification that is not dismissed:
--   NOTIF|type|message|turn|x,y|summary|blocking
-- "blocking" is the name of the notification's end-turn blocking type
-- (ENDTURN_BLOCKING_...), or NONE. It is the value the native UI splits on:
-- NotificationPanel.lua only shows an icon in the list on the right when
-- GetEndTurnBlocking() is NO_ENDTURN_BLOCKING, and ActionPanel.lua shows the
-- others on the main action button. A blocking value with no name in
-- EndTurnBlockingTypes is emitted as UNKNOWN_<number>, and ERR if the call
-- failed.
--
-- Also emits NOTIF_ERR|id|message for an entry that could not be read, and
-- TOTAL|listed|emitted at the end.

local me = Game.GetLocalPlayer()
local nm = NotificationManager
local list = nm.GetList(me)
local total = 0
local emitted = 0

local blockingNames = {}
for k, v in pairs(EndTurnBlockingTypes) do
    blockingNames[v] = k
end
local noBlocking = EndTurnBlockingTypes.NO_ENDTURN_BLOCKING

if list then
    total = #list
    for _, nID in ipairs(list) do
        local ok, err = pcall(function()
            local entry = nm.Find(me, nID)
            if entry and not entry:IsDismissed() then
                local typeName = entry:GetTypeName() or "UNKNOWN"
                local msg = (entry:GetMessage() or ""):gsub("|", "/")
                if typeName:find("WONDER") then
                    pcall(function()
                        local wx, wy = entry:GetLocation()
                        if wx and wx >= 0 then
                            local wPlot = Map.GetPlot(wx, wy)
                            if wPlot then
                                local wOwner = wPlot:GetOwner()
                                if wOwner and wOwner >= 0 and PlayerConfigurations[wOwner] then
                                    local civShort = Locale.Lookup(PlayerConfigurations[wOwner]:GetCivilizationShortDescription())
                                    if civShort then msg = msg .. " [" .. civShort .. "]" end
                                end
                                local dt = wPlot:GetDistrictType()
                                if dt and dt >= 0 and GameInfo.Districts[dt] then
                                    local dName = Locale.Lookup(GameInfo.Districts[dt].Name)
                                    if dName then msg = msg .. " (" .. dName .. ")" end
                                end
                            end
                        end
                    end)
                end
                local turn = entry:GetAddedTurn() or -1
                local x, y = -1, -1
                pcall(function() x, y = entry:GetLocation() end)
                if x == nil then x = -1 end
                if y == nil then y = -1 end
                -- The longer text under the title, e.g. which wonder was
                -- completed and by whom.
                local summary = ""
                pcall(function()
                    summary = (entry:GetSummary() or ""):gsub("|", "/"):gsub("%c+", " ")
                end)
                local blocking = "ERR"
                local bok, bt = pcall(function() return entry:GetEndTurnBlocking() end)
                if bok then
                    if bt == nil or bt == noBlocking then
                        blocking = "NONE"
                    else
                        blocking = blockingNames[bt] or ("UNKNOWN_" .. tostring(bt))
                    end
                end
                print("NOTIF|" .. typeName .. "|" .. msg .. "|" .. turn .. "|" .. x .. "," .. y .. "|" .. summary .. "|" .. blocking)
                emitted = emitted + 1
            end
        end)
        if not ok then
            print("NOTIF_ERR|" .. tostring(nID) .. "|" .. tostring(err):gsub("|", "/"))
        end
    end
end
print("TOTAL|" .. total .. "|" .. emitted)
print("__MCP_SENTINEL_TAG__")
