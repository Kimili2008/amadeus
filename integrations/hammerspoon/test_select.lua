-- Plain-Lua tests for the pure window helpers in amadeus_hands.lua (no Hammerspoon needed).
-- Run from this directory:  lua test_select.lua
local dir = (arg and arg[0] or ""):match("^(.*)/") or "."
local M = dofile(dir .. "/amadeus_hands.lua")

local function check(cond, msg) if not cond then error("FAIL: " .. msg, 2) end end
local function win(t)
  local d = { standard = true, visible = true, minimized = false, fullscreen = false, app = "Code", title = "x" }
  for k, v in pairs(t) do d[k] = v end
  return d
end

check(M.titleMatches("Amadeus - Google Chrome"), "title match")
check(not M.titleMatches(""), "empty title")

local list = {
  win({ id = 1, app = "Google Chrome", title = "Amadeus" }),
  win({ id = 2, app = "Finder", title = "" }),
  win({ id = 3, app = "Dock" }),
  win({ id = 4, minimized = true }),
  win({ id = 5, fullscreen = true }),
  win({ id = 6, standard = false }),
  win({ id = 7, visible = false }),
  win({ id = 8, app = "Control Center" }),
  win({ id = 9, app = "Terminal", title = "zsh" }),
}
check(M.selectDismissTarget(list, 1).id == 9, "skips Amadeus, desktop, system UI and hidden windows")
check(M.selectDismissTarget({ list[1] }, 1) == nil, "nothing eligible")
check(M.selectDismissTarget({ win({ id = 10, app = "Finder", title = "Downloads" }) }, 1).id == 10, "Finder window ok")

local scr = { x = 0, y = 25, w = 1000, h = 800 }
local cur = { x = 300, y = 225, w = 400, h = 400 }
local g = M.computeFrame(cur, scr, { op = "grow", scale = 1.25, anchor = "center" })
check(g.w == 500 and g.x == 250, "grow centred")
local big = M.computeFrame(cur, scr, { op = "grow", scale = 2, anchor = "right" })
check(big.h == 800 and big.y == 25 and big.x + big.w <= 1000, "clamped to screen")
local s = M.computeFrame(cur, scr, { op = "shrink", scale = 0.5, anchor = "left" })
check(s.w == 300 and s.x == 300, "min 30% and left anchor")
local r = M.computeFrame(g, scr, { op = "reset" }, cur)
check(r.x == 300 and r.w == 400, "reset to original")
check(M.computeFrame(cur, scr, { op = "reset" }, nil) == nil, "reset without original")
check(M.dismissFrame(cur, scr).x == -360, "40 px peek")
check(M.easeInOutCubic(0.5) == 0.5 and M.easeOutCubic(1) == 1, "easing")
print("test_select.lua: all passed")
