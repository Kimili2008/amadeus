# OLV Frontend UI Enhancements

Companion UI enhancements for the Open-LLM-VTuber (`olv/frontend/`) stage, kept outside `macapp/Resources/ui/` so they remain completely independent from any `settings.html` / `menu.html` / background UI updates.

## Contents

- `amadeus-resize.css`: Horizontal 3-pane layout rules (including compact rules below Chakra's `768px` breakpoint), draggable splitter handles, compact sidebar controls, solo-stage styling, and clasp-flash animations.
- `amadeus-resize.js`:
  - Responsive 3-pane width solver (`localStorage`-persisted splitters + double-click reset).
  - Aspect-ratio adaptive Live2D model framing (patches `LAppLive2DManager.prototype.onUpdate` and removes CSS `scale(1.1)` distortion so the character maintains stable visual area in wide, narrow, and small windows).
  - Standalone character-stage pop-out toggle (`.amd-solo-btn`) synchronized with `amadeus-phone.js` 3-clasp hinge `unlatch("R")` / `latch("R")` animations and the `setStageSolo` desktop window command. In the Windows shell the stage becomes a frameless window (drag the title bar, with the usual Windows snapping; double-click it to maximize; resize at the edges; F11 or the corner button for full screen); below about 340 x 520 px the dialogue box is hidden.
- `amadeus-float-win.js`: Windows shell only. Mini mode shows the phone alone on the desktop: it reports the phone outline to `winapp/desktop/amadeus_desktop/float_window.py`, which cuts and moves the window. Does nothing in a plain browser.
- `amadeus-phone-integration.patch`: Hooks in `amadeus-ui/phone/amadeus-phone.js` and `index.html` (includes: the green CALL key leaves mini mode instead of a double-click).

## How to Apply to Open-LLM-VTuber

1. Copy `amadeus-resize.css` and `amadeus-resize.js` into `<olv>/frontend/amadeus-ui/`, and `amadeus-float-win.js` into `<olv>/frontend/amadeus-ui/phone/`.
2. Apply `amadeus-phone-integration.patch` inside `<olv>/frontend/` (or inspect and merge the hunks into `amadeus-ui/phone/amadeus-phone.js` and `index.html`).
3. Verify no changes touch `macapp/Resources/ui/{b.css,menu.html,settings.html,connecting.html,permissions.html}`.
