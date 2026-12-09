# Amadeus Technical Implementation Plan (v4: student product edition)

Revision date: 2026-12-05 · Supersedes: v3 (`amadeus-plan-v3.md`, 2026-12-01), which stays in the repo as history · Companion documents: `MEMORY-TOOLS-PROPOSAL.md` and `LOCK-SPEC.md` in the private app folder, and the product document v4 (private)

> **Reading conventions**
> - v4 records a change of direction: Amadeus moves from a personal fan project to a **product for students**, with the Steins;Gate theme turned into an optional plugin. Sections that v4 does not rewrite stay in force from v3 and are cited as "v3 §n".
> - Facts about external products (Steam, Live2D, desktop frameworks) were checked on the web on 2026-12-05; the URL follows each claim and is repeated in §14.
> - Status lines ("built", "tested") describe the user's Mac as of 2026-12-05.

---

## 1. Conclusions and changes from v3

### 1.1 Conclusions

1. **Positioning.** Amadeus is a desktop study companion for students. It remembers how the student learns, where they get stuck, and helps them protect study time. The flagship stays **thinking diagnosis** (v3 §10.1, kept in §8 below).
2. **Route.** The self-built core (v3 Option 3) moves forward from "after v0.5" to **v0.8**, and is merged with the plugin work: memory, tools and permissions, the Gatekeeper and the plugin loader live in one codebase. OLV becomes a transition layer and is removed once the voice pipeline stands on its own.
3. **Plugins.** Character and skin (avatar, voice, persona, theme, sounds) become plugins. The default character is original and owned by the project. **Steins;Gate is never shipped**; it can exist only as a personal, user-made plugin (§9.4).
4. **Hard-coded on purpose.** Locks, scheduled calls and the Gatekeeper stay deterministic code. Anything that must happen on time, or must never happen, is not left to the model.
5. **Distribution.** Mac first, as one double-click app; Steam later, with the Workshop for plugins; Windows after the Mac release.

### 1.2 Change table relative to v3

| Item | v3 | v4 | Where |
|---|---|---|---|
| Audience | the user only, fan project | Students; the user is user zero | §2 |
| Version plan | v0.1 → v0.5 (incl. Dispatcher) → v1.0 | v0.1 → v0.5 (no Dispatcher) → **v0.8 own core + plugins** → v1.0 student beta → v1.x public release | §13 |
| Brain | OLV until after v0.5, then own harness | Own core is the v0.8 main line; OLV kept only as a fallback until milestone 8.5 | §4 |
| UI | OLV frontend `amadeus-ui` inside the app's WKWebView | The app's own web UI, styled only through theme variables | §4.3 |
| Forced blocking | SelfControl CLI for websites, soft app killer, Jomo on iPhone | **Own root lock helper, built and tested**: hosts + pf, app killer, reboot-safe, no stop command, study and nightly sleep locks | §3.2 |
| Lock confirmation | Button or typed phrase; spoken "yeah" not accepted | Click OK, or an explicit spoken "confirm" while the card is open, then a 5 s countdown that "cancel" stops; unclear speech never confirms | §3.2 |
| Late-night reminders | Gentle, firmer, silent after 00:30 | Built as calls: about 00:00 and about 15 min later, times jittered nightly, only when the user is active, none after 00:35 | §3.2 |
| Memory | "Readable Markdown" (principle only) | Specified: per-subject Markdown files, explicit remember / forget, automatic write pass, daily summary, per-turn injection with a cap | §6 |
| Tools | MCP servers per capability | Typed tool registry with three tiers, confirm card, untrusted-content rule, audit; MCP servers can still sit behind it | §7 |
| Dispatcher | v0.5 priority (3) | Moved to v1.x; v3 §6 design unchanged | §11 |
| Copyright | "Personal use; public version switches to an original character" | Explicit policy: no Steins;Gate assets, names, music or cloned voice in anything public; product renamed before release | §9.4 |

