-- amadeus_summon.lua — #4 Summon HUD hotkey for Hammerspoon (separate from amadeus_hands.lua).
--
-- Press the hotkey -> POST http://127.0.0.1:12394/hud/toggle -> the Amadeus hub flips the
-- HUD and broadcasts `summon {state}` to the browser page, which plays a CRT power-on or
-- power-off. Demo/trigger only: nothing here runs on its own.
--
--   reply state "on":  clients == 0 -> open the page with hs.urlevent.openURL (only then,
--                      so no duplicate tabs); otherwise bring the default browser forward
--                      with hs.application.launchOrFocusByBundleID.
--   reply state "off": nothing; the page plays the power-off and stays black. The browser
--                      is NOT hidden: hs.application:hide() goes through the Accessibility
--                      API (AX "hidden" attribute), and this module must not need it.
--   hub down:          hs.alert "Amadeus core not running".
--
-- Uses only hs.hotkey, hs.http, hs.json, hs.urlevent, hs.application.launchOrFocusByBundleID,
-- hs.alert, hs.timer and hs.logger. No Accessibility, Screen Recording or Automation permission.
-- No hs.window, hs.eventtap, hs.axuielement, hs.osascript or AppleScript.

local M = {}

---------------------------------------------------------------------------
-- Config (edit here)
---------------------------------------------------------------------------
M.config = {
  mods = { "ctrl", "alt", "cmd" },
  key = "A",
  fallbackKey = "K",                           -- tried if ctrl+alt+cmd+A cannot be bound
  hubToggleURL = "http://127.0.0.1:12394/hud/toggle",
  pageURL = "http://localhost:12393/",         -- opened only when no browser is on /events
  focusBundleID = nil,                         -- app to bring forward; nil = default http handler
  alertSeconds = 1.6,
}

local log = hs.logger.new("amdSummon", "info")
local hotkey = nil
local boundCombo = nil
local busy = false   -- ignore key repeat / double press while a request is in flight
local seq = 0

---------------------------------------------------------------------------
-- Browser
---------------------------------------------------------------------------

-- Bring the default http handler forward. NSWorkspace launch/activate: no Accessibility.
local function focusBrowser()
  local bundleID = M.config.focusBundleID or hs.urlevent.getDefaultHandler("http")
  if not bundleID or bundleID == "" then
    log.w("no default http handler; cannot bring the browser forward")
    return false
  end
  local ok = hs.application.launchOrFocusByBundleID(bundleID)
  if not ok then log.w("could not focus " .. bundleID) end
  return ok
end

local function openPage()
  local ok = hs.urlevent.openURL(M.config.pageURL)
  if not ok then log.w("could not open " .. M.config.pageURL) end
  return ok
end

---------------------------------------------------------------------------
-- Hotkey action
---------------------------------------------------------------------------

local function onReply(status, body)
  busy = false
  if status == nil or status < 0 then
    log.i("hub not reachable: " .. tostring(body))
    hs.alert.show("Amadeus core not running", M.config.alertSeconds)
    return
  end
  local ok, reply = pcall(hs.json.decode, body or "")
  if not ok or type(reply) ~= "table" then reply = {} end
  if status ~= 200 then
    local why = reply.error or ("HTTP " .. tostring(status))
    log.w("hud/toggle failed: " .. why)
    hs.alert.show("Amadeus summon: " .. why, M.config.alertSeconds)
    return
  end
  log.i(string.format("hud %s (clients=%s)", tostring(reply.state), tostring(reply.clients)))
  if reply.state == "on" then
    if tonumber(reply.clients) == 0 then
      openPage()       -- no page connected: open one (its first replay shows the page normally)
    else
      focusBrowser()   -- a page is connected: raise the browser app, the page plays the power-on
    end
  end
  -- "off": the page plays the power-off and stays black; we do not hide the browser (needs AX).
end

function M.toggle(state)
  if busy then return end
  busy = true
  seq = seq + 1
  local mine = seq
  local body = state and hs.json.encode({ state = state }) or "{}"
  hs.http.asyncPost(M.config.hubToggleURL, body, { ["Content-Type"] = "application/json" }, onReply)
  -- safety: never stay busy if the callback is lost (only for this request)
  hs.timer.doAfter(6, function() if seq == mine then busy = false end end)
end

---------------------------------------------------------------------------
-- Lifecycle
---------------------------------------------------------------------------

local function comboName(mods, key)
  return table.concat(mods, "+") .. "+" .. key
end

local function tryBind(mods, key)
  if hs.hotkey.assignable and not hs.hotkey.assignable(mods, key) then
    log.w(comboName(mods, key) .. " is reserved by macOS (hs.hotkey.assignable = false)")
    return nil
  end
  local ok, hk = pcall(hs.hotkey.bind, mods, key, function() M.toggle() end)
  if not ok or hk == nil then
    log.w("could not bind " .. comboName(mods, key) .. ": " .. tostring(ok and "enable returned nil" or hk))
    return nil
  end
  return hk
end

function M.start()
  M.stop()
  local c = M.config
  hotkey = tryBind(c.mods, c.key)
  if hotkey then
    boundCombo = comboName(c.mods, c.key)
  elseif c.fallbackKey then
    hotkey = tryBind(c.mods, c.fallbackKey)
    if hotkey then boundCombo = comboName(c.mods, c.fallbackKey) end
  end
  if hotkey then
    log.i("summon hotkey: " .. boundCombo)
  else
    log.e("no summon hotkey could be bound")
    hs.alert.show("Amadeus summon: no hotkey could be bound", c.alertSeconds)
  end
  return M
end

function M.stop()
  if hotkey then hotkey:delete(); hotkey = nil end
  boundCombo = nil
  busy = false
end

-- Which combo is active (nil if none), e.g. "ctrl+alt+cmd+A".
function M.hotkey()
  return boundCombo
end

return M
