# AMA-23 report: "phone call" proactive speech

## What it does
- **Visible, normal mode:** nothing changes. OLV's idle timer sends `ai-speak-signal` and she speaks.
- **Away** (companion hidden, phone in mini mode, or screen locked/asleep): the idle signal is **held back in the page**,
  so there's no voice and no Live2D. The app rings instead: an incoming-call phone (B "Phone LCD" look on a red body,
  "Call from Kurisu.", CONNECT pill) appears top-right below the menu bar, and the ringtone loops.
  - **ANSWER** (CONNECT pill, OK key, softkey, Enter): the ring stops, the companion shows (a hidden window is shown;
    in mini mode the phone goes back to the large layout, so Live2D is visible), and the held signal is sent.
    OLV generates and speaks the proactive line.
  - **DECLINE** (link, left key, Esc): the call window closes, the held line is dropped, and nothing else changes.
  - **SILENCE** (right key, S/M): the ringtone stops but the call keeps showing.
  - **No answer after 37 s** (both ringtones are about 37 s long, so this is one play; shorter files loop): the card
    switches to **MISSED CALL** with the time. It closes after 20 s or when clicked. **CALL BACK** works like
    ANSWER and sends a fresh idle signal.
- **Ring rules** (checked in the app, `CallController`): calls are enabled, ringing is enabled for that reason
  (HIDDEN / MINI / LOCKED), no call is already in progress, the cooldown has passed (default 10 min, 1 to 60), and
  core `GET :12394/study/status` is not `study`/`sleep` (1.5 s timeout; if the core can't be reached she rings anyway
  and the app logs it). When a rule fails, the line is dropped silently.
- **Re-arm:** OLV's idle timer only fires once per entry into IDLE, and a held signal never changes that state. While
  a held line is outstanding, the page script keeps OLV's cadence itself (every `idleSecondsToSpeak`, still 60 s).
  While she's still away it reports again, and the cooldown decides whether to ring. Once she's back and nothing has
  happened, it sends the idle signal OLV would have sent. Any real conversation activity stops the loop.

## Locked screen (decision)
**The call is deferred.** If the screen is locked or the displays are asleep (`com.apple.screenIsLocked`/`Unlocked`,
NSWorkspace screensDidSleep/Wake, willSleep/didWake), she doesn't ring. The call waits, and 2 s after unlock/wake:
- it's dropped if it's older than **10 min**;
- it's dropped if she's visible in normal mode by then (her normal idle talk resumes on its own);
- otherwise it rings, with the note "WHILE YOU WERE AWAY", after the cooldown and Focus checks.

If the screen locks while a call is ringing, the call is pushed back to "deferred" and the cooldown isn't consumed.

