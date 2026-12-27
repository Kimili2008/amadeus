# Amadeus Lock: design spec (v0.5 M3, forced blocking)

Status: draft for the user's review, 2026-12-04 (flow updated same day). Phase 0 spike in progress.
Mockups: `lock-mockups/confirm.png`, `active.png`, `settings-blocking.png`.
Plan references: amadeus-plan-v3.md §7.3, §7.4 (consent rules), §5.6 (audit).

## 1. Decisions made by the user (2026-12-04)

| Topic | Decision |
|---|---|
| Who starts a lock | the user asks ("I want to study" by voice or text), or Kurisu proposes. The user always confirms. The Settings toggle "PROPOSE LOCKS" only turns Kurisu's own proposals off. |
| Confirm | On the confirm card: click OK, or answer by voice. |
| While locked | The window shrinks to the small phone with the countdown. |
| End of a study lock | Kurisu calls the user (the existing incoming-call flow). |
| Study lock | Fixed 2 hours. |
| Sleep lock | Every night 00:00-06:00 local time (The user, 2026-12-05). Off by default: Settings ▸ SLEEP LOCK toggle, turned on by day; read-only while any lock runs. No confirmation each night. Blocks the `sleep` mode of `blocklist.yaml`. The root helper keeps the rule and starts the lock itself, also when the app is not running. Turning it on inside a window applies from the next window. |
| Sleep reminder | If the sleep lock is on, Kurisu calls at 23:30 (existing call flow, rings even with the big window open): her first line says 30 minutes until the sleep lock. Missed works like any missed call. Never twice a night; no catch-up if the app was not running at 23:30. |
| Study lock at 00:00 | The study lock runs to its end, then the sleep lock starts at once with no gap (one state write; hosts and pf rewritten in place) until 06:00. The study-end call still rings; its note says the sleep lock runs until 06:00. |
| End of a sleep lock | 06:00, silent: no call. |
| During a lock | Nothing can be changed or ended until it finishes. |
| Mechanism | Option B: Amadeus's own lock. No third-party app (no SelfControl, no Freedom). |
| Principle | As little extra setup for the user as possible. |
| Blocklist | `blocklist.yaml`: the 17 Freedom categories, domains read from the Freedom dashboard on 2026-12-04, plus UK/China additions. Messaging (WeChat, WhatsApp...) is off by default; the user tells Kurisu to add apps or sites. |

## 2. Non-negotiable safety rules

1. **Hard caps inside the helper**, not only in the UI: a study lock is at most 2 h; a sleep lock always ends at or before 06:00 local time. The helper rejects any request that breaks a cap.
2. **Allow-list in code**, checked before every block is applied: Phone, FaceTime, Messages, Mail, System Settings, Finder, Terminal, Activity Monitor, Amadeus itself, university mail and Canvas domains, Apple update/iCloud domains. A blocklist entry that intersects the allow-list is dropped and logged.
3. **Always unlocks on time.** The helper removes every rule at the end time even if the app or core is not running. On every helper start it checks the state file: if the end time has passed, it cleans up first. A launchd calendar job runs the same cleanup every 5 minutes as a second line.
4. **No stop command exists.** The helper's interface has `start`, `status` and (LOCK3) `sleep_rule`, which only stores the nightly rule and is refused while any lock runs. There is no hidden override.
5. **Honest copy.** The confirm card says exactly what is blocked, for how long, and "cannot be ended early". On a Mac where the user is an admin, no software is 100% unbreakable; the docs say so.
6. **Audit**: every proposal, confirmation, start, block attempt and end is written to `data/audit/actions.jsonl`.
7. **Test with short locks first** (60 s and 5 min) until unlock-on-time is proven, including across a reboot.

## 3. User flow (study, updated 2026-12-04)

1. The user says or types "I want to study" (or Kurisu proposes, if PROPOSE LOCKS is on).
2. Amadeus opens the big window on the **study lock card** (mockup `confirm.png`): 2:00, end time, blocked categories with counts, always-allowed list, the red "cannot be ended early" line. Kurisu says one line asking to confirm.
3. The user confirms in one of two ways:
   - **Click**: OK on the card (the 3 s hold is dropped; a single click is enough).
   - **Voice**: an explicit yes ("yes, lock it", "confirm", "start"). Accepted only while the card is open. Kurisu repeats "2 hours, until HH:MM" and the card shows a 5 s countdown with CANCEL; saying "cancel" or clicking CANCEL stops it. After 5 s the lock starts. Unclear speech never confirms; Kurisu asks again.
   - Declining (CANCEL, NO, "not now", "cancel" during the countdown, closing the card, or 60 s of silence) does nothing: no lock and no study mode (The user, 2026-12-05). Plain study mode only starts when the helper is unreachable.
