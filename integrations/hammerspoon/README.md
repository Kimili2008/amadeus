# amadeus-hands (Hammerspoon prototype)

A small local HTTP endpoint (`127.0.0.1:12396`, loopback only) that lets Amadeus dim the screen, play a CRT power-off animation, clear the overlay, or show a short notification.

## Load

Add this to `~/.hammerspoon/init.lua`:

```lua
package.path = package.path .. ";" .. os.getenv("HOME") .. "/Developer/amadeus/integrations/hammerspoon/?.lua"
amadeusHands = require("amadeus_hands").start()
```

Then reload the Hammerspoon config. Keep the result in a global so it isn't garbage-collected.

## Test with curl

```sh
curl -s http://127.0.0.1:12396/ping
curl -s -X POST http://127.0.0.1:12396/action -H 'Content-Type: application/json' \
  -d '{"type":"dim","params":{"level":0.5,"fade_ms":1500}}'
curl -s -X POST http://127.0.0.1:12396/action -d '{"type":"crt_off"}'
curl -s -X POST http://127.0.0.1:12396/action -d '{"type":"clear_overlay"}'
curl -s -X POST http://127.0.0.1:12396/action -d '{"type":"notify","params":{"text":"Hello"}}'
```

Parameters are clamped: `level` to 0–0.85, `fade_ms` to 0–5000, and `text` to 80 characters. An unknown `type` returns 400, and any other route returns 404.

**Panic key:** press `ctrl+alt+cmd+L` to clear the overlay locally. It also sends `POST http://127.0.0.1:12394/overlay/clear` to the core.

## Permissions

The overlay actions use only `hs.httpserver`, `hs.canvas`, `hs.alert`, `hs.hotkey`, `hs.screen`, `hs.timer`, `hs.json` and `hs.http`, and need no permission. The overlays don't respond to mouse events, so clicks pass through to the windows below. The window actions below use `hs.window` and need **Accessibility**. Nothing needs Screen Recording or AppleScript.

## Window actions

- `window_self {op: grow|shrink|set|reset, scale, w, h, anchor}` resizes the Amadeus window: a browser window (`WINDOW.browsers`) whose title contains one of `WINDOW.titlePatterns` (default `"Amadeus"`). It's clamped to 30–100% of the screen and kept on screen. The first change remembers the original frame for `reset`. The animation runs on one easeInOutCubic timeline (400 ms, 60 fps). If no window matches, the reply is 409 `{"ok":false,"error":"amadeus_window_not_found"}`.
- `dismiss_window` picks the front-most standard, visible, non-minimised, non-full-screen window that isn't Amadeus, the Finder desktop or system UI. After a 700 ms beat it slides the window left (easeOutCubic, 450 ms) until 40 px remain visible. It never closes or minimises the window.
- `window_restore`, or **ctrl+alt+cmd+Z**, slides the last dismissed window back to its saved frame.

```sh
curl -s -X POST http://127.0.0.1:12396/action -d '{"type":"window_self","params":{"op":"grow"}}'
curl -s -X POST http://127.0.0.1:12396/action -d '{"type":"dismiss_window"}'
curl -s -X POST http://127.0.0.1:12396/action -d '{"type":"window_restore"}'
```

`lua test_select.lua` runs from this directory and tests the pure helpers (target selection, frame maths, easing) without Hammerspoon.

# amadeus_summon (#4 summon HUD hotkey)

A separate module (`amadeus_summon.lua`). Press **ctrl+alt+cmd+A** to summon or dismiss Amadeus. If that combo can't be bound (macOS reserves it, or `hs.hotkey.bind` returns nil), the module logs a warning and binds **ctrl+alt+cmd+K** instead. Edit `M.config` at the top of the file to change either key. Use `amadeusSummon.hotkey()` in the Hammerspoon console to see which combo is active.

Load it next to hands in `~/.hammerspoon/init.lua`:

```lua
amadeusSummon = require("amadeus_summon").start()
```

What a key press does:

1. `POST http://127.0.0.1:12394/hud/toggle` (`hs.http.asyncPost`). The hub flips the HUD state and sends `summon {state}` to the page.
2. If the reply has `"state": "on"`:
   - With `clients == 0` (no page connected), it opens `http://localhost:12393/` with `hs.urlevent.openURL`. It only opens the page in this case, so you don't get duplicate tabs.
   - Otherwise it activates the default `http` handler app, using `hs.urlevent.getDefaultHandler("http")` and `hs.application.launchOrFocusByBundleID`.
3. If the reply has `"state": "off"`, the page plays its power-off and stays black. The browser is **not hidden**, because `hs.application:hide()` sets the Accessibility "hidden" attribute and so needs Accessibility. Hammerspoon doesn't expose the permission-free `NSRunningApplication -hide`.
4. If the hub is down, you see an `hs.alert`: "Amadeus core not running".

You can test the hub side without the key: run `uv run amadeus trigger summon [--state on|off]`, or `curl -X POST http://127.0.0.1:12394/hud/toggle`.

## APIs and permissions (summon)

| API | permission |
|-----|------------|
| `hs.hotkey.bind`, `hs.hotkey.assignable` (Carbon hot keys) | none |
| `hs.http.asyncPost` (loopback HTTP) | none |
| `hs.json`, `hs.timer`, `hs.alert`, `hs.logger` | none |
| `hs.urlevent.openURL`, `hs.urlevent.getDefaultHandler` (Launch Services / NSWorkspace) | none |
| `hs.application.launchOrFocusByBundleID` (NSWorkspace launch/activate) | none |

The module doesn't use `hs.window`, `hs.eventtap`, `hs.axuielement`, `hs.osascript` or AppleScript.

## What full window control would need (not built)

| goal | how | permission |
|------|-----|------------|
| Hide the browser after power-off | `hs.application:hide()` (AX hidden attribute) | Accessibility |
| Raise the specific window that has the Amadeus tab | `hs.window.filter` / `hs.window:focus()` (AX) | Accessibility |
| Move or resize that window, or make it full-screen | `hs.window:setFrame()`, `:setFullScreen()` (AX) | Accessibility |
| Pick the right **tab** (Amadeus may be in a background tab) | AppleScript / JXA to the browser (`hs.osascript`), e.g. Chrome `set active tab index`, Safari `set current tab` | Automation (Apple Events) for that browser; Chrome also needs "Allow JavaScript from Apple Events" only if you run JS in pages |
| Simulate keystrokes (for example, cmd+number to switch tabs) | `hs.eventtap.keyStroke` | Accessibility |
| Read window titles to find the tab without AppleScript | `hs.window` titles (AX); on newer macOS, titles of other apps' windows | Accessibility, sometimes Screen Recording |

Without these, "on" brings the whole browser app forward. The Amadeus tab is only visible if it is the active tab of the front window. If you keep Amadeus in its own window (or as an installed web app with its own bundle ID, which you can set as `M.config.focusBundleID`), the app-level focus is enough.
