# OLV Frontend UI Enhancements

Companion UI enhancements for the Open-LLM-VTuber (`olv/frontend/`) stage, kept outside `macapp/Resources/ui/` so they remain completely independent from any `settings.html` / `menu.html` / background UI updates.

## Contents

- `amadeus-resize.css`: Horizontal 3-pane layout rules (including compact rules below Chakra's `768px` breakpoint), draggable splitter handles, compact sidebar controls, solo-stage styling, and clasp-flash animations.
- `amadeus-resize.js`:
  - Responsive 3-pane width solver (`localStorage`-persisted splitters + double-click reset).
  - Aspect-ratio adaptive Live2D model framing (patches `LAppLive2DManager.prototype.onUpdate` and removes CSS `scale(1.1)` distortion so the character maintains stable visual area in wide, narrow, and small windows).
  - Standalone character-stage pop-out toggle (`.amd-solo-btn`) synchronized with `amadeus-phone.js` 3-clasp hinge `unlatch("R")` / `latch("R")` animations and the `setStageSolo` desktop window command (`window.pywebview.api.send`).
- `amadeus-phone-integration.patch`: Minimal hooks in `amadeus-ui/phone/amadeus-phone.js` and `index.html`.

## How to Apply to Open-LLM-VTuber

1. Copy `amadeus-resize.css` and `amadeus-resize.js` into `<olv>/frontend/amadeus-ui/`.
2. Apply `amadeus-phone-integration.patch` inside `<olv>/frontend/` (or inspect and merge the two hunks into `amadeus-ui/phone/amadeus-phone.js` and `index.html`).
3. Verify no changes touch `macapp/Resources/ui/{b.css,menu.html,settings.html,connecting.html,permissions.html}`.
