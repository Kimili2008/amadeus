-- amadeus_hands.lua — Amadeus "hands" prototype for Hammerspoon.
--
-- Local-only HTTP endpoint that performs harmless visual actions:
--   GET  /ping    -> {"ok":true,"version":1}
--   POST /action  -> {"type": "dim"|"crt_off"|"clear_overlay"|"notify", "params": {...}}
--
--                    | "window_self" | "dismiss_window" | "window_restore"
--
-- Uses hs.httpserver, hs.canvas, hs.alert, hs.hotkey, hs.screen, hs.timer, hs.json,
-- hs.http and (window actions only) hs.window + hs.application, which need Accessibility.
-- No Screen Recording, no AppleScript. Windows are moved/resized, never closed/minimised.

local M = {}

-- Window config ----------------------------------------------------------
local WINDOW = {
  titlePatterns = { "Amadeus" },          -- plain substrings of the page <title>
  browsers = { "Google Chrome", "Safari", "Arc", "Firefox", "Microsoft Edge", "Brave Browser", "Chromium" },
  excludeApps = { Dock = true, SystemUIServer = true, ["Control Center"] = true,
                  ["Notification Center"] = true, loginwindow = true, Hammerspoon = true },
  minFrac = 0.3, maxFrac = 1.0,
  resizeMs = 400, beatMs = 700, slideMs = 450, peekPx = 40, fps = 60,
}
M.WINDOW = WINDOW

local PORT = 12396
local VERSION = 1
local FPS_INTERVAL = 1 / 30
local MAX_DIM = 0.85
local MAX_FADE_MS = 5000
local MAX_NOTIFY_CHARS = 80
local CLEAR_FADE_MS = 600
local CRT_TOTAL_MS = 900
local CORE_CLEAR_URL = "http://127.0.0.1:12394/overlay/clear"

local server = nil
local hotkey = nil
local restoreHotkey = nil
local screenWatcher = nil
local animTimer = nil
local canvases = {}      -- one canvas per screen
local currentAlpha = 0   -- current overlay darkness (0..1)
local activeMode = nil   -- nil | "dim" | "crt"

---------------------------------------------------------------------------
-- Helpers
---------------------------------------------------------------------------

local function clamp(v, lo, hi)
  v = tonumber(v)
  if v == nil or v ~= v then return nil end -- reject nil / NaN
  if v < lo then return lo end
  if v > hi then return hi end
  return v
end

local function stopAnim()
  if animTimer then animTimer:stop(); animTimer = nil end
end

-- Run step(t) with t going 0..1 over durationMs at ~30 fps, then call done().
local function animate(durationMs, step, done)
  stopAnim()
  if durationMs <= 0 then
    step(1)
    if done then done() end
    return
  end
  local start = hs.timer.secondsSinceEpoch()
  animTimer = hs.timer.doEvery(FPS_INTERVAL, function()
    local t = (hs.timer.secondsSinceEpoch() - start) * 1000 / durationMs
    if t >= 1 then
      stopAnim()
      step(1)
      if done then done() end
    else
      step(t)
    end
  end)
end

local function deleteCanvases()
  for _, c in ipairs(canvases) do c:delete() end
  canvases = {}
end

-- Element 1: black full-screen rectangle. Element 2: CRT line (hidden by default).
local function buildCanvases()
  deleteCanvases()
  for _, scr in ipairs(hs.screen.allScreens()) do
    local f = scr:fullFrame()
    local c = hs.canvas.new(f)
    c:level(hs.canvas.windowLevels.screenSaver)
    c:behavior({ "canJoinAllSpaces", "stationary" })
    c:clickActivating(false)
    -- No mouseCallback is set and canvas elements do not track mouse events,
    -- so clicks pass through to the windows below.
    c[1] = {
      type = "rectangle", action = "fill",
      fillColor = { red = 0, green = 0, blue = 0, alpha = currentAlpha },
      frame = { x = 0, y = 0, w = f.w, h = f.h },
    }
    c[2] = {
      type = "rectangle", action = "fill",
      fillColor = { white = 1, alpha = 0 },
      frame = { x = 0, y = f.h / 2 - 1, w = f.w, h = 2 },
    }
    c:show()
    table.insert(canvases, c)
  end
end

local function setOverlayAlpha(a)
  currentAlpha = a
  for _, c in ipairs(canvases) do
    c[1].fillColor = { red = 0, green = 0, blue = 0, alpha = a }
  end
end

local function setLine(widthFrac, heightPx, alpha)
  for _, c in ipairs(canvases) do
    local f = c:frame()
    local w = math.max(2, f.w * widthFrac)
    c[2].frame = { x = (f.w - w) / 2, y = (f.h - heightPx) / 2, w = w, h = heightPx }
    c[2].fillColor = { white = 1, alpha = alpha }
  end
