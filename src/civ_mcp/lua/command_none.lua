-- A command that orders nothing (InGame context). It is the command part of
-- command_start.lua, which explains start() and report().
--
-- Only its marker is sent, so its report comes when InGame shows everything
-- that was ordered or changed before it. Used to wait for changes that were
-- not made by a command of this kind (command_runner.sync and
-- command_runner.await_echo).
local function start() return {} end
local function report() return "" end