---

## 2. Product and goals

- **Who it is for.** First: University students in maths-heavy subjects who study on their own Mac and get distracted easily. Later: secondary-school and exam students, and other subjects (they need their own diagnosis design).
- **What makes it different.** Chat assistants start from zero each time and answer only the question in front of them. Focus apps only block. Amadeus keeps a long-term picture of the student's courses, homework and solving habits, points out repeated thinking errors, and combines blocking, reminders, calendar and tutoring in one character.
- **Killer feature.** Memory that measurably improves learning: thinking diagnosis feeding a learning record that changes what the companion does next time (§8). "Feels human" means consistent, remembers, cares without nagging; it serves learning and is not a goal on its own.
- **Core vs plugin.** The core decides **what happens**; a plugin decides **how it looks and sounds** (§5). Switching plugins never changes features or user data.
- **Non-goals (unchanged from v3 §2.2 unless noted).** No keyboard and mouse GUI control; no always-on microphone or camera; no sending messages, paying or permanently deleting on the user's behalf; no real-time video avatar.

---

## 3. Status of v0.5 (as of 2026-12-05)

### 3.1 Running architecture

| Piece | Where | Role |
|---|---|---|
| OLV | `:12393`, local fork | Voice loop (ASR, LLM agent, TTS), Live2D, web UI including the phone UI |
| Amadeus core | `:12394`, this repo (`core/`) | Event pipeline, Gatekeeper, hub (SSE + routes), study and lock flows, audit log |
| Hands | `:12396`, Hammerspoon | Small desktop actions (dim, notify) |
| Amadeus.app | Swift/AppKit + WKWebView (private build; public copy in `macapp/`) | Menu bar, windows (big view and mini phone), calls, EventKit calendar read, supervisor |
| Lock helper | Root LaunchDaemon (private build) | Enforces study and sleep locks |

### 3.2 Built features

- **Study mode** via the bundled "Amadeus Focus" Shortcut (`study` / `sleep` / `off`), with the `shortcuts` CLI limits from v3 §7.1 (non-interactive Shortcut, timeout, process-group kill).
- **Study lock.** "I want to study" opens a lock card: 2 hours, end time, blocked categories with counts, always-allowed apps, "cannot be ended early". Confirm by click, or by an explicit spoken yes while the card is open, followed by a 5 s spoken and on-screen countdown that "cancel" stops. Declining does nothing (no lock, no study mode). During the lock the window shrinks to the mini phone countdown; at the end the companion rings a call.
- **Sleep lock.** Optional, off by default, every night 00:00-06:00 local, owned by the helper so it runs even when the app is closed. A study lock running at midnight hands over to the sleep lock with no gap. A reminder call rings 24-36 min before (jittered). No call at 06:00.
- **Late-night calls.** If the user is active at the computer after midnight: call 1 at a random time in 23:58-00:06, call 2 about 11-19 min later and only before 00:35, then silence. Skipped (not delayed) when the user is inactive.
- **Lock helper design** (replaces the SelfControl plan of v3 §7.4a):
  - Unix socket with `status`, `start` and `sleep_rule` only. **There is no stop command.** `sleep_rule` is refused while any lock runs.
  - Caps enforced in the helper: test 10 min, study 2 h, sleep ends by the next 06:00 and within 8 h. A hard-coded always-allow list (school, Apple, the app itself, phone and FaceTime) wins over any request.
  - Websites: a marked `/etc/hosts` section plus a pf anchor with resolved IPs (saved in the state file so they apply at once after a reboot; lookups retry every 10 s until they succeed). Apps: killed by bundle ID every 2 s.
  - Always unlocks on time: at the end time, on daemon start, and from a 60 s launchd cleanup job.
  - Honest limit: an admin who is determined can still undo it; the product says "cannot be ended early", not "impossible to bypass".