end

local function startWatcher()
  if screenWatcher then return end
  screenWatcher = hs.screen.watcher.new(function()
    if activeMode then buildCanvases() end
  end)
  screenWatcher:start()
end

local function stopWatcher()
  if screenWatcher then screenWatcher:stop(); screenWatcher = nil end
end

---------------------------------------------------------------------------
-- Actions
---------------------------------------------------------------------------

local function doDim(level, fadeMs)
  if #canvases == 0 then buildCanvases() end
  activeMode = "dim"
  startWatcher()
  setLine(0, 2, 0)
  local from = currentAlpha
  animate(fadeMs, function(t) setOverlayAlpha(from + (level - from) * t) end)
end

local function doCrtOff()
  if #canvases == 0 then buildCanvases() end
  activeMode = "crt"
  startWatcher()
  local from = currentAlpha
  local target = 0.92
  animate(CRT_TOTAL_MS, function(t)
    -- Overlay darkens over the first 40%.
    setOverlayAlpha(from + (target - from) * math.min(1, t / 0.4))
    if t < 0.15 then
      -- Line appears full-width.
      setLine(1, 2, t / 0.15)
    elseif t < 0.6 then
      -- Line shrinks horizontally to a dot.
      local k = (t - 0.15) / 0.45
      setLine(1 - k * (1 - 0.004), 2 + k * 2, 1)
    else
      -- Dot fades out.
      setLine(0.004, 4, 1 - (t - 0.6) / 0.4)
    end
  end)
end

local function doClear(fadeMs)
  if #canvases == 0 then
    activeMode = nil
    stopWatcher()
    return
  end
  local from = currentAlpha
  local lineFrom = (canvases[1] and canvases[1][2].fillColor.alpha) or 0
  animate(fadeMs or CLEAR_FADE_MS, function(t)
    setOverlayAlpha(from * (1 - t))
    for _, c in ipairs(canvases) do
      c[2].fillColor = { white = 1, alpha = lineFrom * (1 - t) }
    end
  end, function()
    deleteCanvases()
    currentAlpha = 0
    activeMode = nil
    stopWatcher()
  end)
end

local function doNotify(text)
  hs.alert.show(text, 3)
end

---------------------------------------------------------------------------
-- Window actions: pure helpers (no hs.* — tested by test_select.lua)
---------------------------------------------------------------------------

function M.titleMatches(title)
  if type(title) ~= "string" or title == "" then return false end
  for _, pat in ipairs(WINDOW.titlePatterns) do
    if title:find(pat, 1, true) then return true end
  end
  return false
end

-- descs: list (front to back) of {id, app, title, standard, visible, minimized, fullscreen}.
-- Returns the first descriptor that may be dismissed, or nil.
function M.selectDismissTarget(descs, amadeusId)
  for _, d in ipairs(descs or {}) do
    local ok = d.standard and d.visible and not d.minimized and not d.fullscreen
      and d.id ~= amadeusId
      and not WINDOW.excludeApps[d.app or ""]
      and not (d.app == "Finder" and (d.title == nil or d.title == ""))
    if ok then return d end
  end
  return nil
end

-- Target frame for window_self. cur/scr/orig are {x,y,w,h}; p = {op, scale, w, h, anchor}.
function M.computeFrame(cur, scr, p, orig)
  local w, h
  if p.op == "reset" then
    if not orig then return nil end
    w, h = orig.w, orig.h
  elseif p.op == "set" then
    w = p.w and scr.w * p.w or cur.w
    h = p.h and scr.h * p.h or cur.h
  else
    local s = tonumber(p.scale) or (p.op == "grow" and 1.25 or 0.8)
    w, h = cur.w * s, cur.h * s
  end
  w = math.max(scr.w * WINDOW.minFrac, math.min(scr.w * WINDOW.maxFrac, w))
  h = math.max(scr.h * WINDOW.minFrac, math.min(scr.h * WINDOW.maxFrac, h))
  local x
  if p.op == "reset" then
    x = orig.x
  elseif p.anchor == "left" then
    x = cur.x
  elseif p.anchor == "right" then
    x = cur.x + cur.w - w
  else
    x = cur.x + (cur.w - w) / 2
  end
  local y = (p.op == "reset") and orig.y or (cur.y + (cur.h - h) / 2)
  x = math.max(scr.x, math.min(scr.x + scr.w - w, x))
  y = math.max(scr.y, math.min(scr.y + scr.h - h, y))
  return { x = math.floor(x + 0.5), y = math.floor(y + 0.5), w = math.floor(w + 0.5), h = math.floor(h + 0.5) }
