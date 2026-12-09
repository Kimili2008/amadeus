# Amadeus development access checklist: permissions, accounts, logins, and keys

Date: 2026-12-01 · Basis: *Amadeus Technical Implementation Plan (Revised Edition v3)* (below, v3) and `claude-chat-context.md`; cross-checked against 4927 and 5252
Purpose: a kickoff checklist for the user—before and after starting work per v3, which accounts, logins, keys, and system permissions to prepare, the minimum extent of each, and how to control risk given that Claude Code on the box is running with `bypassPermissions`.

> **This document contains no secret values.** Credentials on the box are recorded only as present/absent and by variable name or field name; the re-check method is in §5.
> **Stage tags**: `now` = needed before writing code or in week 1; `v0.1` = within weeks 1–4 (including the week-4 spike); `v0.5` = weeks 5–10; `v1.0` = the semester after that.
> **Required / optional**: "required" = without it, the corresponding feature written in v3 cannot be built; "optional" = more convenient or more solid if present, but the plan can still proceed without it.

---

## 1. Conclusions

### 1.1 The box or the Mac: **both are needed; the Mac is required, the box is auxiliary**

- **the user's 8GB MacBook is a required development and runtime venue from week 1.** In weeks 1–2, v3 calls for "getting OLV running → the Kurisu persona → Live2D → 10 minutes of voice chat," plus measuring Trash and Focus Shortcuts. These all depend on a microphone, speakers, macOS TCC permissions, `shortcuts`, and Finder, and **cannot be done on the Linux box**.
- **This Linux box is only suitable for work that is independent of the operating system**: writing and revising the plan, writing pure Python logic and unit tests, using `claude` / `codex` for plans and code review, and organizing and checking licenses of Live2D assets. The box **cannot** be used to accept any Mac-specific feature.
- **Sync channel between the two machines**: a **private GitHub repository** is recommended (§2.A). If the user decides that all code will be written only on the Mac and the box is used only for documents, then GitHub becomes optional.

| Can be done on the box alone | Must be done on the Mac |
|---|---|
| Revising v3; writing design docs and specs (Trash tool spec, ledger table structure) | Running OLV (ASR / TTS / LLM / barge-in / echo cancellation) and actually talking by voice |
| Pure logic and unit tests for the Gatekeeper, debounce, Context Builder, JSON schema validation, `today.json` / the speech log | Live2D desktop-pet mode (transparency, always-on-top, click-through) and verifying expression-mapping effects |
| Dispatcher state machine, SQLite ledger, command-line construction and dangerous-flag filtering (unit tests can use a fake worker) | Microphone permission, actual Edge TTS playback, latency experience |
| Path-check logic (`realpath` vs. the allowlist) for the file tool, and unit tests | Hands-on measurement of `osascript` → Finder `delete` and Homebrew `trash` "Put Back" (v3 §5.2) |
| Writing plans and doing review with `claude -p` / `codex exec`; practicing streaming parsers for `stream-json` / `--json` event streams (v3 §10.3 week-3 exercise) | `shortcuts run`, Focus and cross-device sync, Jomo testing on the iPhone |
| Downloading candidate Live2D models and checking the LICENSE (download assets only; do not run scripts in the repositories) | SelfControl CLI (requires entering an administrator password), the Mac app killer |
| Drafting persona lines and few-shots | `screencapture` screenshots (Screen Recording permission), reading and writing the system calendar |
| | Week-4 spike: re-run `claude --help` / `codex exec --help` on the Mac; with everything turned on, measure memory, cancellation, and approval behavior (v3 §6.7, §10.3) |
| | v1.0 thinking-diagnosis audio and photo capture (recordings must be made on the Mac or a phone) |

> The box has XFCE and `scrot`, so **technically** it could also run OLV's web UI, but it has no microphone or speakers, and doing so would require putting the LLM key on the box. The verification value is low and the risk is high; **not recommended**.

### 1.2 The smallest set to prepare immediately (now)