- **Calendar read** (EventKit), **web search**, **proactive speech through the Gatekeeper** (OLV idle speech default raised to 1 hour), **call UI** on the mini phone.
- **Public source:** the app copy in `macapp/` (English labels only, no Steins;Gate assets) and the lock helper source in `macapp/lockhelper/`.

### 3.3 v0.5 close-out

Done: late-night calls tested on 2026-12-06 (call 2 rang at the planned 00:16:43 and was answered), idle speech default 1 hour, `macapp/` synced. Remaining: study-to-sleep hand-over test, reboot during a lock, a v0.5 close-out note. By the user's decision M2 (briefing, calendar writes) and M4 (Dispatcher) are not part of v0.5. Clickable search sources move to the v0.8 UI.

---

## 4. Target architecture (v0.8)

### 4.1 Overview

```
 UI shell (Mac: Swift + WKWebView; Windows: later)
   └─ web UI (chat, lock card, calls, settings), styled by theme variables
          │ events and commands (localhost)
 Own core (Python, local)
   ├─ conversation loop: assemble context → call model → parse tool calls → run → loop
   ├─ long-term memory (Markdown files)
   ├─ tools and permissions (tiers, confirm card, audit)
   └─ Gatekeeper and plugin loader
          │                         │
 lock helper (root, per platform)   cloud services (LLM, TTS, ASR)
 plugin packages (avatar, voice, persona, theme, sounds) → loaded by core and UI
```

### 4.2 Own core

- One process, the existing `core/` package grown into the brain. It owns the conversation loop that OLV's `basic_memory_agent` owns today.
- **Context assembly per turn:** persona (from the active plugin), memory block (§6), agenda, lock and study state, recent turns. Each block has a token cap.
- **Tool calls** come back in the model's structured output; at most 3 tool steps per turn to keep voice replies fast (§7).
- **Model:** stays on OpenRouter (currently gemini flash-lite) behind the existing pluggable LLM layer; no stronger model for multi-tool turns until the user agrees.
- Existing flows (study, locks, calls, search, agenda) are **moved, not rewritten**.

### 4.3 UI

- The web UI moves out of the OLV frontend into the app bundle. Every colour, font, radius and the phone-shell look come from theme variables supplied by the active plugin.
- Default look: light, generous spacing, rounded, system fonts, close to Apple's own apps and the Claude app. The current B "Phone LCD" look becomes the Steins;Gate plugin's theme.
- Mockups first for every screen (main window, mini window, lock card, call), approved by the user before code.

### 4.4 Voice pipeline (milestone 8.5)

- ASR: system speech recognition or a cloud service, so no local model stays resident on an 8 GB machine.
- TTS: the core calls the cloud TTS directly; the voice is chosen by the plugin.
- When this works, OLV is no longer started.

### 4.5 Shells per platform