end

-- x so that only peekPx of the window remain visible at the left edge of its screen.
function M.dismissFrame(f, scr)
  return { x = scr.x - f.w + WINDOW.peekPx, y = f.y, w = f.w, h = f.h }
end

local function easeInOutCubic(t)
  if t < 0.5 then return 4 * t * t * t end
  return 1 - ((-2 * t + 2) ^ 3) / 2
end
local function easeOutCubic(t) return 1 - (1 - t) ^ 3 end
M.easeInOutCubic, M.easeOutCubic = easeInOutCubic, easeOutCubic

---------------------------------------------------------------------------
-- Window actions: hs.window side
---------------------------------------------------------------------------

local winTimers = {}      -- window id -> running timeline (one per window)
local beatTimer = nil
local originalFrame = nil -- Amadeus window frame before the first window_self
local dismissed = {}      -- stack of {id, frame}

local function isBrowser(app)
  for _, n in ipairs(WINDOW.browsers) do if n == app then return true end end
  return false
end

local function findAmadeusWindow()
  for _, w in ipairs(hs.window.orderedWindows()) do
    local app = w:application()
    if app and isBrowser(app:name()) and M.titleMatches(w:title()) then return w end
  end
  local front = hs.window.frontmostWindow()
  local app = front and front:application()
  if front and app and isBrowser(app:name()) and M.titleMatches(front:title()) then return front end
  return nil
end

-- ONE easing timeline per window: from -> to over ms, setFrame(rect, 0) each tick.
local function animateFrame(win, to, ms, ease, done)
  local id = win:id()
  if winTimers[id] then winTimers[id]:stop() end
  local from = win:frame()
  local start = hs.timer.secondsSinceEpoch()
  winTimers[id] = hs.timer.doEvery(1 / WINDOW.fps, function()
    local t = math.min(1, (hs.timer.secondsSinceEpoch() - start) * 1000 / ms)
    local k = ease(t)
    win:setFrame(hs.geometry.rect(from.x + (to.x - from.x) * k, from.y + (to.y - from.y) * k,
      from.w + (to.w - from.w) * k, from.h + (to.h - from.h) * k), 0)
    if t >= 1 then
      winTimers[id]:stop(); winTimers[id] = nil
      if done then done() end
    end
  end)
end

local function doWindowSelf(p)
  local win = findAmadeusWindow()
  if not win then return { ok = false, error = "amadeus_window_not_found" } end
  local cur = win:frame()
  local scr = win:screen():frame()
  if not originalFrame then originalFrame = { x = cur.x, y = cur.y, w = cur.w, h = cur.h } end
  local to = M.computeFrame(cur, scr, p, originalFrame)
  if not to then return { ok = false, error = "nothing_to_reset" } end
  animateFrame(win, to, WINDOW.resizeMs, easeInOutCubic)
  if p.op == "reset" then originalFrame = nil end
  return { ok = true, frame = to }
end

local function describe(w, amadeusId)
  local app = w:application()
  return { id = w:id(), app = app and app:name() or "", title = w:title() or "",
           standard = w:isStandard(), visible = w:isVisible(), minimized = w:isMinimized(),
           fullscreen = w:isFullScreen(), win = w }
end

local function doDismiss()
  local amadeus = findAmadeusWindow()
  local descs = {}
  for _, w in ipairs(hs.window.orderedWindows()) do table.insert(descs, describe(w)) end
  local target = M.selectDismissTarget(descs, amadeus and amadeus:id() or nil)
  if not target then return { ok = false, error = "no_window_to_dismiss" } end
  local win = target.win
  local f = win:frame()
  table.insert(dismissed, { id = target.id, frame = { x = f.x, y = f.y, w = f.w, h = f.h } })
  local to = M.dismissFrame(f, win:screen():frame())
  if beatTimer then beatTimer:stop() end
  beatTimer = hs.timer.doAfter(WINDOW.beatMs / 1000, function()
    beatTimer = nil
    animateFrame(win, to, WINDOW.slideMs, easeOutCubic)
  end)
  return { ok = true, app = target.app, title = target.title }
end

local function doRestore()
  local last = table.remove(dismissed)
  if not last then return { ok = false, error = "nothing_to_restore" } end
  local win = hs.window.get(last.id)
  if not win then return { ok = false, error = "window_gone" } end
  animateFrame(win, last.frame, WINDOW.slideMs, easeOutCubic)
  return { ok = true }
end

---------------------------------------------------------------------------
-- HTTP handling
---------------------------------------------------------------------------

