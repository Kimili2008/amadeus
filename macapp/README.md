# Amadeus for macOS (app shell)

A small native macOS app (Swift + AppKit + WKWebView, no Xcode project) that turns the Amadeus
companion into a desktop pet:

- a transparent, click-through window that hosts the companion web UI (`http://localhost:12393`);
- a menu-bar menu and a settings window (local HTML pages in `Resources/ui/`, styled as an amber LCD);
- a first-launch permissions screen (microphone, accessibility, calendars);
- a supervisor that attaches to the backend services (companion :12393, core :12394, hands :12396)
  or starts them through the launcher script if they are not running;
- global hotkeys, a screen dimmer, and a small client for the core hub.

The Python backend lives in the rest of this repository; this folder only contains the shell.

## Layout

```
Sources/            Swift sources (compiled directly with swiftc)
Resources/ui/       local UI pages, bridge.js, b.css and fonts (all SIL OFL, see below)
Info.plist          bundle metadata (__BUILD__ is replaced at build time)
Amadeus.entitlements
build.sh            builds build/Amadeus.app (build/ is output only, gitignored)
scripts/
  make-dev-cert.sh      one-time self-signed code-signing identity (stable TCC grants)
  latency_baseline.py   parses LATENCY lines from the companion log (median / p90 per field)
M0-DONE-WHEN.md     milestone 0 acceptance status
```

## Build

Requirements: macOS 14+, Apple silicon, Xcode Command Line Tools (`xcode-select --install`).

```
cd macapp
./build.sh                 # ad-hoc signed build/Amadeus.app
DEBUG=1 ./build.sh         # -Onone -g
```

The script never launches the app. Open it with `open build/Amadeus.app` or copy it to `/Applications`.

## Private assets (logo)

The original logo artwork is not redistributable and is not part of this repository. Without it,
the permissions and settings pages show a CSS text wordmark ("AMADEUS") instead, and the app uses
the default macOS icon. If you have your own `amadeus-logo.png`, keep it in a directory outside the
repository and let the build copy it into the bundle:

```
AMADEUS_PRIVATE_ASSETS=/path/to/private/ui ./build.sh
```

Every `*.png` / `*.svg` in that directory is copied into `Amadeus.app/Contents/Resources/ui/`
(nothing is written into the source tree). If `amadeus-logo.png` is among them it is also turned
into the app icon. `Resources/ui/amadeus-logo.png` is gitignored as a safety net.

## Signing

By default the app is ad-hoc signed. Ad-hoc signatures change with every build, so macOS forgets
privacy grants (microphone, calendars, accessibility) after each rebuild. For a stable identity,
create a local self-signed certificate once and sign with it:

```
./scripts/make-dev-cert.sh                       # once; imports "Amadeus Dev" into the login keychain
AMADEUS_SIGN_ID="Amadeus Dev" ./build.sh
```

`make-dev-cert.sh` uses `security add-trusted-cert`, which asks for your login password (or shows
an authorization dialog). Remove the identity later with Keychain Access or
`security delete-identity -c "Amadeus Dev" ~/Library/Keychains/login.keychain-db`.

Check a build with `codesign -dv build/Amadeus.app` and `plutil -lint build/Amadeus.app/Contents/Info.plist`.

## Fonts

All bundled fonts are licensed under the SIL Open Font License 1.1:
DotGothic16 (Fontworks), B612 Mono (Airbus / Intactile DESIGN), DSEG7 / DSEG14 Classic (keshikan),
IBM Plex Mono (IBM). Every font stack falls back to the system `monospace` font.
License text: https://openfontlicense.org/open-font-license-official-text/

## Notes

- Bundle identifier and defaults domain: `com.kimi.amadeus`.
- Decorative Japanese labels in the UI are written as `\uXXXX` escapes / `&#x...;` entities so the
  repository stays free of CJK code points (see `tests/test_repo_hygiene.py`).
