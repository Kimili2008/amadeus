# M0 done-when (v0.5 plan, section 4) - status 2026-12-03

Legend: **done** = verified here; **partial** = built/measured in part; **needs Kimi** = needs a person at the Mac
(voice, clicks, Finder, TCC dialogs). Nothing below launched or quit Amadeus.app, or restarted any service.

| # | Criterion | Status | Who runs it |
|---|-----------|--------|-------------|
| 1 | Finder double-click -> pet within 60 s; one sentence, hear an answer | needs Kimi | Kimi |
| 2 | Second launch does not ask for the microphone again | partial (blocked on stable signing) | Kimi (one command, below) |
| 3 | After Cmd+Q, every service the app started is gone; attached services are untouched (reworded, option b, decided by Kimi 2026-12-03) | decided - see below | Kimi |
| 4 | Click on empty area next to the pet hits the window underneath | partial | Kimi |
| 5 | Baseline script prints end-of-speech -> first-audio; shell vs browser differ <= 300 ms | partial (script done, A/B run needed) | Kimi |
| 6 | Shell + backend memory; fallback if > 200 MB above browser setup | partial (backend measured, shell not running) | Kimi |
| 7 | 5 spoken English actions (push away, shrink, grow, dim, restore); >= 4 correct | needs Kimi | Kimi |

## 1. Finder launch, first answer within 60 s

- Evidence: `macapp/build.sh` builds and signs the app (ad-hoc): `codesign -dv` gives `Identifier=com.kimi.amadeus`,
  `flags=0x10002(adhoc,runtime)`, `Signature=adhoc`; `plutil -lint` is OK for Info.plist (built and source) and the
  entitlements. The supervisor attaches to running services or starts `start-all.sh`; the companion shows a
  CONNECTING placeholder until :12393 answers.
- Kimi: quit any running services first if you want a cold-start number, then double-click `Amadeus.app` in Finder,
  start a stopwatch, say one sentence. Pass = pet visible and an audible answer within 60 s.

## 2. Second launch does not ask for the microphone

- Ad-hoc signatures change on every rebuild, so TCC forgets the grant after each build (seen in earlier tests:
  the mic prompt came back after a re-sign). Two launches of the *same* build should already keep it.
- `security find-identity -v -p codesigning` currently reports **0 valid identities**, so no stable identity exists yet.
- `scripts/make-dev-cert.sh` review (not run):
  - `openssl` creates key + self-signed cert (codeSigning EKU) non-interactively; the .p12 password is a generated
    throwaway, not a secret, and the temp dir is deleted on exit.
  - `security import ... -T /usr/bin/codesign`: no prompt if the login keychain is unlocked (normal GUI session).
    On recent macOS the first `codesign` with the new key may still show a keychain dialog
    ("codesign wants to use key ..."): click **Always Allow** once.
  - `security add-trusted-cert -r trustRoot -p codeSign -k login.keychain-db`: changing user trust settings always
    asks for authorization - a **GUI password dialog** (or a terminal password prompt). It must be run from a
    logged-in GUI session, not over SSH.
  - Idempotent: exits early if "Amadeus Dev" already exists.
- Kimi, one line (Terminal on the Mac):

  ```
  cd ~/Developer/amadeus/macapp && ./scripts/make-dev-cert.sh && AMADEUS_SIGN_ID="Amadeus Dev" ./build.sh
  ```

  Then launch once, allow the mic, quit, rebuild with the same command's second half, launch again: no prompt = pass.

## 3. Ports free after Cmd+Q - DECIDED: option (b)

The plan expects `lsof -i :12393 -i :12394` to print nothing after Cmd+Q. The app does something else on purpose:
on launch it probes :12393/:12394/:12396 and **attaches** to anything already listening; it only spawns
`start-all.sh` for the services that were down, and on quit it stops only those **owned** children
(`applicationWillTerminate`: "stopping owned children (attached units and Hammerspoon are left running)").
Today the services were started outside the app (`uv run amadeus run`, `run_server_amadeus.py`), so after Cmd+Q
the ports would still be open and the criterion would fail even though the app behaves as designed.
(:12396 is Hammerspoon and is never stopped; the criterion does not include it.)

Options:

- **(a) Setting "Stop services on quit" (default off).** When on, quit also stops attached OLV/core
  (SIGTERM by listening PID, found via the port). Simple to explain; risky when services run in a terminal
  you are watching or for other clients (the browser tab), and the app would kill processes it did not start.
- **(b) App owns only what it started (current behaviour).** Predictable and safe; criterion 3 holds whenever
  the app did the starting (the normal Finder / login-item case) and is reworded to
  "after Cmd+Q, every service the app started is gone; attached services are untouched".
- **(c) Launched from Finder => own and stop on quit.** Decide by launch context. Hard to detect reliably
  (Finder, `open`, Login Items and Dock all come through launchd), and it still kills services started elsewhere.

How to tell owned vs attached:
- In the app: each unit in the state/Settings SERVICES table has `owned: true|false` (state `running` vs
  `attached`); app.log has `started start-all.sh pid N (own process group); owns [core, olv]`.
- From a shell: an owned service's process group is the `start-all.sh` PID the app spawned
  (`ps -o pid,pgid,ppid,command -p $(lsof -t -iTCP:12393 -sTCP:LISTEN)`); attached ones have an unrelated
  group/parent (e.g. a Terminal shell or `uv run`).