local JSON_HEADERS = { ["Content-Type"] = "application/json" }

local function reply(code, tbl)
  return hs.json.encode(tbl), code, JSON_HEADERS
end

local function handleAction(body)
  local ok, msg = pcall(hs.json.decode, body or "")
  if not ok or type(msg) ~= "table" then
    return reply(400, { ok = false, error = "invalid_json" })
  end
  local kind = msg.type
  -- Accept params nested under "params" or at the top level.
  local p = type(msg.params) == "table" and msg.params or msg

  if kind == "dim" then
    local level = clamp(p.level, 0, MAX_DIM)
    if level == nil then return reply(400, { ok = false, error = "bad_level" }) end
    local fade = clamp(p.fade_ms == nil and 0 or p.fade_ms, 0, MAX_FADE_MS)
    if fade == nil then return reply(400, { ok = false, error = "bad_fade_ms" }) end
    doDim(level, fade)
    return reply(200, { ok = true, type = kind, level = level, fade_ms = fade })
  elseif kind == "crt_off" then
    doCrtOff()
    return reply(200, { ok = true, type = kind })
  elseif kind == "clear_overlay" then
    doClear(CLEAR_FADE_MS)
    return reply(200, { ok = true, type = kind })
  elseif kind == "notify" then
    if type(p.text) ~= "string" or p.text == "" then
      return reply(400, { ok = false, error = "bad_text" })
    end
    local text = p.text
    if utf8 and utf8.len(text) and utf8.len(text) > MAX_NOTIFY_CHARS then
      text = text:sub(1, utf8.offset(text, MAX_NOTIFY_CHARS + 1) - 1)
    elseif #text > MAX_NOTIFY_CHARS and not (utf8 and utf8.len(text)) then
      text = text:sub(1, MAX_NOTIFY_CHARS)
    end
    doNotify(text)
    return reply(200, { ok = true, type = kind })
  elseif kind == "window_self" or kind == "dismiss_window" or kind == "window_restore" then
    local r
    if kind == "window_self" then
      local ops = { grow = true, shrink = true, set = true, reset = true }
      local anchors = { center = true, left = true, right = true }
      if not ops[p.op] then return reply(400, { ok = false, error = "bad_op" }) end
      r = doWindowSelf({
        op = p.op,
        scale = p.scale ~= nil and clamp(p.scale, 0.5, 2) or nil,
        w = p.w ~= nil and clamp(p.w, 0.3, 1) or nil,
        h = p.h ~= nil and clamp(p.h, 0.3, 1) or nil,
        anchor = anchors[p.anchor] and p.anchor or "center",
      })
    elseif kind == "dismiss_window" then
      r = doDismiss()
    else
      r = doRestore()
    end
    r.type = kind
    return reply(r.ok and 200 or 409, r)
  end
  return reply(400, { ok = false, error = "unknown_type" })
end

local function onRequest(method, path, headers, body)
  local ok, b, code, h = pcall(function()
    local p = (path or ""):gsub("%?.*$", "")
    if method == "GET" and p == "/ping" then
      return reply(200, { ok = true, version = VERSION })
    elseif method == "POST" and p == "/action" then
      return handleAction(body)
    end
    return reply(404, { ok = false, error = "not_found" })
  end)
  if not ok then
    return hs.json.encode({ ok = false, error = "internal" }), 500, JSON_HEADERS
  end
  return b, code, h
end

---------------------------------------------------------------------------
-- Public API
---------------------------------------------------------------------------

local function panicClear()
  doClear(CLEAR_FADE_MS)
  hs.http.asyncPost(CORE_CLEAR_URL, "{}", { ["Content-Type"] = "application/json" }, function() end)
end

function M.start()
  if server then return M end
  server = hs.httpserver.new(false, false)
  server:setInterface("localhost") -- loopback only
  server:setPort(PORT)
  server:setCallback(onRequest)
  server:start()
  hotkey = hs.hotkey.bind({ "ctrl", "alt", "cmd" }, "L", panicClear)
  restoreHotkey = hs.hotkey.bind({ "ctrl", "alt", "cmd" }, "Z", doRestore)
  return M
end

function M.stop()
  if hotkey then hotkey:delete(); hotkey = nil end
  if restoreHotkey then restoreHotkey:delete(); restoreHotkey = nil end
  if beatTimer then beatTimer:stop(); beatTimer = nil end
  for id, t in pairs(winTimers) do t:stop(); winTimers[id] = nil end
  if server then server:stop(); server = nil end
  stopAnim()
  stopWatcher()
  deleteCanvases()
  currentAlpha = 0
  activeMode = nil
end

return M