| # | Item | Where it lives | Required / optional |
|---|---|---|---|
| 1 | **A cloud LLM API key** (per v3, Gemini Flash, i.e. a Google AI Studio / Gemini API key), with a quota or budget cap set | **Mac only** (filled into the OLV config) | **Required** |
| 2 | A development environment on the Mac: Homebrew, Python (or uv), git; installing Homebrew requires entering the administrator password once | Mac | **Required** |
| 3 | **Microphone permission** on the Mac (the system will prompt the first time OLV is run; click Allow) | Mac | **Required** |
| 4 | **Create a private GitHub repository**, and give the box a credential that **can access only this one repository** (a deploy key preferred; a fine-grained PAT second) | the user's GitHub account → the box | Recommended. Required as a sync channel as soon as the box takes part in writing code |
| 5 | Set a git identity on the box (`user.name`, with GitHub's noreply address as the email). This is not a secret, but it is currently unset | The box | Required (provided the box will commit code) |

**Not needed at the now stage**: Anthropic / OpenAI API keys, a search key, ASR or TTS keys, Supabase, Full Disk Access, Accessibility, a classic PAT or the default broad scopes of `gh auth login`, an Apple Developer account. Reasons are in §6.

### 1.3 Standing principles under `bypassPermissions`

Claude Code on the box runs with `bypassPermissions` by default and is allowed WebSearch / WebFetch. Therefore: **anything placed on the box should be treated as something this Claude Code can read, can use, and might also exfiltrate if prompt-injected.** From that, four rules follow:

1. **Put on the box only credentials that are narrow in scope, revocable, and low-impact if leaked**: a single-repo deploy key or fine-grained PAT, or an experiment key with a quota cap.
2. **Never put on the box**: the Mac administrator password, the Apple Account, a full login to the user's primary GitHub account (the default scopes of `gh auth login`), a billing key with no cap, or any copy of Mac-side OAuth credentials.
3. **On the Mac**: do not run Claude Code with `bypassPermissions`. **The terminal app that runs Claude Code / Codex must not hold TCC permissions such as Screen Recording, Automation, or folder access** (concrete practice is in §2.E). Full Disk Access is never granted.
4. **Credentials do not go in the repository**: keys in `.env` and `conf.yaml`, `env` values in `mcp_servers.json`, and `data/` (memory, logs, screenshots, the ledger) all go in `.gitignore`. The repository holds only templates with placeholders.

---

## 2. Item-by-item checklist

Format of each item: **purpose / stage / minimum scope / required or optional / `bypassPermissions` risk and how to narrow it**.

### A. GitHub

#### A1. Create a private repository `amadeus` (the name is up to you)
- **Purpose**: sync code and docs between the box and the Mac; keep version history so changes on the box can be rolled back.
- **Stage**: now.
- **Minimum scope**: create a **Private** repository under the user's personal account. The repository holds only code, persona templates, config templates, and docs; it **does not hold** Live2D model files (license limits, see §2.F), `data/` (memory, logs, screenshots, and the task ledger are all personal privacy), or any keys.
- **Required or optional**: recommended. Required as soon as the box will write code; optional if everything is written on the Mac.
- **Risk and how to narrow it**: Claude on the box might `git push --force` and wipe history, or accidentally commit a sensitive file. Narrowing: (1) keep a local clone on the Mac as the authoritative copy; (2) the box only pushes `box/*` branches, which the user reviews on the Mac before merging to `main`; (3) if the account plan supports branch protection or a ruleset on private repositories, forbid force-pushes to `main` (whether private repositories can use this depends on the GitHub plan and was not verified this time); (4) write `.gitignore` before the first commit.

#### A2. Repository credentials on the box (on the box, `gh auth status` currently shows **not logged in**)
- **Purpose**: let the box `git clone / pull / push` this one repository.
- **Stage**: now (prepared together with A1).
- **Minimum scope (in recommended order)**:
  1. **Preferred: a deploy key (SSH)**. Generate a dedicated ed25519 key pair on the box, add the public key under **this repository's** Settings → Deploy keys, and check "Allow write access." It can only do git operations on this one repository, cannot call the GitHub API, and cannot touch other repositories. The box currently has an empty `~/.ssh`, so there is no conflict.
  2. **Second choice: a fine-grained PAT** (for cases where the box needs `gh` to open a PR or issue). For Repository access, choose "Only select repositories → this one repository"; grant **Contents: Read and write** and **Metadata: Read-only** (the latter is mandatory); add **Pull requests: Read and write** only if PRs will be opened. Set the expiry to 30–90 days. Import with `gh auth login --with-token`; **do not** use the `gh auth login` browser flow (its default classic scopes cover every repository under the account).
- **Scopes that are not needed**: classic `repo` (it would authorize **all** private repositories—too broad), `workflow` (v3 has no planned GitHub Actions; if CI is really added later, add this item then), `read:org` (not needed for a personal repository), `admin:*`, `delete_repo`, `gist`, and fine-grained permissions such as Actions, Secrets, and Administration.
- **Required or optional**: required when the box takes part in writing code.
- **Risk and how to narrow it**: Claude can read the private key or token and might exfiltrate it after a prompt injection. Narrowing: scope limited to a single repository; set an expiry on the PAT; when the project ends or a leak is suspected, delete the deploy key or revoke the PAT in the repository Settings; put no secrets in the repository, so that even if leaked, the loss is limited to this repository's code.
- **Is the repository to be "authorized to Claude Code on the box"?** **No need** to install the Claude GitHub App, and no need to configure a `@claude` Actions integration. That stack is for cloud review in PRs and would also store an API key in Actions, which is beyond what v3 needs. Claude Code on the box only needs to be able to run `git` in the local repository directory, and the credential is the one above.

#### A3. GitHub credentials on the user's Mac
- **Purpose**: pull and merge locally on the Mac.
- **Stage**: now.
- **Minimum scope**: whatever the user already uses day to day is fine (for example an SSH key or a `gh` login).
- **Risk and how to narrow it**: if Claude Code also runs on the Mac, it can use the user's full GitHub permissions. Narrowing: do not turn on `bypassPermissions` for Claude Code on the Mac; keep `git push` and `gh` commands requiring confirmation.

### B. LLMs, subscription logins, and API keys

#### B1. The cloud-model key used by the "brain" (a Gemini API key)
- **Purpose**: OLV's LLM (v0.1–v0.5), and later the self-built harness (after v0.5). Handwritten-homework photos in v1.0 are multimodal input and can use the same key (follow official docs). Both v3 §3.2 and the conversation notes set "large models run in the cloud, e.g. Gemini Flash."
- **Stage**: **now** (v3 §10.2: "first get OLV running as-is (cloud LLM key + Edge TTS + sherpa-onnx)").
- **Minimum scope**: in Google AI Studio, create a separate project and key for Amadeus. In the Google Cloud console, add API restrictions to this key, allow only the Generative Language API, and set a quota or budget alert. **Data-use terms differ between the free tier and the paid tier**; before sending screenshots or study content to the model, read the current terms (v3 did not verify Gemini's prices or terms; this is only a reminder, not a conclusion). The exact config key names to fill in in OLV follow the OLV docs.
- **Required or optional**: **required** (at least one cloud LLM key is needed). If the brain is switched to Claude Haiku 5.5, use an Anthropic API key instead (see B4); **a Claude Pro subscription does not include API credits** (v3 §2.4).
- **Risk and how to narrow it**: **by default, Mac only.** If in week 2 you want to practice "API scripts, JSON output, function calling" on the box, **create a separate, low-quota key** for the box, delete it when practice is done, and do not share the Mac one. The key is written only into a local config file that is in `.gitignore`, not into the repository.

#### B2. Claude Pro (`claude` CLI) login
- **On the box**: already present. `/home/box/.config/claude-auth/token.env` exists (mode 600). When re-checked this time, only the variable name `CLAUDE_CODE_OAUTH_TOKEN` was seen in the file (`CLAUDE_AUTH_CODE` was not found in this file this time and may be set elsewhere; that does not affect the conclusion); `claude` 2.1.333 can run non-interactively. The box uses it to write plans and do review; nothing more needs to be done.
- **On the user's Mac**: **a separate login is required**. Run `claude` on the Mac and follow the prompt to sign in with the user's own Pro account. **Do not copy token.env from the box to the Mac**, or the other way around. Item (1) of the conservative boundaries in v3 §8.3 is "do not read, copy, or exfiltrate any OAuth credentials."
  - **Purpose**: (1) the user using Claude Code on the Mac to assist development (optional); (2) the week-4 spike and the v0.5 Dispatcher's Claude worker (`claude -p`, path A).
  - **Stage**: v0.1 (no later than before the week-4 spike).
  - **Minimum scope**: the subscription login itself has no selectable scopes. Scope is tightened by Dispatcher's command line: in plan_only mode, `--tools "Read,Glob,Grep"`, `--permission-mode dontAsk`, and hard-reject dangerous flags (v3 §6.9).
  - **Required or optional**: required when the spike and Dispatcher need it; optional for day-to-day development.
  - **Risk**: on the box, Claude in bypass state can read token.env and might exfiltrate the subscription credential after a prompt injection. Narrowing: keep the file at mode 600, outside the repository; every repository's `.gitignore` should include `*.env` and `token.env`; if a leak is suspected, sign out of all sessions in claude.ai settings and sign in again. On the Mac, the worker and the user are the same system user, so credentials are in principle readable; this is the residual risk stated in v3 §6.11 and cannot be fully eliminated.

#### B3. ChatGPT / Codex (`codex` CLI) login
- **On the box**: already present. `/home/box/.codex/auth.json` exists (mode 600), `auth_mode` is a ChatGPT login, and the `OPENAI_API_KEY` field in the file is empty (the value was not read; only whether it was empty was checked); `codex-cli 0.172.0` can be used.
- **On the user's Mac**: **a separate login is required** (`codex login`, with a ChatGPT account); do not copy `auth.json`. OpenAI official docs require treating this file as a password.
  - **Purpose**: week-4 spike (testing approval behavior under a managed policy); the Codex worker is deferred to the end of v0.5 or the start of v1.0.
  - **Stage**: v0.1 (the spike); official use at the end of v0.5 or in v1.0.
  - **Minimum scope**: Dispatcher uses only `-s read-only`, and hard-rejects `danger-full-access`, `--dangerously-bypass-approvals-and-sandbox`, and `--approve-for-me`.
  - **Required or optional**: the v0.5 Dispatcher MVP uses only Claude, so a Codex login is **optional** before v0.5.
  - **Risk**: same as B2. If the user's ChatGPT account belongs to a school or enterprise workspace, there may be a managed policy (v3 §6.9). In that case, do not bypass it; Codex only does read-only work.

#### B4. Keys needed for path B (API key)—**optional, deferred**
Path B in v3 §8.3 is enabled only when "the subscription path is unavailable, the Agent SDK is needed, or the user explicitly approves switching to usage-based billing." At that point the following are needed:

| Key | Purpose | Earliest stage | Minimum scope | Risk and how to narrow it |
|---|---|---|---|---|
| `ANTHROPIC_API_KEY` (Anthropic Console) | Path B for the Claude worker; the Agent SDK backend (v3 specifies an API key by default); or Haiku 5.5 as the brain | End of v0.5 / v1.0 (the Agent SDK backend is in v1.0) | In the Console, create a separate workspace for Amadeus, set a **monthly spend cap**; the key is for this use only; minimum top-up is $5 (v3 §2.4); Dispatcher additionally adds `--max-budget-usd` | Only on the Mac, injected only as an environment variable of the worker subprocess, not written into the shell config; not placed on the box. If the box needs experiments, create a separate key with a very low quota |
| `CODEX_API_KEY` / an OpenAI API key | Path B for the Codex worker (v3: Codex supports one-shot injection of `CODEX_API_KEY`) | v1.0 | Create a separate OpenAI project, set a budget cap; if the key supports permission restrictions, enable only what is needed | Same as above |

**Do not register or top up now.**

### C. Search, ASR, TTS

| Item | Purpose | Stage | Key / login needed? | Minimum scope and conclusion | Required or optional | Risk |
|---|---|---|---|---|---|---|
| **OLV's preinstalled `ddg-search`** (DuckDuckGo) | Web search (v3 §4.1, §7.2) | v0.1–v0.5 | **No key needed** | **Enough to start**. Just enable it in `mcp_enabled_servers` | Required (this is the vehicle for the web-search feature) | Search results are data, not instructions (v3 §5.5); unofficial interface, may be rate-limited |
| Other search APIs (Brave, Tavily, etc., or official server-side web search when the brain uses the Claude API, $10 / 1,000) | When ddg is unstable, or after switching to the harness | After v0.5, as needed | A key is needed | Apply only when ddg is genuinely not enough; set a usage cap when applying | **Optional, deferred** | The key stays on the Mac only |
| **sherpa-onnx / FunASR** (local ASR) | Speech recognition | now (v0.1 week 1) | **No key needed**. Models are downloaded from public repositories on GitHub Releases, ModelScope, or Hugging Face, generally **with no login required** (if a particular model requires a login, switch models; there is no need to apply for a token for this) | Glance at the model's license before downloading | Required (ASR) | No credential risk; pick a small model under 8GB of memory |
| **Edge TTS** | Speech synthesis | now (v0.1 week 1) | **No key needed** | It calls Microsoft's online read-aloud service (an unofficial usage), needs the network, and **the text to be spoken is sent to Microsoft** | Required (TTS) | Privacy: do not let her read passwords and the like aloud; switch to local TTS if the service fails |
| v1.0 think-aloud transcription | Thinking diagnosis | v1.0 | Start with local ASR, or use B1's multimodal model; if quality is not enough, then evaluate a cloud ASR key | — | Optional, deferred | — |

### D. Supabase or any other cloud backend: **not needed in v0.1–v1.0**

- All of v3's storage is local: the SQLite task ledger, append-only audit logs, Markdown memory, `today.json`, result files under `tasks/<id>/`, and allowlisted local folders. The body of v3 has no requirement for a cloud database, a user system, or cloud sync.
- Scenarios that look like they need a backend but do not:
  - **Phone access to OLV needs HTTPS** (conversation notes): v3 has not scheduled this in any version. If it is really done later, prefer a tunnel or VPN-style approach; a backend database is not needed. **Deferred**.
  - **Backups**: Time Machine or a local encrypted backup is enough. `data/` holds memory, logs, and screenshots, which are private; **do not** push them to GitHub, and do not upload them to a cloud database.
  - **Remote workers** (v3 §6.7, evaluated again in v1.0): if done, what is needed is a remote machine and a CLI login on it (whether multi-machine logins comply is marked unverified in v3), not Supabase.
- **Conclusion**: Supabase and any cloud backend are "maybe used later if it goes public or commercial," **marked optional and deferred; do not register now**. Registering would only add another set of keys to keep (a service_role key landing on the box would be high risk), with no benefit for v0.1–v1.0.

### E. Mac system permissions (TCC and similar)

**A key mechanism first**: macOS usually records permissions under the name of the "responsible app," that is, the terminal app that launched the process (Terminal, iTerm, and so on) or a packaged app. If the **same terminal** runs both the Amadeus service and Claude Code / Codex, Claude Code will **inherit** the Screen Recording, Automation, and folder-access permissions that terminal has obtained.

> **Practice**: **use a dedicated terminal app (or later, launchd) that only runs the Amadeus service**, and grant permissions only to it; run Claude Code / Codex **in another terminal app that does not have these permissions** (worker subprocesses launched by Dispatcher will likewise inherit permissions obtained by the Amadeus process; this is a residual risk on top of "workers must not be given the screenshot tool" in v3 §5.4, and week 4's spike should confirm whether a worker can call `screencapture`). Which app name the permissions are actually recorded under should be measured in weeks 1–2 and written into the docs.

| Permission | Corresponding feature (v3) | Earliest stage | Granted to whom | Required or optional | Risk and how to narrow it |
|---|---|---|---|---|---|
| **Microphone** | OLV's ASR voice input | **now** (week 1) | The browser running the OLV frontend, or the OLV desktop-pet app | **Required** | Follow "do not leave the mic on 24 hours" (4927); record only on wake or a key press. Do not grant it to the terminal that runs Claude Code |
| **Screen Recording** (Screen & System Audio Recording) | The `screencapture` screenshot MCP (The user asking her to look at the screen; study-mode checks); OLV's screen vision | **v0.5** (not needed in v0.1) | Only the dedicated terminal or process that runs the screenshot MCP | Required in v0.5 | **High risk**: a screenshot can capture any window. Narrowing: grant only to Amadeus's dedicated terminal; the screenshot tool is available only on user trigger or in study mode (enforced in code) and is deleted after use; workers do not get this tool; **never grant it to the terminal where Claude Code lives**. Newer macOS will periodically ask for re-confirmation; that is normal |
| **Automation (AppleEvents / `osascript`) → Finder** | Trash: `osascript` calling Finder `delete` (the preferred path in v3 §5.2) | **v0.1** (measured in week 2; the file tool must work in v0.1) | Amadeus's dedicated terminal → Finder (each target app is authorized separately) | Depends on measurement: if Homebrew `trash` can also preserve "Put Back," this item can be **not applied for at all** | Controlling Finder means being able to touch any file the user can. Narrowing: grant only Amadeus's dedicated terminal → Finder, not "System Events"; the tool code does path checks first. **If week-2 measurement finds that the `trash` tool works, prefer it and skip this authorization** |
| **Automation → Calendar**, or **Calendars** permission (EventKit) | The timer that polls the calendar every minute (v0.1 pipeline); she proposes, and writes the calendar after the user confirms (v0.5) | **Read: v0.1 weeks 3–4**; write: v0.5 | The Amadeus core service or the calendar MCP process | Read: required in v0.1 (a local `.ics` or a handwritten `today.json` can also be used first, deferring the authorization to v0.5); write: required in v0.5 | The calendar contains private information. Both read and write go through the permission layer; writes require a confirmation dialog (v3 §7.2). The implementation (EventKit / AppleScript / Shortcuts) is to be chosen before week 3 per v3; grant only the corresponding item once chosen |
| **Shortcuts** (`shortcuts run`) | Study mode, exit study mode, sleep mode (v3 §7.1) | **v0.5** (in week 2, first build one by hand and test) | Running `shortcuts` itself needs no TCC; actions inside the Shortcut (Music, opening files, Focus) will ask in the Shortcuts app the first time they run | Required in v0.5 | Shortcuts must be fully non-interactive, or the CLI will hang; the tool layer sets a timeout and terminates by process group. **Do not** turn on "Allow Running Scripts" in Shortcuts settings (v3 does not need it), and **do not** use UI-scripting actions in Shortcuts (that would violate "no keyboard/mouse UI control") |
| **Focus** | Study mode turns on Focus via a Shortcut and syncs to the iPhone / iPad | **v0.5** (test sync in week 2) | Grant Amadeus no permission: the Shortcut does the setting; turn on "Share Across Devices" in System Settings → Focus; the Mac and iPhone must be signed in to **the same Apple Account** | Required in v0.5 (this is a setting, not an authorization) | When judging Do Not Disturb, the Gatekeeper uses **its own state** and does not need to read the system's Focus state, so **do not apply** for a "Focus status" permission |
| **Administrator password** (SelfControl) | Forced website blocking: `selfcontrol-cli start …` will show an administrator-password dialog (v3 §7.4a) | **v0.5** (week-4 spike tests a 5-minute block; formal integration in weeks 7–8) | Each time, the user herself types it in the dialog | Required in v0.5 | **Do not** store the password in any file, Keychain item, or sudoers, and **do not** use a root daemon to make it non-interactive (v3 explicitly keeps the dialog as an extra confirmation gate). **It must never appear on the box** |
| Administrator password (installing software) | Installing Homebrew, `trash`, SelfControl | now | the user herself | Required (one-time) | Same as above: entered only in her presence, not handed to any agent |
| **Files and Folders** (protected folders such as Downloads, Documents, Desktop) | Allowlisted folders for the filesystem MCP (course materials, Downloads, the Amadeus workspace) | **v0.1** | Amadeus's dedicated terminal, **checking only the one folder that is used** (e.g. only Downloads) | Needed only when the allowlist includes a protected folder | **Suggestion**: put the Amadeus workspace and course materials under unprotected directories such as `~/Amadeus/` and `~/Courses/`, so that **no TCC authorization is needed at all**; authorize Downloads separately only when Downloads really need to be organized |
| **Full Disk Access** | **No feature needs it** | — | **Do not grant** | **Not needed** | The allowlisted-folder approach is already enough (v3 §5.1 itself says only a few folders are opened). Granting FDA would let any process in that terminal (including Claude Code / a Codex worker) read Mail, Messages, Safari history, other apps' data, and all kinds of credentials, **in direct conflict with v3's least-privilege principle**. If some tool one day reports "permission denied," first check whether the path is off the allowlist, rather than turning on FDA |
| **Accessibility** | **No feature needs it**: v3 §2.2 is explicit that there is "no keyboard/mouse UI control"; the desktop pet's click-through is a window attribute and does not need this permission | — | **Do not grant** | **Not needed** | Once granted, it amounts to allowing keyboard/mouse control and reading the UI, exactly the capability v3 forbids |
| Input Monitoring | May be needed later only if a "global push-to-talk" hotkey is added | Deferred | — | Optional | Start with OLV's built-in key or a button in the UI |
| Camera | OLV's camera vision; v1.0 handwritten-homework photos can also be taken on the phone and imported as files, so a camera is not necessary | Deferred | — | Optional | Do not grant by default |
| Login Items / running in the background | v0.5 boot briefing: the service starts at login and listens for wake events | v0.5 | Managed under Login Items in System Settings | Optional (can also be started by hand) | — |
| Local Network | Needed only if a phone accesses OLV over the LAN | Deferred | — | Optional | — |

### F. Live2D model downloads

- **Where to get them** (sources are the conversation notes and v3 §10.2; **check each LICENSE before downloading; v3 did not check them one by one**):
  1. The RealAmadeus model (Cubism 5, **CC BY-NC 4.0**, obtained via the AmadeusMobile repository);
  2. `handsome90415/kurisu-live2d-runtime`;
  3. `Lx1228/Amadeus2026` (`public/live2d/kurisu`);
  4. `afterRain-2005/Amadeus` (motion mappings for 10 emotions);
  5. `reflectors02/Amadeus-Project`.
- **Is a login needed**: they are all public GitHub repositories; `git clone` or downloading a ZIP **needs no login and no token**.
- **Stage**: now / v0.1 (switch models in weeks 1–2). Requires Cubism 3 or later and a `.model3.json`, with emotion mapping configured in `model_dict.json`.
- **License points**:
  - **CC BY-NC 4.0**: attribution is required, **no commercial use**.
  - **Models unpacked from the game**: copyright belongs to MAGES, **personal use only**, and must not be redistributed.
  - When a repository has **no LICENSE file**, the **default is "all rights reserved"** and it cannot be treated as freely usable. Treat such repositories as reference only, or contact the author.
  - None of the above **may** enter a public or commercial version; a public version must switch to an original character (4927).
  - OLV itself is MIT-licensed, but the sample models and the Live2D Cubism runtime have their own licenses and should be read again before public distribution (not verified this time).
- **Operating rules**: put a `SOURCE.md` in each model directory, stating the source URL, commit, license name, and download date. Model files are **not committed** to the GitHub repository; even a private repository should list them in `.gitignore`, to avoid later publishing the repository and publishing the models with it.
- **`bypassPermissions` risk**: downloading on the box has no credential risk, but these repositories are **untrusted content**. Take only the model assets; **do not** run scripts, `npm install`, or build commands from the repositories on the box; put each repository alone in an empty directory.

### G. Other accounts

| Item | Purpose | Stage | Required or optional | Notes |
|---|---|---|---|---|
| Apple Account (Mac and iPhone signed into the same one) | Focus cross-device sync | v0.5 | Required (The user should already have one) | **Sign in only on the user's devices; do not hand it to any agent** |
| Jomo on the iPhone | Soft blocking on the iPhone side (v3 §7.4c: write a timed automation on the iPhone in advance) | v0.5 | Optional | Whether it is paid, and whether a subscription is needed, was not verified this time; there is also no evidence that a Mac can trigger Jomo |
| SelfControl 4.x | Website blocking | v0.5 | Required (if website blocking is to be done) | Free, no account needed |
| Homebrew | Installing tools such as `trash` | now | Required | No account needed |

---

## 3. Summary by stage

| Stage | What to prepare |
|---|---|
| **now** | Gemini API key (Mac only, with a quota set); Mac development environment and the administrator password (entered by the user herself); microphone permission; a private GitHub repository + a single-repo deploy key or fine-grained PAT for the box; a git identity on the box; download Live2D assets and check the LICENSE; sherpa-onnx / FunASR models and Edge TTS (neither needs a key) |
| **v0.1 (weeks 1–4)** | Week 2: from the Trash measurement, decide whether to grant "Automation → Finder"; allowlisted folders (prefer unprotected directories); weeks 3–4: calendar read permission (a local `.ics` can also be used first to defer this); before the week-4 spike: **sign into `claude` separately on the Mac** (`codex` is optional); during the week-4 spike, try a 5-minute SelfControl block (enter the administrator password by hand) |
| **v0.5** | Screen Recording (granted only to Amadeus's dedicated terminal); calendar write; authorization of the individual actions inside Shortcuts; Focus "Share Across Devices"; formal integration of SelfControl; optional: Jomo, Login Items; Codex login (end of v0.5) |
| **v1.0** | Optional: path-B Anthropic / OpenAI API keys (with a spend cap); an API key for the Agent SDK backend; depending on transcription quality, whether a cloud ASR is needed; re-evaluate remote workers |

---

## 4. What the box already has vs. what is still missing

| Item | Status (re-checked 2026-12-01) | Need to add? |
|---|---|---|
| `claude` CLI login (Pro, OAuth) | **Present**. `token.env` exists, mode 600, variable name `CLAUDE_CODE_OAUTH_TOKEN`; version 2.1.333 | No need to add |
| `codex` CLI login (ChatGPT) | **Present**. `~/.codex/auth.json` exists, mode 600, `auth_mode` is ChatGPT, the API-key field is empty; version 0.172.0 | No need to add |
| Claude Code settings | `defaultMode: bypassPermissions`, model opus; WebSearch / WebFetch allowed | No need to change; it is precisely because of bypass that credentials on the box must stay minimal |
| GitHub | **Absent**: `gh` is installed but not logged in; `~/.ssh` has no keys; no `GITHUB_TOKEN` / `GH_TOKEN` | **Missing**: add a single-repo deploy key (preferred) or a fine-grained PAT |
| git identity | **Absent** (`user.name` is unset) | **Missing**: set a name and a noreply email |
| `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `CODEX_API_KEY`, `GEMINI_API_KEY`, `GOOGLE_API_KEY` | **Absent** | **No need to add**: the box does not need them. If API practice is to be done on the box, create a separate low-quota temporary key |
| `SUPABASE_*` | **Absent** | **No need to add** (§2.D) |
| Tools | git, node, python, uv, ffmpeg, jq, scrot; XFCE (`DISPLAY=:4`) | No need to add |
| Mac-specific capabilities | **Impossible to have**: `shortcuts`, Focus, SelfControl, `screencapture` and TCC, the system calendar, Finder Trash | Can only be done on the Mac |

**On the Mac (for the user to confirm herself), still missing or to be confirmed**: a Gemini key; a Homebrew / Python environment; a separate `claude` / `codex` login on the Mac (the "already signed in on this machine" in v3 §2.4 was measured on the box and **does not represent the Mac**); microphone authorization; from week 1, two separate terminals (one dedicated to Amadeus vs. one dedicated to Claude Code).

---

## 5. Explicitly not needed, or should be deferred

| Item | Conclusion | Reason |
|---|---|---|
| **Full Disk Access** | **Not needed; do not apply** | Allowlisted folders are enough; FDA would let Claude Code / a worker in the same terminal read privacy data across the whole disk |
| Accessibility | **Not needed** | v3 forbids keyboard/mouse UI control |
| The classic PAT `repo` scope, or the default scopes of the `gh auth login` browser flow | **Do not use** | They would cover every repository under the account; use a single-repo deploy key or a fine-grained PAT instead |
| `workflow`, `read:org`, `admin:*`, `delete_repo`, `gist` | **Not needed** | No CI is planned, and no organization is involved; add `workflow` separately later if CI is added |
| Claude GitHub App / `@claude` Actions integration | **Not needed** | Beyond the scope of v3, and would also store an API key in the cloud |
| Supabase / Firebase / any cloud database | **Deferred (optional)** | v0.1–v1.0 are all local-first; this is only relevant to later commercialization |
| Anthropic / OpenAI API keys (path B) | **Deferred (optional)** | Enabled only when the subscription path fails, the Agent SDK is needed, or the user approves usage-based billing |
| A search API key | **Deferred (optional)** | `ddg-search` is enough to start |
| ASR / TTS keys | **Not needed** | sherpa-onnx / FunASR run locally; Edge TTS needs no key |
| A Hugging Face / ModelScope token | **Not needed** | Public models need no login |
| An Apple Developer account | **Not needed** | No signing, no App Store; Shortcuts and the CLI do not need one |
| Storing the administrator password / configuring sudoers / running SelfControl as root | **Forbidden** | v3 §7.4a keeps the password dialog as a confirmation gate |
| An HTTPS certificate / a domain / a tunnel account | **Deferred** | Phone access has not been scheduled in any version |
| Copying OAuth credentials from the box to the Mac (or the other way around) | **Forbidden** | Conservative boundaries in v3 §8.3; sign in on the Mac itself |

---

## 6. Self-check

- [x] **Topic 1 GitHub**: a new private repository is recommended; the box uses a single-repo deploy key (preferred) or a fine-grained PAT (Contents read-write + Metadata read-only, with Pull requests added only when opening PRs); `repo`, `workflow`, and `read:org` are not needed; the Claude GitHub App is not needed; it is recorded that the box is currently not logged in.
- [x] **Topic 2 LLM / search / ASR / TTS**: a Gemini key is required now and lives on the Mac only; `claude` / `codex` are already present on the box; **on the Mac, sign in separately and do not copy credentials**; path-B `ANTHROPIC_API_KEY` and `CODEX_API_KEY` / an OpenAI key are optional and deferred; `ddg-search` is enough to start; sherpa-onnx / FunASR and Edge TTS need no key.
- [x] **Topic 3 backend**: v0.1–v1.0 do not need Supabase or any cloud backend, marked optional and deferred.
- [x] **Topic 4 Mac permissions**: microphone, Screen Recording, Automation, Calendar, Shortcuts, Focus, the administrator password, folders, FDA, and Accessibility all have the corresponding feature, earliest stage, and conclusion given; **FDA and Accessibility are explicitly not applied for**.
- [x] **Topic 5 Live2D**: 5 sources are listed; no login is needed; CC BY-NC 4.0 and MAGES are personal use only; check the LICENSE before downloading; model files do not go in the repository.
- [x] **Topic 6 venue**: the Mac is required from week 1; the box only does work independent of the operating system; a division-of-labor table is listed.
- [x] **No secrets leaked**: the full text only uses variable names, field names, file paths, file modes (600), and present/absent judgments. When re-checking, only `grep` was used for variable names and `jq` for key names, and key fields were only tested for emptiness; no values were output. Existing files such as v3, the conversation notes, 4927, and 5252 were not modified.
