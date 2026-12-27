# Amadeus for macOS (app shell)

A small native macOS app (Swift + AppKit + WKWebView, no Xcode project) that turns the Amadeus
companion into a desktop pet:

- a transparent, click-through window that hosts the companion web UI (`http://127.0.0.1:12394/ui/`);
- a native menu-bar menu, and a settings window (local HTML page in `Resources/ui/`, styled as an amber LCD);
- a first-launch permissions screen (microphone, accessibility, calendars);
- a supervisor that attaches to the core on port 12394 or starts it when needed;
- global hotkeys, a screen dimmer, and a small client for the core hub;
- incoming "phone calls": when the companion is away (hidden, mini mode, screen locked) its idle line
  rings as a call instead of playing out loud;
- the study lock and the nightly sleep lock (confirm card, small-phone countdown, end-of-lock call,
  Settings rows). The blocking itself is done by a separate root helper (see "Lock helper" below);
- late-night "go to sleep" calls around midnight, with times that move a little each night;
- an optional macOS Focus shortcut (Do Not Disturb for study, Sleep for the night).

The Python backend lives in the rest of this repository; this folder only contains the shell.

## Layout

```
Sources/            Swift sources (compiled directly with swiftc)
  LockController.swift, LockHelper.swift   study / sleep lock in the app, client for the helper socket
  NightCalls.swift, NightPlan.swift        late-night calls (NightPlan = pure timing maths)
  FocusShortcut.swift                      offers the Focus shortcut once
Resources/ui/       local UI pages, bridge.js, b.css and fonts (SIL OFL, see Resources/ui/fonts/)
Resources/Amadeus Focus.unsigned.shortcut  source of the Focus shortcut (sign it, see below)
Info.plist          bundle metadata (__BUILD__ is replaced at build time)
Amadeus.entitlements
blocklist.yaml      lock categories, the study / sleep modes and the always-allowed list
LOCK-SPEC.md        design of the lock flow
build.sh            builds build/Amadeus.app (build/ is output only, gitignored)
lockhelper/         the root lock helper (Swift CLI + launchd plists), see "Lock helper"
scripts/
  make-dev-cert.sh      one-time self-signed code-signing identity (stable TCC grants)
```

## Build

Requirements: macOS 14+, Apple silicon, Xcode Command Line Tools (`xcode-select --install`).

```
cd macapp
./build.sh                 # ad-hoc signed build/Amadeus.app
DEBUG=1 ./build.sh         # -Onone -g
```

The script never launches the app. Open it with `open build/Amadeus.app` or copy it to `/Applications`.

## Anagno.app (standalone)

The same sources also build `Anagno.app` (`com.kimi.anagno`), for Macs without this repository, uv or developer tools:

```
./scripts/package-anagno-dmg.sh      # build-anagno/Anagno.app and build-anagno/Anagno-<version>-arm64.dmg
```

- It contains Python 3.11, its packages (`scripts/anagno-requirements.txt`, pinned with hashes), the core, its pages and
  default settings. Only files that git tracks are copied from `core/` and `ui/`.
- It shares nothing with Amadeus.app except the root lock helper. The hub port is 12494, and settings are in the domain
  `com.kimi.anagno`. Config, data, plugins, logs and `keys.env` are in `~/Library/Application Support/Anagno`.
- API keys go into `keys.env` there, then Restart Core in the menu bar. Without a key the app starts, but cannot answer.
- `Sources/Brand.swift` reads the name, port and folders from Info.plist; `build.sh` writes them (`BRAND=anagno`).
- The default signature is ad-hoc, which Gatekeeper blocks on other Macs. For other people, sign and notarize:

```
ANAGNO_SIGN_ID="Developer ID Application: ..." ./scripts/package-anagno-dmg.sh
xcrun notarytool submit build-anagno/Anagno-<version>-arm64.dmg --keychain-profile <profile> --wait
xcrun stapler staple build-anagno/Anagno-<version>-arm64.dmg
```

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

## Focus shortcut (optional)

Study and sleep can switch a macOS Focus through a Shortcuts shortcut. macOS only imports signed
shortcuts, so sign the bundled source once before building:

```
shortcuts sign --mode anyone \
  --input "Resources/Amadeus Focus.unsigned.shortcut" --output "Resources/Amadeus Focus.shortcut"
```

`build.sh` copies the signed file into the app if it exists; without it the app simply never offers it.

## Lock helper (`lockhelper/`)

The study and sleep locks block sites (an `/etc/hosts` section plus a pf anchor) and quit blocked apps.
That needs root, so a small separate daemon does it: `amadeus-lockhelper`, two launchd jobs (the daemon
and a cleanup job). The app talks to it over a local Unix socket (`/var/run/amadeus-lock.sock`) with
three commands: `status`, `start` and `sleep_rule`. There is deliberately no stop command. Hard caps
(study at most 2 h, a sleep lock always ends by 06:00 local time) and the always-allowed list are
checked inside the helper.

**Honest limit:** a running lock cannot be ended early from Amadeus, by the app, by Kurisu, or by any
command. But on a Mac where you are an administrator, no software is unbreakable: an admin can still
undo it (for example with `sudo ./uninstall-dev.sh`, or by editing the system files by hand).

```
cd lockhelper
./build.sh && ./build/amadeus-lockhelper selftest     # no root needed
sudo ./install-dev.sh                                  # development install (only with no lock running)
./build/amadeus-lockhelper status
```

`TEST-LOCK0.md` is the manual test checklist (short test locks, unlock on time, reboot). Without the
helper the app works as before: the lock card does not open and "I want to study" starts plain study mode.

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
Copyright lines and the licence text ship next to the fonts: `Resources/ui/fonts/FONTS.md` and `OFL.txt`.

## Notes

- Bundle identifier and defaults domain: `com.kimi.amadeus`.
- The public copy is English only (`tests/test_repo_hygiene.py`): the decorative Japanese labels of the
  private build are left out here.
- Ringtones, voice, Live2D and the original logo are private assets and never part of this repository
  (`private/` and `Resources/ui/amadeus-logo.png` are gitignored).
- Hidden developer settings (`defaults write com.kimi.amadeus ...`): `lock_test_seconds`,
  `sleep_test_window`, `sleep_reminder_lead_seconds`, `night_test_anchor`, `night_test_scale`.