4. First lock only: macOS asks for the admin password once to install the helper.
5. Lock starts: study mode actions run (Focus, music, courseware) and the window **shrinks to the small phone**, which shows the countdown (mockup `active.png` becomes the small-phone screen). No end button anywhere.
6. End: the helper removes all rules on time, whether or not the app runs. Then Amadeus **calls the user** using the existing call flow (ON CALL screen, red HANG UP). Kurisu says the session is over. Unanswered means a missed call with a notification, as in the current call design. If the app was not running at the end time, the call is placed when it next starts, only if the lock ended within the last 30 min.
7. Sleep lock (LOCK3): the helper starts it from the saved rule (`sleep-rule.json`, set with `sleep_rule` from Settings) at 00:00, or the moment a study / test lock that runs into the window ends (gapless hand-over). No confirmation each night. The 23:30 reminder call comes before it. The small phone shows the countdown titled `SLEEP` (with a decorative lock label). After a reboot inside the window the helper starts or restores it. It ends silently at 06:00: no call. Nothing can end it early, and the rule cannot be turned off while it runs.

## 4. Architecture

```
core (Python :12394)          Amadeus.app (Swift)                 AmadeusLockHelper (root daemon)
  study enter / sleep window  ->  confirm card, click or voice  ->  start(kind, end, lists)  [validates caps]
  Gatekeeper, audit log      <-   lock status via hub SSE        <-  status()                [state file]
                                                                     enforcement loop:
                                                                       - apps: terminate blocked bundle IDs
                                                                       - sites: pf anchor + /etc/hosts section
                                                                     cleanup at end time / on start / launchd job
```

- **Helper**: a small Swift command-line daemon at `/Library/PrivilegedHelperTools/com.kimi.amadeus.lockhelper`, launchd plist in `/Library/LaunchDaemons/` (`RunAtLoad`, `KeepAlive`).
- **Install**: Phase 0 spike decides between (a) `SMAppService.daemon` and (b) a one-time `osascript ... with administrator privileges` that copies the binary and plist and runs `launchctl bootstrap`. (a) may not work with the self-signed "Amadeus Dev" identity; (b) needs no Apple developer account.
- **IPC**: the app talks to the helper over a local Unix socket owned by root, mode 0666, accepting only `start` and `status` JSON messages. The helper re-validates every field.
- **State**: `/Library/Application Support/AmadeusLock/state.json`, owned by root, mode 0644: kind, start, end, resolved lists, list version. The user cannot edit it without sudo.
- **App blocking**: every 2 s, terminate running apps whose bundle ID is on the list (graceful terminate, then force after 3 s). Logged once per app per lock.
- **Website blocking**: a pf anchor with a table of IPs resolved from the blocked domains (re-resolved every 5 min during a lock), plus a marked section in `/etc/hosts` for the same domains. Known DNS-over-HTTPS endpoints are blocked during a lock so browsers fall back to system DNS. Everything is removed at the end.
- **Settings while locked**: lists and the sleep window are read-only while a lock runs; edits made by day apply from the next lock.

## 5. Phases

| Phase | Scope | Done when |
|---|---|---|
| 0 Spike | Install path (a) vs (b) with the "Amadeus Dev" identity; pf anchor add/remove on the user's macOS; hosts edit; DoH list | A 60 s dummy lock installs, blocks one test domain and one test app, and unlocks on time, including after a reboot |
| 1 Apps (soft) | App-side app killer, no root, confirm card UI, Settings page | the user tests a 5 min lock on two apps |
| 2 Helper | Root helper with caps, state, cleanup job, app + site blocking | 5 min locks pass 3 times, one across a reboot; then switch to 2 h |
| 3 Sleep | Nightly 00:00-06:00 lock from saved rules; Gatekeeper late-night calls (light, firm, silent) | One real night |

## 5b. Adding items by voice

The user can say "also block X" or "never block Y". Kurisu proposes the change; it is saved to `blocklist.yaml` after the same click or voice confirmation, and applies from the next lock (never to a running lock).

## 6. Open items for the user

1. Review `blocklist.yaml` (study: 13 categories; sleep: 16; messaging opt-in). Adult list to be filled from a public blocklist in phase 2.
2. Allow-list additions (family apps? specific sites?).
4. **TODO (v0.8):** move the school always-allow list (`university`, `canvas.university`, and the UNIVERSITY / CANVAS chips on the lock card) into user config. The public default hard-codes no school. Until then it is in `blocklist.yaml`, `lockhelper/Sources/Logic.swift` (`AllowList`) and `Sources/LockController.swift` (`allowed`).
3. Mockup feedback: confirm card reworded to be minimal (2026-12-04): no explanatory lines, only the physical CANCEL / OK / LIST keys. See `confirm.png` and `confirm-voice.png`. Mockups to redo in phase 1: click/voice confirm with 5 s countdown, small-phone countdown, end-of-lock call.