## Files
App (`~/Developer/amadeus-app`, mirrored to `~/Developer/amadeus/macapp`):
- `Sources/CallController.swift` (new): presence, lock/sleep observers, ring rules, Focus check, call `NSPanel`
  (360x640, non-activating, top-right inside the visible frame, above the companion's level), `AVAudioPlayer`
  ringtone and preview, ringtone list/picker (`NSOpenPanel`, audio types), state for Settings.
- `Sources/AppController.swift`: wires the controller in, adds Settings commands (`callsEnabled`, `callWhen`,
  `callCooldown`, `ringSet`, `ringStep`, `ringPreview`, `ringChoose`, `ringReveal`, `callTest`), the page command
  `proactiveSuppressed`, and debug hooks `amadeus://callSim` / `amadeus://callTest` (only with `debugHooks`).
- `Sources/Companion.swift`: `setCallPresence`, `callSpeak`, `callDrop`, `exitMini`. Mini on/off now fires `onChange`.
- `Sources/Settings.swift`: `callsEnabled`, `callWhen.{hidden,mini,locked}`, `callCooldownMinutes` (10),
  `ringtone` ("gate-of-steiner.mp3", or an absolute path), `ringtoneDir`.
- `Resources/ui/call.html` (new): ringing, missed and connected states. `settings.html`: BEHAVIOUR (section 3) has a
  new CALLS block: PHONE CALLS, RING WHEN (HIDDEN/MINI/LOCKED), RINGTONE (left/right arrows, PLAY/STOP, CHOOSE FILE...,
  list), FOLDER + REVEAL, CALL COOLDOWN, TEST CALL (rings in 3 s, ignores cooldown and Focus). `bridge.js`: demo data only.

OLV frontend (`~/Developer/Open-LLM-VTuber/frontend`):
- `amadeus-ui/phone/amadeus-call-app.js` (new, app-only: it does nothing without `window.webkit.messageHandlers.amadeus`,
  so the browser is untouched). It wraps the `client-ws` WebSocket send.
- `index.html`: one `<script>` tag after `amadeus-mini-app.js`. To revert, copy `index.html.bak-pre-call` back.

Core: **not touched.** The calendar phone coordinator (`core/phone.py`, `AmadeusPhone.ring`) is untouched and separate.
Out of scope: core-pushed speech via `/amadeus/speak` (calendar reminders, study messages) still plays while she's away.

## Ringtones (private)
Ringtones are loaded at runtime and never bundled or committed. The folder is resolved in this order: defaults key
`ringtoneDir`, then `$AMADEUS_PRIVATE_ASSETS/ringtones` (or `$AMADEUS_PRIVATE_ASSETS`), then
`~/Developer/amadeus-app/private/ringtones`. Audio types: mp3, m4a, aac, wav, aif(f), caf, mp4.
A file chosen outside the folder is stored as an absolute path. `macapp/.gitignore` now has `private/`.
Neither build contains any audio file (checked: `Contents/Resources/ui`).

## Tests
- `./build.sh` (Amadeus Dev) builds and signs both `amadeus-app` and `amadeus/macapp`, with no compiler errors or
  warnings. The app wasn't launched.
- `uv run --no-sync pytest -q tests/test_repo_hygiene.py` (amadeus): 4 passed.
- Headless-Chrome harness for `amadeus-call-app.js` (stub WebSocket + message handler), all passing:
  - visible: the signal passes through;
  - away: the signal is held and `proactiveSuppressed` is posted;
  - `__amdCallSpeak`: the held signal is sent;
  - mini: the signal is held with `mini: true`;
  - re-arm: reports again while away and sends once back;
  - user activity stops the loop.
- Mockups: `call-mockups/call-ringing.png`, `call-missed.png`, `settings-ringtone.png` (the real pages in browser demo mode).

## Relaunch
- Quit and relaunch **Amadeus.app** from `build/Amadeus.app` to pick up the new code. The previous binary was replaced.
- **OLV doesn't need a restart.** The page script is static: reload the companion (Settings > Developer > RELOAD, or ⌘R)
  so `index.html` loads `amadeus-call-app.js`. The app's relaunch reloads it anyway.

## Manual checklist
1. Relaunch the app. Settings > 3 BEHAVIOUR > CALLS shows both ringtones, with GATE-OF-STEINER selected. PLAY previews
   and STOP stops; the left/right arrows switch between ringtones; CHOOSE FILE... accepts another audio file.
2. TEST CALL: about 3 s later the red phone appears top-right, below the menu bar, and the ringtone plays.
   DECLINE closes it and nothing is said.
3. Set the cooldown to 1 min. Hide her (⌃⌥A) and wait for the idle interval (60 s): she rings and Live2D stays hidden.
   ANSWER: she appears and says the line.
4. Mini mode (M): wait 60 s and she rings. ANSWER: the phone goes back to the large layout and she speaks.
5. Let a call ring out: after 37 s you get MISSED CALL with the time, and it closes after 20 s (or click it). CALL BACK speaks.
6. Hide her and lock the screen (⌃⌘Q) for more than 60 s, then unlock: she rings about 2 s later. Locked for more than
   10 min: no call.
7. Study Focus on (`POST :12394/study/enter`), with her hidden: no ring (log: `calls: Focus study`). Exit afterwards.
8. Visible, normal mode: the idle line still plays as before, with no call window.
9. Log lines start with `calls:` in `~/Library/Logs/Amadeus`. Set the cooldown back to 10 min.
