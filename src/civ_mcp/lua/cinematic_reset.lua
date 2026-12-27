-- Fallback for a cinematic interface mode that no popup owns any more.
-- (InGame context)
--
-- The wonder, disaster and project popups save the map lens when they set the
-- cinematic mode, and their own Close() ends the mode and restores the lens.
-- Doing it here as well restores the lens twice, so this script does nothing
-- while one of the popups is visible.
--
-- Template tokens (substituted by build_cinematic_reset in cinematic_reset.py):
--   __MCP_SENTINEL_TAG__ -> the response sentinel (see _helpers.SENTINEL)
--   __MCP_POPUPS__       -> quoted popup names, comma separated
--   __MCP_RESET__        -> true to reset, false to report only
--
-- Prints one line, and a WARN line for each call that failed:
--   CINEMATIC|NO       another interface mode, nothing to do
--   CINEMATIC|POPUP|<name>   a popup is visible and will end the mode itself
--   CINEMATIC|STUCK    cinematic without a visible popup, not reset
--   CINEMATIC|RESET    the same, and reset
local popups = { __MCP_POPUPS__ }
local reset = __MCP_RESET__

local function visiblePopup()
    for _, name in ipairs(popups) do
        local c = ContextPtr:LookUpControl("/InGame/" .. name)
        if c and not c:IsHidden() then return name end
    end
    return nil
end

local function try(label, fn)
    local ok, err = pcall(fn)
    if not ok then print("WARN|" .. label .. ": " .. tostring(err)) end
end

if UI.GetInterfaceMode() ~= InterfaceModeTypes.CINEMATIC then
    print("CINEMATIC|NO")
else
    local popup = visiblePopup()
    if popup then
        print("CINEMATIC|POPUP|" .. popup)
    elseif not reset then
        print("CINEMATIC|STUCK")
    else
        try("clear disaster visibility", function() UI.ClearTemporaryPlotVisibility("NaturalDisaster") end)
        try("clear wonder visibility", function() UI.ClearTemporaryPlotVisibility("NaturalWonder") end)
        try("stop camera", function() Events.StopAllCameraAnimations() end)
        -- The order of the popups' own Close(): first the mode, then the lens.
        try("interface mode", function() UI.SetInterfaceMode(InterfaceModeTypes.SELECTION) end)
        try("restore lens", function() UILens.RestoreActiveLens() end)
        print("CINEMATIC|RESET")
    end
end

print("__MCP_SENTINEL_TAG__")