- **Mac:** keep the Swift shell; system integration (menu bar, hotkeys, EventKit, calls) lives there.
- **Windows (after the Mac release):** reuse the web UI. Candidates are Tauri or a thin native shell. Electron bundles Chromium; one benchmark measured an Electron demo at 409 MB of memory against 172 MB for Tauri ([DEV](https://dev.to/gethopp/tauri-vs-electron-performance-bundle-size-and-the-real-trade-offs-1el4)). On Windows, Tauri uses WebView2, which is itself Chromium-based ([Better Stack](https://betterstack.com/community/guides/scaling-nodejs/electron-desktop-architecture/)), so measure before choosing.
- The lock helper is rewritten per platform (a Windows service with its own blocking and app-kill APIs).

---

## 5. Plugin format (draft)

A plugin is a folder (later a Workshop item) with a manifest and assets. **Plugins are data only in v0.8: no executable code**, so installing a plugin cannot run anything on the user's machine.

| Field | Content |
|---|---|
| `id`, `name`, `version`, `author` | Identity |
| `persona` | Name of the character, system prompt, example lines, reply language(s), subtitle rule, character rules (for example "never address the user by name") |
| `avatar` | Type (`sprites` in v0.8: expression images plus simple CSS animation; `live2d` later, see §9.3) and assets, mapped to the core's emotion tags |
| `voice` | TTS provider and voice id |
| `theme` | Theme variables for the web UI (colours, fonts, radii, shell style) |
| `sounds` | Ringtone, notification and UI sounds |
| `strings` | Optional fixed lines (lock confirmation, call openers) in the persona's voice |

Rules: the core validates every manifest; persona rules apply on top of, never instead of, the core's safety rules (permission tiers, honesty about locks, the Gatekeeper). The default character ships as a built-in plugin. A plugin that fails validation is not loaded and the default is used.

---

## 6. Long-term memory (milestone 8.1)

Specified in `MEMORY-TOOLS-PROPOSAL.md` §2 and approved by the user on 2026-12-05. Summary:

- **Storage:** Markdown files under `data/memory/` (gitignored), one subject per file (`profile.md`, `preferences.md`, `people/`, `courses/`, `projects/`, `days/`), each with a one-line description and aliases.
- **Writing:** explicit "remember" / "forget" at once; an automatic pass after 10 quiet minutes that keeps only facts the user stated and that will still matter in a month; a daily summary from the audit log. Never stored: passwords, card or ID numbers; sensitive details only on an explicit "remember".
- **Reading:** every turn gets profile, preferences and the index; up to 3 more files by keyword and alias match; a cap of about 1,500 tokens; no extra LLM call.
- **Privacy:** files stay on the device; the snippets sent with a turn go to the cloud LLM, which the first-run privacy screen states plainly.

---

## 7. Tools and permissions (milestone 8.3)

Specified in `MEMORY-TOOLS-PROPOSAL.md` §3. v3 §5 (file sandbox, delete = Trash, batch plans, screen privacy, web content is data, audit) stays in force and is enforced by this layer.

| Tier | Behaviour | Examples |
|---|---|---|
| read | runs at once, audited | calendar.read, file.search / read in allowed folders, memory.read, web.search, lock.status |
| confirm | confirm card first | calendar.add, blocklist.add (from the next lock), file.move / trash, note.write, dispatch.task |
| forbidden | refused and logged | outside allowed folders, permanent delete, emptying the Trash, ending a lock, messaging other people, payments |

- **Allowed folders (The user, 2026-12-05):** Desktop, Downloads, the Amadeus workspace, the course materials folder.
- **Untrusted-content rule:** in a turn that read web pages, files or task output, a confirm-tier call needs a click, not voice.
- **No raw shell** for the voice model. Running commands goes through the Dispatcher (§11).

---

## 8. Thinking diagnosis (v1.0)

The v3 §10.1 design is kept in full: think-aloud recordings plus photos of handwritten work, compared with the official solution; a process timeline in Schoenfeld episodes; metacognitive critical moments cited from the transcript; categories discovered by the model, versioned, confirmed by facts not labels; coaching of habits, not shortcuts; two-weekly statistics; anti-sycophancy rules.

v4 changes only the plan around it:

1. **Calibration first (1.1):** 20-30 problems the user has already judged, to check that the model's reading of a solving process matches hers; freeze the first category table.
2. **Self-test (1.2):** one course (engineering maths) for 4-8 weeks. **Success measure:** the most common metacognitive problems become less frequent (this replaces "error recurrence rate", which is too narrow and too early).
3. **Memory link:** every diagnosis is written to the learning record (§6), so the next session can warn before the same habit appears again.

---

## 9. Packaging, distribution and licensing

### 9.1 Mac app

- One app bundle with the core runtime embedded; no Python, uv or terminal for the user.
- The lock helper installs on the first lock with one system authorization prompt (SMAppService or a one-time privileged install; decide in milestone 1.4). The dev scripts `install-dev.sh` / `uninstall-dev.sh` are removed before release.
- Signed and notarized for distribution outside the developer's machine.
- Default services and a free quota built in; advanced users may enter their own key.

### 9.2 Steam

- The Steam Direct fee is $100 per app, recoupable ([Steamworks](https://partner.steamgames.com/doc/gettingstarted/appfee)); Valve's standard share is 30% ([Summer Engine](https://www.summerengine.com/blog/how-to-publish-game-on-steam)).
- Plugins via Steam Workshop use the `ISteamUGC` API of the Steamworks SDK, which supports applications as well as games ([Workshop implementation guide](https://partner.steamgames.com/doc/features/workshop/implementation)). Local import comes first; the Workshop opens later.
- A comparable model exists: Desktop Mate is free with an original default character and sells character add-ons ([Steam](https://store.steampowered.com/app/3301060/Desktop_Mate/)).
- Business model (The user, 2026-12-05): free quota plus subscription. Per-user daily cloud cost is measured before v1.0.

### 9.3 Live2D

Individuals and businesses with annual sales under 10 million yen are exempt from the Cubism SDK release licence, **but the exemption does not apply to works with "Expandable Applications" such as avatar systems** ([Live2D help](https://help.live2d.com/en/?p=2558)). A plugin system that loads user-supplied Live2D models is likely to count. Therefore the default avatar does not use Live2D, and Live2D plugin support waits until the licence route is confirmed with Live2D.

### 9.4 Steins;Gate and intellectual property

- **Policy:** the product, its store page and its promotion contain no Steins;Gate assets, names, music or cloned voices.
- The rights are held jointly (5pb./MAGES. and Nitroplus) and even the English publisher described licensing as complicated ([Siliconera](https://www.siliconera.com/why-isnt-steinsgate-available-on-steam/)). MAGES. has banned streams and gameplay videos for STEINS;GATE RE:BOOT, and a creator in Japan received a suspended prison sentence and a fine for uploading edited Steins;Gate video without permission ([AUTOMATON](https://automaton-media.com/en/news/steinsgate-reboot-developers-announce-full-ban-on-streaming-and-uploading-gameplay-footage/)).
- **Rename** before public release: "Amadeus" is the name of the AI system in Steins;Gate 0. The working name stays for the private build.
- **No official Steins;Gate plugin.** The plugin format is public; a user may build one for personal use. Workshop rules exclude Steins;Gate material. A cloned voice of a voice actor, and the "Gate of Steiner" ringtone, are never distributed.
- Long term, a licensed collaboration with the rights holder can be discussed once the product has users.
- This is a common-sense assessment, not legal advice; confirm with a lawyer who knows Japanese copyright before release.

---

## 10. Models and cost

v3 §8 stays in force (prices, usage assumptions, worker authentication, cost hard rules). New in v4: memory and persona blocks lengthen every turn, so both have caps (§4.2, §6), and the per-user daily cost under the free quota is measured during the v1.0 beta before pricing the subscription.

---

## 11. Task hub (Dispatcher)

Moved from v0.5 to **v1.x**. The v3 §6 design is unchanged: Claude Code worker first, `plan_only` mode, concurrency 1, own directory, SQLite ledger, stop button; execute mode only after a plan is approved, with an allow-list. The tool `dispatch.task` (§7) is its entry point. Hard rule from v3 kept: it must never crowd out thinking diagnosis.

---

## 12. Risks

| Risk | Level | Mitigation |
|---|---|---|
| The own core takes longer than planned (v3 estimated 4-8 weeks to approach an existing framework's stability) | High | Milestones 8.1-8.5 with gates; OLV kept as fallback until 8.5 |
| Copyright and trademark (Steins;Gate, the name "Amadeus", cloned voice) | High | §9.4 policy; rename; no S;G in anything public |
| Live2D licensing for a plugin system | Medium-high | Default avatar without Live2D; confirm the licence before Live2D plugins (§9.3) |
| Installation still too hard for students | High | Gate of milestone 1.4: a clean Mac set up in 10 minutes |
| Cloud cost per free user | Medium-high | Caps on context blocks; measure in the beta; subscription |
| Thinking diagnosis does not help | High | Calibration on 20-30 judged problems; 4-8 week self-test before the beta |
| 8 GB memory (avatar, voice) | Medium | Sprite avatar by default; ASR and TTS in the cloud or the system |
| Prompt injection through web pages, files, plugins | High | Untrusted-content rule; plugins are data only; v3 §5.5 |
| A lock locks out something essential | Medium | Helper caps, hard-coded always-allow list, honest copy, audit (§3.2) |
| Term time leaves little development time | Medium | Push v0.8 during the vacation; the diagnosis self-test doubles as study |
| Windows port cost | Medium | Shared web UI and core; only the shell and the lock helper are per platform |

---

## 13. Roadmap

| Version | Definition | Contents | Gate | Rough time |
|---|---|---|---|---|
| v0.1 | Moves and talks (fan build) | OLV + Kurisu | Done | Done |
| v0.5 | the user's own life secretary | Study and sleep locks, calls, late-night calls, calendar read, search | Late-night calls, hand-over and reboot tests pass | Within 1 week |
| v0.8 | Own core + plugins | 8.1 memory · 8.2 mockups, plugin format, core design · 8.3 own core with tools and permissions · 8.4 UI out of OLV, default and Steins;Gate plugins · 8.5 voice without OLV | Everything works without OLV's brain; switching plugins changes no feature or data | About 6-10 weeks |
| v1.0 | Student beta | 1.1 diagnosis calibration · 1.2 diagnosis self-test · 1.3 startup briefing · 1.4 Mac package · 1.5 name, Steam "coming soon" page, 5-10 student beta | Most common metacognitive problems decrease; a student installs in 10 minutes | About one term |
| v1.x | Public release | Steam (Mac), subscription, Workshop, Windows, Dispatcher | To be set | To be set |

**Checkpoint after 8.3:** if the own core is not clearly better than OLV in daily use, voice stays on OLV for now and the time goes to memory and thinking diagnosis instead of 8.5.

**Learning alongside v0.8:** the study plan in v3 §10.3 (revised 2026-12-05: MCP, streaming, context, errors, permissions, evaluation, weekly deliverables) and [`harness-topic-list.md`](harness-topic-list.md) cover what the own core needs; work through the matching topics before each milestone.

Working method: Claude Code implements each milestone from a brief in an interactive session; the coordinator writes designs, briefs and reviews; the user tests and decides. Every milestone ends with a manual test document and a commit.

---

## 14. Sources (opened 2026-12-05)

- Steamworks, Steam Direct fee: https://partner.steamgames.com/doc/gettingstarted/appfee
- Summer Engine, Steam fee and revenue share: https://www.summerengine.com/blog/how-to-publish-game-on-steam
- Steamworks, Workshop implementation guide: https://partner.steamgames.com/doc/features/workshop/implementation
- Steam, Desktop Mate store page: https://store.steampowered.com/app/3301060/Desktop_Mate/
- Live2D help, SDK release licence and Expandable Applications: https://help.live2d.com/en/?p=2558
- DEV, Tauri vs Electron benchmark: https://dev.to/gethopp/tauri-vs-electron-performance-bundle-size-and-the-real-trade-offs-1el4
- Better Stack, system webviews (WebView2 is Chromium-based): https://betterstack.com/community/guides/scaling-nodejs/electron-desktop-architecture/
- Siliconera, Steins;Gate licensing: https://www.siliconera.com/why-isnt-steinsgate-available-on-steam/
- AUTOMATON, STEINS;GATE RE:BOOT streaming ban and court case: https://automaton-media.com/en/news/steinsgate-reboot-developers-announce-full-ban-on-streaming-and-uploading-gameplay-footage/
- v3 sources (§11 of v3) remain valid for the sections v4 keeps.