**Recommendation: (b)**, reword criterion 3 as above, and test it as Kimi: stop the terminal-started services,
launch the app from Finder (it then owns OLV + core), Cmd+Q, run `lsof -i :12393 -i :12394` -> expect nothing.
Add (a) later only if attaching turns out to be the common case.

## 4. Click-through next to the pet

- Evidence: `window.ignoresMouseEvents` toggled by Ctrl+Opt+T / menu / JS bridge; mini mode reports the interactive
  rects of the phone and switches to pass-through elsewhere (earlier test: rects reported, `ignoresMouse=true` with the
  cursor elsewhere). The real hover/click pass-through was never exercised with a physical cursor.
- Kimi: put a Finder window behind the pet, click the transparent area next to her -> the Finder window should
  activate; click the pet -> the app should react.

## 5. Latency baseline

- Script: `macapp/scripts/latency_baseline.py` (stdlib). Parses `LATENCY ... (ms from mic-audio-end)` lines from
  `~/Developer/kurisu-tts/logs/olv.log`, prints count / median / p90 / min / max per field, and the headline
  "end of speech -> first audio" = `sent1` (first audio chunk sent to the client; `tts1` if missing).
- Existing log (415 turns, 2026-12-01 .. 2026-12-03, both clients mixed):

  | field | count | median | p90 |
  |-------|------:|-------:|----:|
  | asr | 415 | 7 | 517 |
  | llm_ttft | 412 | 861 | 1501 |
  | clause1 | 412 | 954 | 1607 |
  | pcm1 | 341 | 1776 | 2488 |
  | tts1 | 412 | 1843 | 4928 |
  | sent1 (headline) | 415 | **1847** | **4945** |

  Last 60 turns (since 2026-12-03 20:30, current config): sent1 median **1766 ms**, p90 **2318 ms**
  (llm_ttft 750 / 980). Earlier 355 turns: median 1872, p90 5428 (older config with filler audio, so not comparable).
- Client marker: none. The LATENCY line has no client field; OLV logs only uvicorn's
  `127.0.0.1:PORT - "WebSocket /client-ws" [accepted]` and `Client <uuid> disconnected`, no User-Agent; the app does
  not set a custom WKWebView user agent. So browser vs app must be separated by time window:

  ```
  python3 macapp/scripts/latency_baseline.py \
    --window browser="2026-12-04 10:00,2026-12-04 10:15" \
    --window app="2026-12-04 10:20,2026-12-04 10:35" --threshold 300
  ```
  It prints both tables and `app - browser median sent1: +N ms -> PASS|FAIL` (exit 1 on FAIL). Also `--since/--until/--label/--last N`.
  Kimi: run ~15 turns browser-only (app quit), then ~15 turns app-only (browser tab closed), same sentences.
- Proposed marker (not implemented, needs an OLV patch): in `routes.py` `/client-ws`, log
  `websocket.headers.get("user-agent")` with `client_uid` on connect; in `utils/latency.report()`, append
  `client=<uid>`; and in the app set `webView.applicationNameForUserAgent = "AmadeusApp/<version>"`. The script
  could then group by client with no time windows.

## 6. Memory

Measured with `footprint` (phys_footprint) at 2026-12-03 ~23:15, idle:

| process | PID | footprint (peak) |
|---------|-----|------------------|
| OLV `run_server_amadeus.py` (:12393) | 34265 | 704 MB (993 MB) |
| core `amadeus run` (:12394) | 34263 | 48 MB |
| second `amadeus run` (not listening; possibly a duplicate) | 34264 | 48 MB |
| Hammerspoon (hands, :12396) | 1519 | 29 MB (194 MB) |
| **backend total** | | **829 MB** |

- The Amadeus app was **not running**, so the shell (app + WebContent + GPU + Networking) could not be measured.
  The WebKit XPC helpers alive now (ppid 1) started at 03:01, 11:17, 12:05 and 20:38, none together with an
  Amadeus launch; they belong to Safari / other WebKit clients. Attribution by start time is a heuristic: the
  GPU and Networking services can be shared by several WebKit clients in the same session.
- Chrome was not running, so no browser comparison.
- Kimi: (1) app setup: launch the app, talk once, wait 1 min, then
  `ps -axo pid,ppid,lstart,command | grep -E "Amadeus.app|com.apple.WebKit"` and take the WebKit helpers started
  within a few seconds of Amadeus; `footprint <app pid> <helper pids>`, or read the "Memory" column in Activity Monitor
  for Amadeus plus those helpers. (2) browser setup: app quit, Chrome with one tab on localhost:12393; in Chrome's
  Task Manager (Window > Task Manager) or Activity Monitor, sum the tab's renderer + GPU process + Browser process
  share. Backend (829 MB) is the same in both setups, so compare shell vs browser only; fallback if shell > browser + 200 MB.
- Side note: the two `amadeus run` processes (34263, 34264) look like a duplicate core start; only one listens.

## 7. Five spoken actions

- Needs Kimi: with hands running and Accessibility granted, say in English: "push the window away", "make it
  smaller", "make it bigger", "dim the screen", "restore". Pass = >= 4 executed correctly. Note the result per
  phrase (and the OLV log line) here.
