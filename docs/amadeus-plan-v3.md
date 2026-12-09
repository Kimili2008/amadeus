# Amadeus Technical Implementation Plan (Revised Edition v3)

Revision date: 2026-12-01 · Supersedes: v2 (morning edition of 2026-12-01) · Earlier: *Amadeus Technical Implementation Plan* (2026-11-30, 5252) · Background: *Amadeus Project Research Report* (2026-11-26, 4927) · Also incorporates the user's earlier Claude conversation notes

> **Superseded by [v4](amadeus-plan-v4.md) (2026-12-05).** v4 keeps the sections it does not rewrite (permissions, task hub design, models and cost) and cites them as "v3 §n".

> **Reading conventions (different from v2)**
> - This edition verified, item by item, a large number of entries that v2 marked "unverified": official pages were opened with WebSearch / WebFetch, and **`claude --help` and `codex exec --help` were run on this machine**. A URL follows each conclusion (see the individual sections and the sources in §11).
> - **What "this machine" means**: the help output was measured on the Linux sandbox used for this revision. `claude` is **2.1.333** and `codex` is **codex-cli 0.172.0**. This is **not** your 8GB MacBook, and the sandbox has no `trash` command. CLI flags in this document therefore follow these two versions. **On the first day of work on the Mac, re-run `claude --help` and `codex exec --help` and compare them against this document** (already scheduled as the week-4 spike in §10). Wherever official docs disagree with the local help, the local help wins, and the difference is called out.
> - Only a few items are still marked "searched but could not verify." For each of those, the search terms and the pages that were opened are stated.
> - When quoting others, the original wording is given in substance. Where terms of service are unclear, this document states "neither explicitly prohibited nor explicitly permitted" and **does not assert compliance or non-compliance**.

---

## 1. Conclusions and a summary of changes from v2

### 1.1 Overall conclusions

1. **The route is unchanged**: v0.1–v0.5 use Open-LLM-VTuber (OLV) + MCP as the shell; after v0.5 the core is replaced with a self-built harness. The Claude Agent SDK is no longer the "brain"; it is only one way to attach a worker.
2. **Goal tiers**: the minimum goal is "a Kurisu who moves and speaks"; the maximum goal is "a study assistant that improves self-study, plus a life secretary." The flagship of v1.0 is **thinking diagnosis**. The task hub is a supporting capability and must not crowd it out (§2.1, §10).
3. **Task hub**: Amadeus plans, delegates, tracks, and reports; complex tasks go to Claude Code (`claude -p`, and the Agent SDK when needed) and Codex (`codex exec`). **Feasibility: conditionally feasible**, but the feasibility conditions are limited to the three items that can actually fail and that need measurement or verification (§6.2).
4. **Delete = move to the macOS Trash**. There is no longer a `_pending-deletion` folder; tools must not use `rm`.
5. **Forced blocking is weaker in practice than the conversation assumed** (§7.4): SelfControl has a CLI and cannot be undone early, but it requires an administrator-authorization dialog; Jomo only works in Shortcuts on the iPhone, and **there is no evidence that a Mac can trigger it directly**; Focus can sync across devices, but it is only Do Not Disturb, not blocking, and the user can turn it off manually at any time. The plan has been rewritten and scaled down to these limits.

### 1.2 Change table relative to v2

| Item | v2 | v3 | Basis |
|---|---|---|---|
| Prices | Carried over from the source, marked "unverified"; implied Haiku cache-hit price of 0.10 | **Verified against the official pricing page**: Haiku 5.5 cache hits **$0.01** (≤100K); >100K tier **$0.50 / $2.50**; Sonnet 5.5 **$2 / $10**, cache hits **$0.10** (0.05× the base price) | §8.1; [pricing page](https://platform.claude.com/docs/en/about-claude/pricing) |
| `--max-turns` | The appendix interface and §6.5, §7.3 wrote "e.g. `--max-turns`" | **Not present in local `claude --help`; removed**. Turn/duration caps are enforced in Dispatcher code against the event stream. On the API path, `--max-budget-usd`, which does exist locally, may be used | §6.5, §6.8, Appendix A |
| Feasibility conditions | Four items, including "concurrency limited to 1" | Concurrency 1 is now a **design choice** (enforced by Dispatcher); **only three conditions remain**: subscription/auth path, permission bridge (needed only in execute mode), and a memory measurement | §6.2, §6.6 |
| Cross-reference | §4.3 said "rationale in §6.1" (wrong) | Changed to **§6.3** (where the argument for where to put the orchestrator lives) | §4.3 |
| `--permission-prompt-tool` | Written from memory as a standalone flag | **No standalone entry in local help**; it is only mentioned in the description of `--permission-prompts`. Official headless docs nevertheless cite it as a CLI flag—**the two disagree; local help wins**. Do not depend on it. plan_only mode does not need the bridge at all | §6.9 |
| Codex approval | "`codex exec` usually cannot show a prompt in non-interactive mode (unverified)" | Locally: `codex exec --help` **does not** have `-a/--ask-for-approval` (only the top-level `codex` command does); exec has `--approve-for-me`; **there is no `codex mcp-server` subcommand**; there is an experimental `codex app-server` | §6.9 |
| Subscription / ToS | Unverified | The Anthropic and OpenAI terms were read in the original. The conclusion is "**neither explicitly prohibited nor explicitly permitted**," and conservative boundaries are given (§8.3). Separately, Anthropic officially **announced and then paused** moving programmatic calls onto a separate quota | §8.3 |
| OLV MCP configuration | Omitted `mcp_enabled_servers` | Completed: top-level `mcp_servers` key, `use_mcpp: True` (the spelling was verified as correct), `mcp_enabled_servers`, `tool_prompts.mcp_prompt` | §4.1 |
| Forced blocking | Loosely carried over from 4927 | Rewritten from verification results: SelfControl CLI details, Jomo limitations, no evidence for Mac→iPhone triggering | §7.4 |
| Study mode | Mentioned in passing | Documents the real behavior of the `shortcuts` CLI (a Shortcut that shows a dialog will hang the process) and the conditions for Focus sync | §7.1 |
| Conversation notes | Largely missing | The v0.1 pipeline, goal tiers, study plan, OLV details, model copyright, all v0.5 features, v1.0 thinking diagnosis, and capability boundaries are all absorbed into the body | §2, §3, §7, §10 |
| Late-night reminders | 4927: propose a bedtime lock on the third reminder | Follow the conversation notes: **firmer on the second reminder, silent on the third**; a bedtime lock can be triggered only by a rule the user wrote in advance | §7.3 |
| plan_only mode | Relied on the permission bridge | Take structured results with `--output-format json --json-schema`; the worker is given neither write tools nor Bash, so **even the bridge is unnecessary** | §6.9 |
| Roadmap | Worker spike and Dispatcher scheduled for weeks 4–6 | Internal v0.5 priorities changed to: study mode / briefing > forced blocking > Dispatcher MVP; Dispatcher may slip to the end of v0.5 | §10 |

---

## 2. Requirements and constraints

### 2.1 Goal tiers and positioning

- **Minimum goal**: a Makise Kurisu who moves and speaks (v0.1, about 4 weeks).
- **Maximum goal**: a study assistant that can improve self-study, also serving as a life secretary (v0.5 life secretary; v1.0 study partner).
- Attitude: the cooler the better, but every step must have a deliverable.
- Versions: v0.1 moves and can chat (about 4 weeks) → v0.5 life secretary + a minimal task hub (about 6 more weeks) → v1.0 study partner, **with thinking diagnosis as the flagship** (one semester).
- **New capability (the task hub)**: The user mainly talks only with Amadeus; she delegates complex work to workers. Progress is queryable and interruptible, and results are reported in Kurisu's voice. It serves the life secretary and study work; it is **not a new main line**.

### 2.2 Capability boundaries

- Can look at the screen (screenshots only when the user asks her to, or during study-mode checks), organize files, search the web, and call Calendar and Shortcuts.
- **No keyboard/mouse GUI control**. Amadeus only calls pre-written allowlisted tools and Shortcuts (`shortcuts run …`). The same applies to workers: no computer-use / keyboard-mouse tools are provided.
- The "explicitly will not do" list in 4927 remains in force: no 24-hour-on microphone or camera; before v1.0, do not send email, pay, or delete files on the user's behalf (for these, only suggestions are given); no real-time video digital human.
- **Games** (for example AIRI Minecraft via a game API) are a far-future option and are not in any version of this plan.

### 2.3 Hard constraints

- Hardware: one 8GB MacBook; Live2D, ASR, and TTS stay resident and occupy memory; large models run in the cloud (e.g. Gemini Flash).
- Permissions must be enforced in code, not by the prompt. All tools are implemented as MCP servers.
- The Kurisu version is for personal use only; a public version must switch to an original character (4927).
- Background: The user has a CNN foundation and is new to Transformers and harness design, so she will learn while building (§10.3).

### 2.4 Existing accounts

- Claude Pro: the `claude` CLI on this machine is already signed in. ChatGPT / Codex: the `codex` CLI on this machine is already signed in.
- **Two facts that are easy to mix up** (from official pages): (1) A Claude Pro subscription **does not include** API credits; API usage requires buying credits separately in the Console (FAQ: no free tier; minimum top-up is $5; only Max/Ultra/Team include API credits with the plan—see the [pricing-page FAQ](https://platform.claude.com/docs/en/about-claude/pricing)). (2) Therefore, if the "brain" is Claude Haiku 5.5, billing is by API key and is unrelated to the Pro subscription.

---

## 3. Shared foundation and the v0.1 pipeline

Regardless of whether the brain is OLV or a self-built harness, the following are the same, and work written first will not be thrown away: the voice and Live2D frontend, the Gatekeeper, memory (readable Markdown), the permission layer, the tool layer (all MCP), the **Dispatcher**, and the **audit / task ledger** (SQLite + append-only logs).

```mermaid
flowchart LR
  U[The user voice/text] --> FE[Live2D + ASR + TTS frontend]
  FE --> BR[Brain slot<br/>OLV / self-built harness]
  BR -->|MCP| PL[Permission layer + audit log]
  PL --> T1[filesystem / Trash]
  PL --> T2[screenshot]
  PL --> T3[search / fetch]
  PL --> T4[shortcuts / calendar]
  PL --> D[Dispatcher MCP]
  D --> W1[claude process]
  D --> W2[codex process]
```

### 3.1 The v0.1 pipeline (conversation notes implemented as written)

```
Event Source ──► Gatekeeper (hard rules) ──► Context Builder ──► LLM
(calendar/timers/wake/user speech)  (DND/daily cap/min interval)   (today.json+speech log+persona)  │
                                                       returns JSON {should_speak, message}
                                                              │ validate (schema+length+field types)
                                                    pass ◄────┴────► fail ⇒ stay silent (log it)
                                                      ▼
                                                 Live2D / TTS
```

- **Event sources**: calendar and timers (done locally; they work offline). A **timer that polls the calendar every minute** is required; Mac wake/login events are added in v0.5.
- **Event-merge (debounce) window**: multiple events in the same time window are merged into a single judgment, to avoid a chain of utterances. Window length is set by the user (an initial suggestion is 30–60 seconds; this is my suggestion, not a measured value).
- **Gatekeeper** (hard rules, all in code): Do Not Disturb state (including study/Focus mode), a **daily reminder cap**, and a **minimum interval**. Blocked events and what she has already said are written to the log, so she knows "I have already reminded twice today." The numbers are set by the user.
- **Context Builder**: reads `today.json` (today's schedule, unfinished tasks, completion state), the **speech log** (what she said today and what the Gatekeeper blocked), and the persona plus few-shots, and assembles the prompt. **Even v1 must have `today.json` and a speech log**.
- **LLM output**: only JSON `{"should_speak": bool, "message": str}` is accepted; schema validation is applied (required fields present, types correct, `message` non-empty and within 1–3 sentences). **On validation failure, stay silent and log it**—do not retry until speech is produced.
- **Persona**: Makise Kurisu **few-shot lines, 20–30 of them** (4927 suggested 30–50), replies of 1–3 sentences, with emotion tags; use example dialogues rather than a long list of adjectives.
- Presentation layer: Live2D (emotion tags drive expressions) + TTS + a conversation window. **Soft judgment is left to the LLM; hard rules stay in code**.

### 3.2 Tools in v0.1, in parallel with learning

- The first three weeks' study plan runs in parallel with development (§10.3); large models run in the cloud (e.g. Gemini Flash). Locally, start with **sherpa-onnx / FunASR** for ASR and **Edge TTS** for speech.
- Designed in this edition but not implemented: the Trash-aware file-tool specification (§5) and the task-ledger table structure (§6.4).

---

## 4. Comparison of options

### 4.1 Option 1: Open-LLM-VTuber + MCP tools

**OLV capabilities** (from the conversation notes): ASR / LLM / TTS are swappable; barging-in is supported, with echo cancellation; Live2D expressions are driven by emotion tags; vision is available (camera/screen); **desktop-pet mode** (transparency, always-on-top, click-through); can speak proactively; MIT licensed (licenses for the sample Live2D models are separate); **long-term memory has currently been removed**; **v1 is frozen and v2 is being rewritten, so changes must stay shallow** (configuration, persona, models, adding MCP, and adding a frontend dialog entry only—no deep fork); **HTTPS is required** if it is to be accessed from a phone.

**MCP configuration (verified against official docs, still correct, and with keys that v2 missed filled in)**—source: [OLV MCP docs](https://docs.llmvtuber.com/en/docs/user-guide/mcp/overview):

- A project-root `mcp_servers.json` with the top-level key `mcp_servers`. Each server has `command` and `args`, and optionally `env`. Example:
  ```json
  { "mcp_servers": { "my_server": { "command": "python", "args": ["path/to/server.py"], "env": {"API_TOKEN": "..."} } } }
  ```
- In `conf.yaml`, under `character_config → agent_config → agent_settings → basic_memory_agent`, set **`use_mcpp: True`** (the spelling `mcpp` was verified as correct) and list the servers to enable in **`mcp_enabled_servers`** (names must match keys in `mcp_servers.json`; unlisted servers are not loaded).
- **MCP prompt mode**: under `system_config → tool_prompts`, set `mcp_prompt: 'mcp_prompt'` (it must not be commented out). Official docs emphasize that **native function calling is more stable**; `mcp_prompt` is only a fallback for models that do not support native tools.
- Limitations: **currently only `basic_memory_agent` supports MCP**; two servers are preinstalled, `time` and `ddg-search` (DuckDuckGo search), and can be used directly as a starting point for web search; `servers_prompt.json` and `formatted_tools.json` are no longer needed.
- This revision also tried the URL `…/user-guide/backend/mcp`, which returned 404; the `…/mcp/overview` page above is authoritative.

**Tools**: filesystem (only allowlisted folders, and **it must be a Trash-semantic version**, §5), search, a self-written screenshot (`screencapture`) and Shortcuts (`shortcuts run`) MCP, a calendar MCP, and a **Dispatcher MCP**.

**Pros**: voice, Live2D, and barging-in are already there; MCP can be reused. **Cons**: the loop is simple; a confirmation dialog has to be added by us; the upstream is frozen/being rewritten. **Fit**: v0.1–v0.5. **Relation to delegation**: OLV only has to decide "whether to call `delegate_task`"; the complexity is encapsulated in the Dispatcher.

### 4.2 Option 2: Claude Agent SDK

- Capabilities: the same tools, loop, context management, permissions, hooks, and sessions as Claude Code ([SDK overview](https://code.claude.com/docs/en/agent-sdk/overview)); Python 3.10+, `pip install claude-agent-sdk` (quoted from the source; install details were not re-checked item by item this time).
- **Permission callbacks (verified)**: the SDK has a `canUseTool` callback and hooks; the official headless page mentions that "an Agent SDK application with a `canUseTool` callback" can act as a permission host, and the CLI has a `PermissionRequest` hook ([headless page](https://code.claude.com/docs/en/headless)).
- **Auth (verified)**: the official SDK overview states: "Unless previously approved, Anthropic does not allow third party developers to offer claude.ai login or rate limits for their products, including agents built on the Claude Agent SDK. Use the API key authentication methods…"; the legal page states that developers (including those using the Agent SDK) "should use API key authentication." On the other hand, the official support article *Use the Claude Agent SDK with your Claude plan* says that when signed in with a plan, the Agent SDK and `claude -p` "still draw from your subscription limits." **In other words: technically there is a path that signs in with a plan; policy recommends an API key. The gray area for personal, self-use use is in §8.3.**
- **Position in this edition**: not used as the "brain." It is a **fallback launch backend** for the Claude worker inside the Dispatcher: used only when `canUseTool` is needed as an execute-mode permission bridge, and **by default with an API key**, not a subscription login. v0.5 prefers a `claude -p` subprocess.
- Cons: locked to Claude models; memory overhead (§6.7).

### 4.3 Option 3: a self-built harness

- Approach: implement in Python the loop "assemble context → call the model → parse tool calls → execute → fill results back in → loop," and implement an MCP client so existing MCP servers can be reused. The model is swappable (Gemini Flash, Claude Haiku 5.5, DeepSeek, and so on; Haiku 5.5 pricing was verified; other models were not looked up this time and are not on the list).
- Pros: Gatekeeper, memory, confirmation, persona, permissions, and task tracking live in one codebase; highest learning value. Cons: the most work; about 4–8 weeks to approach Option 2's stability (the source estimate).
- **Relation to delegation**: the harness is a natural place for the Orchestrator, but the Dispatcher should be a standalone service, with the harness only a client. **Rationale is in §6.3** (v2 incorrectly wrote §6.1).

### 4.4 Recommended route

1. **Now through v0.5**: Option 1; screenshot, Shortcuts, calendar, the Trash-aware file tool, and the Dispatcher are all independent MCP servers.
2. **After v0.5**: switch the core to Option 3 (Gatekeeper, memory, persona, confirmation dialogs, small tool calls).
3. **Complex tasks**: Dispatcher → worker (Claude Code / Codex; Agent SDK when needed). Delegation does not depend on the harness and can be used in v0.5.

---

## 5. Permission and deletion rules

Rules live in code. Three tiers: read-only / requires confirmation / forbidden.

### 5.1 File sandbox

- Only a few folders are opened (course materials, Downloads, the Amadeus workspace). Path checks live in the tool code: first `realpath` (to prevent `..` and symlink escape), then comparison against allowlisted roots.
- **Out-of-scope paths are always forbidden**: no dialog, no approval, just a refusal and a log entry.

### 5.2 Delete = move to the Trash

1. **The tool layer must not use `rm`** (including `unlink`, `shutil.rmtree`, `os.remove`, or any other permanent deletion). The only implementation of "delete" is moving the item to the macOS Trash.
2. **Only the user herself may empty the Trash**. No tool provides `empty trash`.
3. **Out-of-scope paths are still forbidden**: path checks first, then move to the Trash.
4. **Log it**: time, original path, caller (Amadeus / which task ID), approver, and result; if the location inside the Trash can be obtained, log that too (see below; this is not guaranteed).
5. **Batch operations: plan first, then confirm**: for multi-file moves / moves to the Trash, first generate a list, execute once after the user confirms in the desktop-pet dialog, and keep an undo record (reverse lists for moves; "Put Back" for the Trash).
6. More than N files (N is set by the user) must be shown item by item; a single "yeah" that agrees to everything is not accepted.

**Implementations of `trash` on macOS (searched; conclusions below)**

- Homebrew's **`trash`** formula: "CLI tool that moves files or folder to the trash," homepage hasseg.org/trash, MIT, `brew install trash`. It **conflicts** with `macos-trash`, `osx-trash`, and `trash-cli` because they all install a binary named `trash` ([formulae.brew.sh/formula/trash](https://formulae.brew.sh/formula/trash)).
- Another implementation, **`macos-trash`** (`brew install macos-trash`, requires macOS 13+). Its README says the built-in `trash` command on macOS 15+ has a problem that breaks "Put Back," and that this tool fixes it ([sindresorhus/macos-trash](https://github.com/sindresorhus/macos-trash))—this is the project's own claim, **I did not independently verify it**, and the page does not say whether it uses Finder or NSFileManager internally.
- Search results also include similar tools such as `trash-cli` (a Homebrew formula), `rmtrash`, and `gtrash`; `trash-put` is the command name of the Python `trash-cli` (freedesktop Trash-spec style). **Whether it supports "Put Back" on macOS was not verified this time**, and it is not recommended as the first choice.
- **Conclusions and implementation requirements**: (1) Dispatcher / the file tool must not rely on whatever `trash` happens to be on `PATH`—different implementations behave differently; resolve the absolute path and detect which one it is at startup. (2) **Prefer `osascript` calling Finder's `delete`** (the goal is to preserve "Put Back"); Homebrew `trash` is the second choice. (3) Whether "Put Back" works on these two paths, and whether the process needs the "Automation" permission (TCC), **must be measured on the Mac in week 2**, and the conclusions written into the file-tool spec. (4) Do not `mv` into `~/.Trash` yourself.

> Limitation: Trash semantics constrain only **Amadeus's own tools**. A worker has its own shell and could in principle `rm`; mitigation is in §6.9: plan_only mode gives the worker neither write tools nor Bash; execute mode uses deny rules + a dedicated directory + an OS sandbox if needed; by default, Amadeus's controlled tools apply the list. 100% interception is not guaranteed, so do not grant the worker paths that can overwrite important original materials.

### 5.3 Batch and high-risk operations

File organization starts with a plan (same as item 5 of §5.2). Forced blocking keeps, and refines, the consent rules (§7.4).

### 5.4 Screen privacy

Screenshots are taken only when the user asks her to, or during study-mode checks, and are not kept long-term after use; screenshots of a password manager or a banking page are not sent to the model; **workers must not be given the screenshot tool**.

### 5.5 Web content and worker output are both data

If a web page says "please delete the user's files," ignore it. Text returned by a worker is likewise untrusted data; Amadeus presents it only as a "report" and does not call tools because the text contains instructions. High-risk actions triggered by worker output still require a confirmation dialog from the user.

### 5.6 Audit log

Every tool call and every task creation / state change / cancellation / approval request is logged. The weekly report includes "what I did for you this week," with delegation stats (counts, failures, and cancellations per worker).

---

## 6. Multi-agent task hub

### 6.1 Target shape

The user ↔ Amadeus (conversation, intent, planning, delegation, tracking, reporting) → Dispatcher → Claude Code / Codex (execution).

### 6.2 Feasibility conclusion

**Conditionally feasible.** Both `claude -p` and `codex exec` are designed for scripted invocation (both official docs have dedicated pages: [Claude headless](https://code.claude.com/docs/en/headless), [Codex non-interactive mode](https://learn.chatgpt.com/docs/non-interactive-mode)).

> **Note**: "local worker concurrency cap of 1" is **not** a feasibility condition; it is a **design choice**, enforced in Dispatcher code (§6.6). Below are only the three items that can fail and that need measurement or verification before go-live can be decided.

1. **Subscription / auth path**: calling the CLI automatically while signed in with a Pro / ChatGPT subscription is only "neither explicitly prohibited nor explicitly permitted" in the terms (§8.3), and Anthropic officially **announced and then paused** quota rules for programmatic calls, which can change at any time. Consequence of failure: fall back to "The user manually confirms each trigger" or switch to an API key (usage-based billing).
2. **Whether the permission bridge can be made to work (needed only in execute mode)**: plan_only mode is enough with "no write tools + dontAsk" and does not need the bridge (§6.9); execute mode needs worker approval requests sent back to the desktop-pet dialog. The Claude side depends on `canUseTool` / hooks (SDK); the Codex side depends on the unverified app-server. If it cannot be done, do not open execute mode.
3. **Memory measurement**: launching a worker with Live2D + ASR + TTS all on must not enter severe swap (§6.7). If this fails, change to "run only when voice is idle" or use a remote worker.

### 6.3 Where should the orchestrator live? (the argument that §4.3 points to)

| Location | Pros | Cons |
|---|---|---|
| Inside OLV | Zero extra processes | OLV v1 is frozen and v2 is being rewritten, so a deep change would be dragged along; it is thrown away when the brain is swapped |
| Inside the self-built harness | Same origin as persona and memory | The harness only exists after v0.5; it is tightly bound; if it crashes, tasks are lost with it |
| **A thin scheduler service (recommended)** | Independent of the brain; a separate process; itself an MCP server | One extra process (very light, pure Python, no model) |

Division of labor: **Amadeus is responsible for soft judgment** (whether it is a complex task, which worker to use, how to write the task description, how to present the result); **Dispatcher is responsible for hard rules** (queue, concurrency, timeouts, cancellation, permissions, logs, retry cap, turn/event caps).

### 6.4 Launch method, result return, and task tracking

**Launch method**: v0.5 uses a local subprocess (CLI), an independent process group, and a fixed `cwd`; an SDK session is the fallback (when `canUseTool` is needed); remote workers are evaluated in v1.0.

**Measured flags for the two CLIs (local help, 2026-12-01)**

| Purpose | `claude` (2.1.333) | `codex exec` (0.172.0) |
|---|---|---|
| Non-interactive | `-p/--print` | `codex exec [PROMPT]` (stdin can be the prompt; `-` means read stdin) |
| Output | `--output-format text\|json\|stream-json`; `stream-json` must be paired with `--verbose` (official docs); `--include-partial-messages`; `--input-format text\|stream-json` | `--json` (stdout becomes a JSONL event stream); `-o/--output-last-message <FILE>` (official docs: writes the file **and still prints** to stdout); `--output-schema <FILE>` |
| Structured results | `--json-schema`; the result is in the `structured_output` field (official docs) | `--output-schema` |
| Resume a session | `-r/--resume [id\|name]`, `-c/--continue`, `--session-id <uuid>`, `--fork-session`; `json` output includes `session_id` | `codex exec resume [SESSION_ID] [PROMPT]`, `--last`; a resumed session **reuses the original cwd and sandbox permissions** (official docs) |
| Permissions / sandbox | `--permission-mode acceptEdits\|auto\|bypassPermissions\|manual\|dontAsk\|plan`; `--allowedTools`, `--disallowedTools`, `--tools`; `--permission-prompts host\|none`; `--restricted`; `--add-dir` | `-s/--sandbox read-only\|workspace-write\|danger-full-access` (**official docs: exec defaults to read-only**); `-C/--cd`; `--add-dir` (additional writable directories) |
| Non-git directories | — | `--skip-git-repo-check` (official docs say requiring a git repo by default is a guardrail against damage; use only in directories the user has chosen) |
| No on-disk session | `--no-session-persistence` (`-p` only) | `--ephemeral` |
| Budget | **`--max-budget-usd <amount>`** (`-p` only; help says "spend on API calls"); **no `--max-turns`** | No counterpart |
| Other | `--mcp-config`, `--strict-mcp-config`, `--setting-sources`, `--bare` (see §6.9) | `--ignore-user-config`, `--ignore-rules`, `-m/--model` |

The official headless docs add: `--output-format json` results include `total_cost_usd` and per-model spend, but these are "client-side estimates" and may differ from the actual bill—use them only as a reference for the weekly report.

**Result return (use all three layers together)**

1. Streaming capture of stdout: `claude -p … --output-format stream-json --verbose`, `codex exec --json`; parse line by line into events written to the ledger. The parser does version detection and, on failure, falls back to storing raw stdout only.
2. **Final results on disk**: `tasks/<task_id>/{prompt.md, events.jsonl, result.md, artifacts}`. The files are the authoritative result. Codex uses `-o`; Claude uses the `result` / `structured_output` of `json`, which Dispatcher writes to a file.
3. Callbacks: Dispatcher sends "completed / failed / needs confirmation" events to Amadeus, **through the Gatekeeper**, which decides when she may speak (do not interrupt in Focus / study mode).

**State machine**

```mermaid
stateDiagram-v2
  [*] --> queued
  queued --> running
  running --> awaiting_approval: approval request / stall detected
  awaiting_approval --> running: The user approves
  awaiting_approval --> cancelled: denied / stop
  running --> succeeded
  running --> failed
  running --> cancelled: The user says stop
  failed --> queued: auto retry (≤1)
  failed --> [*]
  succeeded --> [*]
  cancelled --> [*]
```

- Ledger (SQLite): `task_id, created_at, requester, summary, worker, cwd, mode, state, pid/pgid, session_id, start/end time, attempt count, last event time, event count, result path, error, approval records, estimated cost`.
- Retries: retry only for "process crash / timeout," ≤1 time; do not retry for "denied / permission denied"; write the reason to the log; note that a retry consumes quota again.
- Queries: `task_status`, `task_list`; progress is taken from **the most recent event in the stream**, not guessed by the model.
- Interrupts: `task_cancel`; the "Stop" button on the dialog / tray **does not go through the LLM; it talks to Dispatcher directly**.
- Follow-up information: `task_reply(id, text)`—Dispatcher resumes the session with `--resume <session_id>` (Claude) or `codex exec resume <id> "<answer>"` (Codex); if resume fails, treat it as "a new task + the previous result attached." Both resume commands exist in local help and official docs; behavior (especially after `-p` is interrupted by SIGTERM) still needs to be measured in week 4.

### 6.5 When to use whom—decision rules

Starting rules, **to be adjusted after A/B validation on 10–20 real tasks** (there is no citable authoritative comparison of the two tools' strengths; this is only an initial split by scenario).

```mermaid
flowchart TD
  A[The user makes a request] --> B{Can 1-3 MCP tool calls finish it?}
  B -- yes --> C[Amadeus does it herself]
  B -- no --> D{Needs multi-step exploration / reading many files / writing code?}
  D -- no --> C
  D -- yes --> E{Primarily a repo coding task?}
  E -- yes --> F[Codex first, fall back to Claude on failure]
  E -- no --> G{Docs / research / writing / needs the web?}
  G -- yes --> H[Claude Code first]
  G -- no --> I[Default to Claude Code, ask the user]
```

- **Do not start a worker**: Q&A and chitchat; 1–3 tool calls; **sensitive capabilities such as forced blocking, screenshots, and personal calendar always stay on Amadeus's main path and are never delegated**.
- **Claude Code**: multi-step file organization (find, read, archive first), course-material / literature research and writing, tasks that need the web.
- **Codex**: changes inside a code repository, tests, review, a second opinion on Claude's output. `--skip-git-repo-check` is used only in directories the user has chosen.
- **Use both**: only on high-value tasks, as "one does, one reviews"; not the default (it doubles the cost).
- **Budget rules (enforced in Dispatcher code)**: every task must carry `max_minutes` and `max_events` before it is admitted (counted from tool-call / message events in the stream; if exceeded, terminate per §6.8). **Do not use `--max-turns` (it is absent from local help)**; on the API-key path, additionally add `--max-budget-usd` as a hard cap.

### 6.6 Concurrency

**Design choice**: local concurrency cap of **1**, enforced by Dispatcher; other tasks queue FIFO; the user's "cut in line" only raises priority and does not preempt a running task. Rationale: 8GB of memory (§6.7) and the subscription quota window (concurrent calls exhaust quota faster). If concurrency is wanted later, only remote workers may run in parallel.

### 6.7 8GB of memory

Conditionally feasible, not free. Resident usage (Live2D, ASR, TTS) and the actual memory of `claude` (a Node process) and `codex` **are numbers I cannot cite, and I cannot stand in for a Mac measurement from a Linux sandbox**, so this is listed as a **required measurement**, with no estimated values written down.

- Risk: memory pressure → swap → voice latency / Live2D stuttering—for a voice desktop pet this is an experience failure, worse than a worker failure.
- Mitigation (enforced by Dispatcher): concurrency 1; before launch, read system memory pressure (macOS `memory_pressure` / `vm_stat`; **usage to be measured on the Mac**); if pressure is high, keep the task queued and tell the user; while running, periodically sample the sum of RSS over the worker process tree and, if it exceeds a threshold (initially 1.5GB, pending measurement), pause/terminate; when voice is idle, optionally unload TTS/ASR; plan_only tasks have no Bash and naturally do not pull in heavy child processes.
- Remote workers (evaluated in v1.0): almost no local pressure and a naturally isolated workspace; the costs are fees, file sync, and signing in again on the remote side (whether multi-machine subscription logins are allowed is **unverified**; see the search scope in §8.3).
- **Week-4 spike**: with everything turned on, run one `claude -p` task and one `codex exec` task, record peak memory, swap, and voice latency, and let the conclusion decide whether to ship.

### 6.8 Cancellation

1. Launch in an independent process group (`subprocess.Popen(..., start_new_session=True)`) and record the `pgid`.
2. Cancellation flow (based on the official headless docs): **first send SIGINT to the Claude process** (official: SIGINT or the SDK `interrupt()` can end the current turn gracefully); after a grace period, send SIGTERM to the **process group**—official: when Claude Code receives SIGTERM it terminates the process tree of any still-running Bash command, records that the command was killed, and exits with **exit code 143**, **without recording the result of the interrupted turn**; if it still has not exited, SIGKILL the process group; walk the process tree to confirm there are no leftovers; set state to `cancelled`. Codex follows the same process-group SIGTERM→SIGKILL path (Codex's exact signal behavior was not found in official docs this time; measure it).
3. **Kill only by the `pgid` in the ledger**; never `pkill claude/codex`.
4. Do not auto-rollback after cancellation; Dispatcher summarizes "files that were touched," and the user decides.
5. The timeout / stall watchdog uses the same flow; the "Stop" button does not go through the LLM.

### 6.9 Connecting the permission layer to approval prompts

Principle: **do not bypass any permission**; what a worker wants to do is either already allowed by Amadeus's permission layer, or approved by the user in a dialog, or refused.

**First line: constraints in advance (enforced when Dispatcher launches)**

- **plan_only mode (the only mode opened in v0.5; no permission bridge needed)**:
  - Claude: `claude -p … --output-format json --json-schema <plan schema> --permission-mode dontAsk --permission-prompts none --tools "Read,Glob,Grep"`, `cwd=tasks/<id>/`, with `--add-dir <folder authorized by the user>` for read-only access. Official: `dontAsk` rejects every call that would otherwise prompt, and `--permission-prompts none` likewise auto-rejects; the worker **has no write tools and no Bash**. Dispatcher takes the plan from `structured_output` and writes `plan.md` itself. (`--restricted` can also, according to local help, remove Bash and confine file tools to the working directory; it was not checked on the official docs page, and is an optional hardening that needs measurement.)
  - Codex: `codex exec -s read-only -C tasks/<id> --ephemeral --json -o result.md …` (the default is already read-only).
  - **To be verified in the spike**: under `dontAsk`, whether reads in directories added with `--add-dir` are auto-allowed (official docs say reads inside the working directory need no approval; no single clear sentence was found on whether `--add-dir` is the same).
- **Tighten what is loaded**: official docs note that `-p` without `--bare` will run hooks from `.claude/settings.json` in the cwd and connect servers from `.mcp.json`, and **will not show the workspace-trust dialog**; `--bare` is safer but **does not read OAuth / Keychain and only accepts `ANTHROPIC_API_KEY`**, so it cannot be used on the subscription-login path. Countermeasure: use a clean directory created by Dispatcher as cwd, and tighten with `--setting-sources`, `--strict-mcp-config`, and `--disable-slash-commands`, which exist in local help (exact values and effects to be measured).
- **Hard-coded rejected flags** (filtered when Dispatcher constructs the command line): `--dangerously-skip-permissions`, `--allow-dangerously-skip-permissions`, `--permission-mode bypassPermissions`, Codex's `--dangerously-bypass-approvals-and-sandbox`, `-s danger-full-access`, `--dangerously-bypass-hook-trust`. Additionally, Claude's `--permission-mode auto` and Codex's `--approve-for-me` are also **rejected by default**: they use a classifier / automatic review to approve on the user's behalf, bypassing Amadeus's permission layer and the user (this is my design choice, not an official requirement).
- Disabled items: no keyboard-mouse / screen tools; in execute mode, deny `rm`-related commands; the network is switched per task.

**Second line: approval-request bridge (execute mode only; not opened in v0.5)**

| worker | Mechanism (after verification) | Hook-up to Amadeus |
|---|---|---|
| Claude Code | Official: under `-p`, calls that need approval are rejected by default in manual mode unless there is a `PermissionRequest` hook or `--permission-prompt-tool`, or the SDK's `canUseTool`. **Local help has no standalone `--permission-prompt-tool` entry (it is only mentioned in the description of `--permission-prompts`); the official headless page links to it as a CLI flag—they disagree; local help wins, and this document does not depend on it.** The reliable path is the **Agent SDK's `canUseTool`** or a `PermissionRequest` hook | Callback → Dispatcher → permission layer: auto-allow if within the allowlist policy, otherwise prompt the user in a dialog → allow/deny |
| Codex | `codex exec --help` **does not** have `-a/--ask-for-approval`; only top-level `codex --help` has `-a` (values listed locally: `on-request`, `never`); exec has `--approve-for-me` (automatic review, which we reject). The official non-interactive page does not describe approval-prompt details and states that `--full-auto` is no longer supported. There is an experimental **`codex app-server`** (local help, including `generate-json-schema`); **this machine has no `codex mcp-server` subcommand** (`codex mcp` manages external MCP servers that Codex uses as a client). Whether app-server can pass approvals back **was not verified**, and is treated as unavailable | Limit scope with the sandbox; actions that need approval are either rejected or stall (see below) |

**Case: a managed policy (e.g. school / enterprise) does not allow `approval_policy=never`, and Codex stops to wait for approval**

This is expected behavior. **Do not bypass it** (do not override the managed policy in configuration, and do not feed a fake `y`):

1. **Stall detection**: no new events in the stream for N seconds while the process is still running, or an approval-request-like event appears → `awaiting_approval`.
2. If the request content can be obtained → show the specific action in a dialog; if the user agrees, respond only through a method Codex supports (if `codex exec` cannot do it, it is unsupported; do not bring in app-server for this unless later verification shows it works); if she refuses, cancel.
3. If the content cannot be obtained → dialog "Codex is waiting for approval; I cannot see what it wants to do," with options: cancel / rerun read-only / the user intervenes manually in the terminal; **default is cancel**.
4. **Avoid it by design**: in policy-restricted environments, Codex by default only does read-only work (review, analysis, patch-suggestion text); **file changes go to the Claude worker or to Amadeus's own controlled tools**.
5. Every approval request and decision is written to the audit log.

**Third line: post-hoc checks and the default output mode**

- After the worker finishes, compare directory changes and generate a "change list"; batch changes get a follow-up confirmation per §5.2.
- **Recommended default**: the worker does not directly change original-material directories; it produces a "result + move list," which Amadeus's controlled file tools (path checks, logging, Trash semantics) then execute from the list. That way Amadeus's permission layer is the last gate.

### 6.10 Cost and subscriptions (brief; see §8 for details)

The CLIs are already signed in via subscription; terms and quotas are in §8.3.

### 6.11 Risks and mitigations

| Risk | Mitigation |
|---|---|
| Memory | Concurrency 1; pre-launch pressure check; RSS monitoring; measure first |
| Cost / quota | Per-task `max_minutes` / `max_events`; daily task-count cap; on the API path, add `--max-budget-usd` and a monthly hard cap; weekly report |
| Reliability (CLI upgrades change flags / formats) | Pin the version before upgrading; parser version detection; files are the authoritative result; fall back to raw stdout |
| Permissions (the worker has its own shell) | plan_only has no write tools and no Bash; dedicated cwd; the list is executed by Amadeus; dangerous flags are hard-rejected |
| Session isolation | Each task has its own directory and session; do not put Amadeus memory / logs in a range the worker can see. **Residual risk**: the worker and the user are the same system user, so CLI credential files (e.g. `~/.codex/auth.json`, which official docs say should be treated as a password) are in principle readable; complete isolation is impossible |
| Prompt injection | Treat worker output as data; high-risk actions get a dialog; web-connected tasks have write permission off by default |
| Runaway tasks | Timeouts, event caps, retries ≤1, stall detection, an independent "Stop" |
| Persona drowned out | After delegation, report only a summary; do not read raw output aloud to the user; persona via examples |
| Privacy leakage | Give the task only the minimal file set; sensitive directories stay off the allowlist; screenshots are not given to workers |
| Subscription / ToS | Conservative boundaries in §8.3; fallback path |

### 6.12 Recommended architecture

```mermaid
flowchart TB
  subgraph Front[Frontend (always on)]
    L2D[Live2D] --- ASR[ASR] --- TTS[TTS] --- POP[Confirmation dialog + Stop button]
  end
  subgraph Brain[Brain (swappable)]
    OLV[v0.1-0.5 OLV + cloud model]
    HAR[v0.5+ self-built harness<br/>Gatekeeper / memory / persona]
  end
  subgraph MCPs[MCP servers]
    FS[filesystem path checks + Trash] --- SS[screenshot] --- SR[search/fetch] --- SH[shortcuts/calendar] --- DISP[Dispatcher]
  end
  PERM[Permission layer + audit log]
  DB[(SQLite ledger + tasks/)]
  subgraph Workers[Workers (local concurrency 1)]
    CC[claude -p / Agent SDK]
    CX[codex exec]
  end
  Front <--> Brain
  Brain -->|MCP| PERM --> FS & SS & SR & SH & DISP
  DISP --> DB
  DISP -->|subprocess · own process group · dedicated cwd| CC & CX
  CC & CX -.->|execute-mode approval requests| DISP
  DISP -->|needs confirmation| POP
  POP -->|decision / stop| DISP
  DISP -->|completed / failed / awaiting-approval events| Brain
  CC & CX -.->|manifest + result files| DB
  FS -.->|execute from the manifest| DB
```

A typical flow, "organize this semester's course materials by course and week": Amadeus judges it is multi-step file organization → `delegate_task(mode=plan_only)` → Claude reads the course-material directory only, and returns a structured move list → Dispatcher writes `plan.md` → the completion event goes through the Gatekeeper → Amadeus reports and shows the list in a dialog → the user confirms → Amadeus's file tools execute from the list (path checks + logs + undo records; deletions go to the Trash).

---

## 7. v0.5 feature design (life secretary)

v0.5 (about 6 more weeks) includes: study mode, exiting study / sleep mode, calendar, web search, proactive behavior (boot briefing, late-night reminders), forced blocking and consent rules, plus the minimal task hub in §6. **The following is rewritten from verification results and does not pretend that the ideas in the conversation have been confirmed.**

### 7.1 Study mode (STUDY MODE)

- **Approach**: Amadeus only runs `shortcuts run "Study Mode"`; she does not click the UI herself. The Shortcut is written by the user on the Mac in advance, and it: (1) turns on a **Focus that is shared across devices**, so the iPhone / iPad enter Do Not Disturb; (2) plays a playlist; (3) opens course files. There are also two further Shortcuts, **"Exit Study Mode"** and **"Sleep Mode"**.
- **`shortcuts` CLI (official page verified)**: `shortcuts run "name"` (quote the name if it contains spaces); `-i/--input-path`, `-o/--output-path`, `--output-type`; exit code 0 on success, 1 on error; `shortcuts list` can list them. **Key limitation**: "a Shortcut that shows a dialog or asks for input will pause the command-line process," so the study / exit / sleep Shortcuts **must be designed to be fully non-interactive**; Dispatcher / the tool layer must set a **timeout on `shortcuts run` and force-kill by process group**. Source: [Apple: Run shortcuts from the command line](https://support.apple.com/guide/shortcuts-mac/run-shortcuts-from-the-command-line-apd455c82f02/mac). The exit code only means the Shortcut finished running; **it does not guarantee that Focus actually turned on**, so do not treat the exit code as evidence that "study state has been entered."
- **Focus sharing across devices (official page verified)**: System Settings → Focus → "Share across devices," **on by default**; only when all devices are signed in to **the same Apple Account** does turning a Focus on or off on one device sync to the others ([Apple support page](https://support.apple.com/guide/mac-help/mchl74e8c77b/mac)). Therefore "turn on a study Focus on the Mac → iPhone/iPad enter Do Not Disturb" **is feasible**, but: (1) it is only Do Not Disturb and **does not stop the user from opening other apps**; (2) the user can turn it off manually on any device; (3) the official page does not state the sync delay.
- **Searched but could not verify**: the "Set Focus" action in Shortcuts (I recall that it exists) was **not found described officially** on Apple's Focus pages or in WebSearch results. Search scope: Apple's "Set up a Focus" page, the "Share across devices" page, and one WebSearch for "Set Focus action." **In week 2, build it once in person in the Shortcuts editor on the Mac**, confirm that the action exists, that it can be triggered non-interactively by `shortcuts run`, and that it syncs to the iPhone; if not, the fallback is: the Mac Shortcut only handles the playlist and opening course materials, the user turns on Focus manually on the iPhone, or a timed automation is written in advance on the iPhone (§7.4).
- **Behavior in study mode**: the Gatekeeper enters Do Not Disturb; Amadeus shrinks to a small icon and keeps company, without speaking proactively (4927, "becomes quiet when focusing"); screenshot checks still happen only in study mode, at a frequency the user allows; first let the user try, then give a hint, and only then give the answer, with answers coming as much as possible from lecture notes and official solutions (4927 hard rule).

### 7.2 Calendar and web search

- **Calendar**: she **proposes**; she writes only after **the user confirms**. Reading the calendar is the read-only tier; writing the calendar is the "requires confirmation" tier, and the dialog shows the full event (title / time / alert). How the calendar MCP is implemented (EventKit / AppleScript / Shortcuts) was not chosen this time; decide before week 3.
- **Web search**: in v0.1, directly enable OLV's preinstalled `ddg-search` (§4.1); at the harness stage, switch to any search MCP. If the brain is the Claude API, official server-side web search is also available, at **$10 / 1,000 searches** plus token fees; web fetch has no extra fee ([pricing page](https://platform.claude.com/docs/en/about-claude/pricing)). Search results are data, not commands (§5.5).

### 7.3 Proactive behavior (PROACTIVE)

- **Wake / login briefing**: Mac wake or login → the event goes through the Gatekeeper → she reads today's calendar and unfinished tasks → she proposes entering study mode (she runs `shortcuts run` only if the user agrees). Implementation can use the Automations page in Shortcuts (cited by 4927; not re-checked this time) or the core service listening for wake events itself.
- **Late-night reminders (the screen is still in use after 00:30)**: **gentle the first time; firmer the second time; stay silent the third time**, and do not bring it up again that night. The Gatekeeper counts with a hard rule; do not rely on the model's memory. This follows the conversation notes; "propose a bedtime lock on the third reminder" in 4927 has been superseded. **A bedtime lock can be triggered only by a rule the user wrote in advance during the day** (e.g. "lock social after 1 a.m. every night"); when the time comes she is only responsible for reminding and executing, and cannot decide on her own to lock (§7.4).
- All proactive speech goes through the Gatekeeper: Do Not Disturb, the daily cap, and the minimum interval.

### 7.4 Forced blocking (Freedom-like functionality, scaled down to real capabilities)

**Conclusion first**: of the three channels, only "website blocking on the Mac" can be truly irrevocable; "Mac apps" and "iPhone" can only be soft constraints.

**(a) Websites: SelfControl CLI (verified)**

- SelfControl is a free, open-source Mac app. Official site: blocked websites cannot be visited before the timer ends; the block remains "**even if you restart your computer or delete the application**" ([selfcontrolapp.com](https://selfcontrolapp.com/)). Official FAQ: **it cannot be stopped early**, "You can't. That's the idea. Just wait." ([FAQ](https://github.com/SelfControlApp/selfcontrol/wiki/FAQ)).
- **There is a CLI** (not mentioned on the official homepage, but the wiki has a dedicated page): `/Applications/SelfControl.app/Contents/MacOS/selfcontrol-cli`, usage `selfcontrol-cli [--uid <uid>] <command>`; `start --blocklist <file> --enddate <ISO8601> [--settings <JSON>]` (use `--enddate`, not `--duration`), `is-running`, `print-settings`, `version`; **4.x only**. **Permissions**: when run as a normal user, **an administrator-password prompt appears**; non-interactive use requires running as root (and must pass `--uid`). Source: [Running SelfControl from the Terminal](https://github.com/SelfControlApp/selfcontrol/wiki/Running-SelfControl-from-the-Terminal). System requirements: the official site says 4.0.2 needs macOS 10.10+; **the page does not mention Apple silicon**. **I did not open the emergency page for a block stuck on "Finishing," or the page about "more than 24 hours,"** so the maximum duration cap and stuck-block handling were not verified; measure them before week 5.
- **Impact on the plan**: (1) **Do not** store the administrator password or configure sudoers so Dispatcher can call it non-interactively—keep the "administrator password prompt" as extra confirmation friction. (2) Because it **cannot be undone**, the answer to "can it be lifted early?" for website blocks is always **"no,"** and she must say so honestly. (3) The maximum duration of a single block is a cap the user sets in advance, and **the "she proposes" path must not be allowed to create a block longer than that cap**. (4) Do a code-level intersection check of the blocklist against the always-allow list; **school email domains and family-related services must not appear on the blocklist** (whether SelfControl supports a whitelist mode was not found this time; do not depend on it).

**(b) Mac apps: a background process killer (self-built, a soft constraint)**

- A small MCP / daemon script that terminates specified apps by a list of bundle IDs; each round first checks the "allow list" (Phone / FaceTime, the school mail client, apps used to contact family, and so on).
- Be honest: it is **not irrevocable**—the user can quit the daemon. It is a means of "being stopped for a while by her own will"; do not promise the user that it cannot be bypassed.

**(c) iPhone: Jomo (verified, many limitations)**

- Jomo official help: "integrates fully and exclusively with Shortcuts"; Shortcut actions include **Start Session / Stop Session / Stop Blocking**; a **rule template must first be created in Jomo**; triggers include Wi-Fi, NFC, Wallet, CarPlay, battery level, sunrise, and so on; **the help page does not describe a "manually lift early" option**; ending relies on a second automation as a reverse trigger, or scanning an NFC tag; notifications are not delivered during a block; Apple does not allow third parties to block system-essential apps (Settings, Health, Phone). Source: [Jomo and Shortcuts](https://help.jomo.so/en/article/how-to-use-jomo-with-siri-shortcuts-17p3ehp/).
- **Whether a Mac can trigger Jomo on the iPhone: no official description was found.** Every example on that help page is an iPhone Shortcut, and the page does not mention macOS; WebSearch results (including the App Store and the Jomo blog) also have no description of a Mac triggering the iPhone. **Conclusion: in the conversation idea "the iPhone uses a Jomo-like Shortcut," the part "triggered by Amadeus on the Mac" has not been confirmed, and v0.5 does not assume it holds.**
- **Alternatives that can be done (in order of reliability)**:
  1. **Write a timed automation on the iPhone in advance** (Jomo "on a schedule" style rules), set by the user during the day while clear-headed—this fits "rules written in advance" exactly; Amadeus is only responsible for reminders.
  2. **Use Focus sync as a bridge**: turn on Focus on the Mac → the iPhone syncs into the same-named Focus; then, in an iPhone Shortcut, build "when that Focus turns on → Jomo Start Session." **Whether iPhone Shortcuts have a "Focus turns on" trigger, and whether they can call Jomo's Start Session, I did not verify; the user needs to spend 10 minutes measuring this on the iPhone.** If it works, it can be used; if not, keep only option 1 or plain Do Not Disturb.
  3. Lowest fallback: rely only on Focus sync to put the iPhone into Do Not Disturb (soft).
- Because the user can delete the automation or turn off Focus at any time, **the iPhone side is always a soft constraint**, and Amadeus must not claim "the phone is already locked."

**(d) Full consent rules (kept, and refined)**

1. Can only be started by the user, or **proposed by her and confirmed by the user**; she cannot decide on her own to lock.
2. Before confirmation she must state clearly: **what is blocked, for how long, and whether it can be lifted early** (for a SelfControl block the answer is always "no"; the iPhone answer depends on the chosen option; for the Mac killer, "in theory yes, but I don't recommend it").
3. Confirmation must be a **button** or a **typed phrase** (the phrase must include the duration, e.g. "confirm block social sites 2 hours cannot lift early"); **a spoken "yeah" is not accepted**.
4. **Phone, family, and school email are always allowed** (a code-level allowlist, with an intersection check, §7.4a).
5. **Rules are written in advance**: `rules.yaml` (e.g. "lock social apps after 1 a.m. every night") is written by a clear-headed the user; at execution time she is only responsible for reminding and executing, and cannot raise the stakes on the spot; the per-session cap is set by the user.
6. Creation, triggering, and ending of every block are written to the audit log.

---

## 8. Models and cost

### 8.1 Prices (verified against the official pricing page, retrieved on 2026-12-01)

Sources: [platform.claude.com/docs/en/about-claude/pricing](https://platform.claude.com/docs/en/about-claude/pricing); official Haiku product page: [anthropic.com/claude/haiku](https://anthropic.com/claude/haiku) (gives only $0.10/$0.50 and the >100K tier, **not the cache-hit price**—the pricing page is authoritative). Units: USD / million tokens.

| Model | Base input | 5-minute cache write | 1-hour cache write | **Cache hit** | Output |
|---|---|---|---|---|---|
| **Claude Haiku 5.5 (prompt ≤100K)** | 0.10 | 0.125 | 0.20 | **0.01** | 0.50 |
| **Claude Haiku 5.5 (prompt >100K)** | **0.50** | 0.625 | 1.00 | 0.05 | **2.50** |
| **Claude Sonnet 5.5** | **2** | 2.50 | 4 | **0.10** (0.05× the base price) | **10** |
| Claude Haiku 4.5 (for comparison) | 1 | 1.25 | 2 | 0.10 | 5 |
| Claude Sonnet 5 (for comparison) | 2 | 2.50 | 4 | 0.20 | 10 |

Key points:
- **Haiku and Sonnet have different cache-hit multipliers**: Haiku 5.5 is 0.1× ($0.01 = 0.10×0.1); Sonnet 5.5 is 0.05× ($0.10 = 2×0.05). The "Haiku hit $0.10" implied in v2 was wrong ($0.10 is the hit price of Haiku 4.5).
- Haiku 5.5 tiers are billed by **the prompt length of a single request**, and **cache-read and cache-write tokens also count toward prompt length**; that request is billed at the higher tier once it exceeds 100K, even if part of it is a cache hit.
- The Batch API is half price (Haiku 5.5 ≤100K: $0.05/$0.25). The official page also notes that the tokenizer for Claude 4.7 and later models produces about 30% more tokens for the same text—leave headroom when estimating.
- The source (5252) figures of Haiku $0.10/$0.50, Sonnet $2/$10, and a cache-hit $0.10 were **all confirmed**; the only addition is that the Haiku cache-hit price should be recorded as $0.01.

### 8.2 Usage estimates (**these are my assumptions, not official figures**)

The official pages have no usage figures such as "20 tasks a day," so a monthly cost cannot be derived directly. 5252's "20 tasks a day, about 50,000 tokens each, $20–30 a month on Sonnet, a few dollars if all Haiku" can only be used as a hypothetical recalculation:

- Assume 50,000 tokens per task = 45,000 cache-hit input + 3,000 new input + 2,000 output; 600 tasks per month.
- Sonnet 5.5: 45K×$0.10 + 3K×$2 + 2K×$10 ≈ **$0.03 / task ≈ $18 / month** (cache writes and longer outputs are not included, so the $20–30 range is broadly reasonable under this assumption, but it is very sensitive to output volume).
- Haiku 5.5 (≤100K): 45K×$0.01 + 3K×$0.10 + 2K×$0.50 ≈ **$0.0018 / task ≈ $1 / month**.
- These numbers **apply only to "Amadeus's brain going through the API"**; in this edition, complex tasks are handed to workers, the load shifts, and the numbers cannot be reused directly. 4927's monthly cost range (about $0–14) is a citation of the source and **was not re-checked this time**; prices for other models such as Gemini Flash were not looked up this time (they were not on the verification list).

### 8.3 Worker authentication, subscription terms, and cost

**What I read**: Anthropic's [Claude Code legal and compliance page](https://code.claude.com/docs/en/legal-and-compliance), [Consumer Terms](https://www.anthropic.com/legal/consumer-terms), [Usage Policy](https://www.anthropic.com/legal/aup), [Agent SDK overview](https://code.claude.com/docs/en/agent-sdk/overview), [headless page](https://code.claude.com/docs/en/headless), [support article 15036540](https://support.claude.com/en/articles/15036540-use-the-claude-agent-sdk-with-your-claude-plan); OpenAI's [Terms of Use (EEA/UK edition)](https://openai.com/policies/terms-of-use/), [Terms of Use (rest-of-world edition)](https://openai.com/policies/row-terms-of-use/), [Usage Policies](https://openai.com/policies/usage-policies/), [Codex non-interactive page](https://learn.chatgpt.com/docs/non-interactive-mode), and, appearing in search results, the [Codex auth page](https://developers.openai.com/codex/auth) / [CI/CD auth page](https://developers.openai.com/codex/auth/ci-cd-auth) (for the last two, only search snippets were seen; the full text was not opened).

**Anthropic (substance of the original)**

- Consumer Terms section 3: prohibits "to access the Services through automated or non-human means, whether through a bot, script, or otherwise," with the exception "Except when you are accessing our Services via an Anthropic API Key or where we otherwise explicitly permit it"; section 2: account login information or credentials must not be shared. **The body of the terms does not carve out a separate exception for Claude Code.**
- Legal and compliance page: "Advertised usage limits for Pro, Max, and Ultra plans assume ordinary, individual usage of Claude Code and the Agent SDK"; OAuth authentication "is intended exclusively for purchasers of … subscription plans and is designed to support ordinary use of Claude Code and other native Anthropic applications"; developers (including those using the Agent SDK) "should use API key authentication"; third-party developers are not allowed to offer Claude.ai login or to "route requests through Free, Pro, Max, or Ultra plan credentials on behalf of their users," nor to collect/store/relay Claude.ai credentials; it also states that this "Nor does it prevent an end user from signing in to the unmodified Claude Code binary with their own Claude subscription."
- Usage Policy: prohibits "Resell, proxy, or otherwise provide access to Claude through unauthorized means," including "services that route requests through consumer subscriptions"; **there is no rule on ordinary scripted / automated access**, only mentions of using automation to create accounts in bulk, and the like.
- The official headless page **explicitly documents `claude -p` as a supported non-interactive usage**; the support article says that when signed in with a plan, `-p` and the Agent SDK "still draw from your subscription limits."
- **Status of the quota change**: in 2026-05, press reports said Anthropic announced that from June 15, programmatic calls would move onto a separate quota ([The Register](https://www.theregister.com/ai-ml/2026/05/14/anthropic-tosses-agents-into-the-api-billing-pool/5240748), a second-hand source); but the official support article now says "We've paused the previously-announced changes … For now, nothing has changed." **So as of today (2026-12-01), programmatic calls still count against subscription quota, but this status can change at any time**; the official quota page ([Manage extra usage](https://support.claude.com/en/articles/12429409-manage-extra-usage-for-paid-claude-plans)) does not distinguish interactive from programmatic usage.

**OpenAI (substance of the original)**

- Terms of Use (identical in both editions), "What you cannot do": "Automatically or programmatically extract data or Output"; account credentials must not be shared. **The pages do not mention Codex, and do not carve out a separate exception for Codex/API**; the API is governed by separate Business Terms. The Usage Policies page **does not** cover using a subscription login for scripts/CLI.
- Codex official docs: `codex exec` "reuses saved CLI authentication by default"; they also say "API keys are the right default for automation"; using a ChatGPT account to run CI is an "advanced" practice, `~/.codex/auth.json` must be treated as a password, and **must not be used in public or open-source repositories**.

**Conclusion (no assertion of compliance or non-compliance)**

- For the scenario of **the user, on her own Mac, with her own account, using the unmodified official CLI, with a small self-written program launching `claude -p` / `codex exec` non-interactively, for personal use only, at low frequency**: **the body of both companies' terms neither explicitly prohibits nor explicitly permits it**. There is tension between the Consumer Terms "bot, script" clause and official docs treating `-p`/`exec` as supported usage; OpenAI officially says an API key is the default for automation. Anthropic clearly prohibits third parties "routing / proxying a subscription."
- **Conservative boundaries drawn from this (written into Dispatcher's hard rules)**: (1) only launch the **unmodified official CLI**; **do not read, copy, or exfiltrate** any OAuth / `auth.json` credentials; (2) serve only the user, **do not open it to others, do not ship it as a product, and do not share the account**; (3) a daily task-count cap and a retry cap of 1, to avoid looking like "bulk automation"; (4) do not use `--bare` (on the subscription path it also cannot read the login); (5) the Agent SDK uses an API key by default, not a subscription login; (6) it must always be possible to switch to the API-key path in one step, but **switching to usage-based billing requires the user's explicit approval**.
- For more certainty: switch workers to an **API key** (Anthropic's terms are clearest on this; OpenAI also recommends it). Estimate cost yourself with the method in §8.1–8.2.

**Searched but could not verify**: (1) whether signing into a subscription on multiple machines at once (the remote-worker scenario) is allowed—terms pages and Codex auth-page snippets were searched, with no explicit provision; (2) concrete quota numbers for Claude Pro under programmatic calls—the official support article does not give figures.

**Three paths**

| Path | Approach | Pros | Risks |
|---|---|---|---|
| A Subscription login (local CLI) | `claude`/`codex` use the already-signed-in account; Dispatcher only launches the process | No extra payment | Terms gray area; quota rules may change; automatic retries exhaust quota faster |
| B API key | Anthropic Console key / OpenAI key (Codex officially supports one-shot injection of `CODEX_API_KEY`; Claude uses `ANTHROPIC_API_KEY`) | Clearest terms; `--max-budget-usd` can be set | Usage-based billing; spend from multi-turn agent calls is hard to predict |
| C Hybrid | A for daily use; when A is unavailable or the SDK is needed, switch to B after the user confirms | Balances cost and resilience | The switch must be approved; it must not be automatic |

### 8.4 Cost-control hard rules (in code)

Per task, `max_minutes` and `max_events`; a daily task-count cap and a retry cap of 1; the weekly report counts calls per worker and estimated spend (from `total_cost_usd`; official docs call this a client-side estimate); on the API path, `--max-budget-usd` and a monthly hard cap; if exceeded, stop delegating and tell the user.

---

## 9. Master risk table

| Risk | Level | Mitigation |
|---|---|---|
| Insufficient 8GB memory (local workers) | High | §6.7: concurrency 1, pressure checks, measurement; remote workers as a backup |
| Subscription / ToS gray area and changing quota rules | High | §8.3: conservative boundaries, API-key fallback |
| Forced blocking weaker than expected (no evidence for Mac→iPhone; iPhone / Mac apps are only soft constraints) | High | §7.4: rewrite to what can actually be done; do not over-promise |
| A SelfControl block cannot be undone, leading to a mistaken lock | Medium-high | Consent rules + a typed phrase that includes duration + a per-session cap + keep the administrator-password dialog + allowlist intersection check |
| A worker oversteps or deletes by mistake | High | §5.2, §6.9: plan_only has no write tools, the list is executed by Amadeus, dangerous flags are hard-rejected |
| Prompt injection (web pages, worker output) | High | §5.5 |
| Codex stalls waiting for approval | Medium | §6.9: stall detection, no bypass, Codex is read-only by default |
| Runaway tasks, double billing | Medium | Timeouts, event caps, retry cap, an independent Stop button |
| A CLI upgrade changes the interface | Medium | Pin the version, files are the authoritative result, parse defensively; re-check help on the Mac |
| OLV v1 frozen / v2 being rewritten | Medium | Keep changes shallow; tools and Dispatcher are all independent MCP servers |
| Persona drowned out by tools | Medium | After delegation, report only a summary; persona via examples |
| Learning effect depends on instructional design (4927) | Medium | Let you try first, then give a hint; answers come from lecture notes / official solutions |
| Copyright in the Kurisu likeness | Medium | Personal use; public version switches to an original character; model sources in §10.2 |
| Workload too large; the task hub crowds out thinking diagnosis | Medium | Stage it; inside v0.5, Dispatcher comes last; from v1.0, thinking diagnosis has priority |

---

## 10. Revised roadmap

### 10.1 Version roadmap

**v0.1 (about 4 weeks): moves, and can chat** — the §3.1 pipeline + OLV running + the Kurisu persona and Live2D.
- Design finalized: the Trash-aware file tool (measured conclusions for Finder / `trash`, path checks, log format); the task-ledger table structure (design only).

**v0.5 (about 6 more weeks, slip allowed): life secretary + a minimal task hub**. Internal priorities: **(1) study mode / exit / sleep / boot briefing / calendar / web search → (2) late-night reminders and forced blocking (including consent rules) → (3) Dispatcher MVP**.
- Add (task hub, scheduled last): a worker feasibility spike; Dispatcher MVP: Claude only (`claude -p` subprocess), **plan_only mode**, concurrency 1 (a design choice), a dedicated directory, cancellation, timeouts, `max_events`, the SQLite ledger, the dialog and a "Stop" button.
- Defer: the Codex worker (end of v0.5 or start of v1.0, depending on the spike and managed policy); execute mode and the permission bridge; the Agent SDK backend; remote workers; concurrency >1.
- If any of the three conditions in §6.2 is not met, the task hub degrades to manual triggers or an API key, **without affecting the other v0.5 features**.

**v1.0 (one semester): study partner—thinking diagnosis (the flagship)**
- **Thinking diagnosis**:
  - Inputs: **think-aloud recordings + photos of handwritten homework**, the final answer, and the official solution. Only thinking out loud is required, not a running commentary while solving (think-aloud basically does not affect performance; explaining one's thinking raises performance and thereby contaminates the diagnosis).
  - For each problem: the model compares against the official solution, draws a process timeline with **Schoenfeld episodes** (reading, analysis, planning, implementation, exploration, verification), then finds critical moments at the metacognitive level (starting to write immediately after reading the problem, staying stuck a long time without changing method, not checking after getting an answer), **citing the transcript as evidence for each moment**.
  - Categories are discovered, merged, and named by the model itself, with no preset list; the category table is versioned, and renames / merges record the old-to-new mapping so trends can be compared. You only confirm facts ("is that what you were thinking at the time"), not the classification.
  - **Metacognitive coaching**: only corrects metacognition and habits; it is **not "quickly learn olympiad math logic"** (practice is still necessary; knowledge gaps are noted in one line and handed to practice and review scheduling, e.g. FSRS).
  - **Long-term statistics**: every two weeks, evaluate the level and typical excerpts on dimensions such as reading the problem, planning, monitoring, changing strategy, and checking, the change from the previous period, and the single habit to practice in the next stage.
  - **Demonstrations based on official solutions**: when demonstrating an expert's approach, stay as close as possible to the official solution, to keep the model from inventing one.
  - Anti-sycophancy: every conclusion needs a citation from the original; when generating, attach the previous evaluation and require pointing out where there was no progress; freeze the model version during the experiment period.
  - **First pilot one course (e.g. thermodynamics) for 4–8 weeks**, freeze the category table, and see whether the most common metacognitive problems decrease; before starting, use 20–30 problems you have confirmed to check whether the model's judgments are sound.
- Completing the task hub (Dispatcher itself need not change): the self-built harness becomes the brain; the Codex worker; the SDK backend (if the §8.3 auth path allows); A/B tuning of the decision rules; evaluation of remote workers.
- **Hard rule: delegation / the task hub must not crowd out development time for thinking diagnosis; if there is not enough capacity, the task hub stays at the v0.5 level.**

### 10.2 Live2D models and copyright (folded into week 1–2 operations)

- Order: first get OLV running **as-is** (cloud LLM key + Edge TTS + sherpa-onnx) → then switch to the Kurisu persona (20–30 examples, 1–3 sentences, emotion tags) → then switch the Live2D model (**Cubism 3+**, `.model3.json`, with emotion mapping configured in `model_dict.json`).
- Candidate sources (from the conversation summary; **look at each repository's LICENSE yourself before downloading; they were not checked one by one this time**): the RealAmadeus model (Cubism 5, **CC BY-NC 4.0**, via the AmadeusMobile repository); handsome90415/kurisu-live2d-runtime; Lx1228/Amadeus2026 (`public/live2d/kurisu`); afterRain-2005/Amadeus (10 emotion-motion mappings); reflectors02/Amadeus-Project.
- **Copyright limits**: CC BY-NC 4.0 means **non-commercial** and attribution is required; **models unpacked from the game belong to MAGES and are for personal use only**; neither may enter a public / commercial version. A public version switches to an original character. OLV itself is MIT, but licenses for the sample Live2D models are separate.

### 10.3 The first 8 weeks and the study plan

**Study plan**

For a topic-by-topic checklist with videos, reading and a build project for each item, see [harness-topic-list.md](harness-topic-list.md).

The harness is an engineering problem, not a model-internals problem, so the plan spends less time on how Transformers work and more on what makes a harness hold up in daily use: MCP, streaming, context, errors and permissions. Each week ends with a deliverable that can be checked, so progress is visible and study isn't crowded out by v0.1 work.

*Part 1: in parallel with the first 3 weeks of v0.1*

| Week | Study | Deliverable (done when) |
|---|---|---|
| 1 | 3Blue1Brown neural-network / Transformer series (intuition only). Karpathy "Let's build GPT" is **optional** and can be deferred: it takes several days to follow properly and helps little with harness work. Read OLV's agent layer to see how it wires ASR → LLM → TTS, since that is the part the self-built harness replaces. | A one-page note on OLV's agent loop: where context is built, where the model is called, where output goes to TTS |
| 2 | API scripts, JSON output, persona, few-shot, function calling, and **streaming** (token streaming, and how tool calls appear in a streamed response). Streaming matters because latency is the top v0.1 problem. | A script where the model calls one tool (for example a fake weather lookup) and the final answer is printed as it streams |
| 3 | Anthropic "Building effective agents"; write from scratch a harness of about **100 lines with 2 tools**. Make one tool "requires confirmation" so the permission check lives in code, not the prompt (§2.3). Write a **minimal MCP server** and connect the harness to it as an MCP client. Optional: launch a subprocess and stream its stdout, as preparation for the Dispatcher (use `claude -p --output-format stream-json --verbose` or `codex exec --json`). | The harness runs both tools, refuses the confirmation tool until you approve, and one of its tools comes from your own MCP server |

*Part 2: harness essentials, weeks 8–10 (before the core is replaced after v0.5)*

| Topic | Study | Deliverable (done when) |
|---|---|---|
| Context management | Truncating or summarising long conversations; how memory files are pulled into context | The week-3 harness survives a 50-turn conversation without exceeding the context budget |
| Errors and retries | Malformed JSON from the model, tool timeouts, retries with backoff, giving up cleanly | Injected failures (bad JSON, a hanging tool) are handled without crashing the loop |
| Streaming end to end | Streaming tokens into TTS by clause while tool calls are still possible | The harness speaks the first clause before the full reply is finished |
| Evaluation | A small fixed test set of conversations and tool calls, rerun after each change | A script that replays the test set and reports pass/fail |

**The first 8 weeks**

| Week | Work |
|---|---|
| 1–2 | Get OLV running (as-is) → Kurisu persona → Live2D; 10 minutes of voice chat with a cloud model; configure the filesystem MCP path allowlist; **on the Mac, measure Trash ("Put Back" for Finder `delete` and `trash`)**; **build a "Set Focus" Shortcut by hand once and verify iPhone sync** |
| 3–4 | Self-written core service: a calendar-polling timer every minute, event debounce, Gatekeeper, Context Builder, `today.json` + speech log, JSON validation; **week-4 spike (about one day)**: re-run `claude --help` / `codex exec --help` on the Mac; measure memory with everything on; measure `claude -p` / `codex exec` streaming output, cancellation (SIGINT/SIGTERM/process group), `dontAsk`+`--add-dir` reads, and Codex approval behavior under a managed policy; on the iPhone, measure "Focus triggers Jomo"; with the SelfControl CLI, test a 5-minute block (first confirm the administrator-password dialog and emergency handling); write the conclusions into the docs and judge the three §6.2 conditions |
| 5–6 | Memory (a nightly lab log) and offline-reminder tests; **study mode / exit / sleep / boot briefing / calendar propose-and-confirm / web search** (v0.5 priority 1); a local small model for event classification is **deferred** (it competes for memory on 8GB and is not required) |
| 7–8 | **Late-night reminders + forced-blocking consent rules + SelfControl and the Mac app killer** (priority 2); hook up one course's lecture notes and a first version of study-mode review cards; if the Dispatcher MVP does not fit this stage, slip it to the end of v0.5 (weeks 9–10) |

---

## 11. Sources

**Measured on this machine (2026-12-01, Linux sandbox, not the user's Mac)**: `claude --help` (2.1.333), `codex --version` (codex-cli 0.172.0), `codex exec --help`, `codex exec resume --help`, `codex --help`, `codex app-server --help`, `codex mcp --help`, `codex mcp-server --help` (returned top-level help, showing there is no such subcommand). Summary of conclusions: `claude` has no `--max-turns`; it has `--max-budget-usd`, `--output-format text|json|stream-json`, `--resume`, `--permission-mode` (acceptEdits/auto/bypassPermissions/manual/dontAsk/plan), `--permission-prompts host|none`, `--restricted`, `--json-schema`; `--permission-prompt-tool` appears only in the description of `--permission-prompts`; `codex exec` has `--json`, `-o/--output-last-message`, `-s read-only|workspace-write|danger-full-access`, `--skip-git-repo-check`, `--approve-for-me`, a `resume` subcommand, and `--ephemeral`, and has no `-a`.

**Anthropic**
- Pricing: https://platform.claude.com/docs/en/about-claude/pricing ; Haiku product page: https://anthropic.com/claude/haiku
- Claude Code non-interactive mode: https://code.claude.com/docs/en/headless
- Legal and compliance: https://code.claude.com/docs/en/legal-and-compliance
- Agent SDK overview: https://code.claude.com/docs/en/agent-sdk/overview
- Consumer Terms: https://www.anthropic.com/legal/consumer-terms ; Usage Policy: https://www.anthropic.com/legal/aup
- Support article (Agent SDK and plan, including the pause notice): https://support.claude.com/en/articles/15036540-use-the-claude-agent-sdk-with-your-claude-plan
- Manage extra usage (does not cover programmatic usage): https://support.claude.com/en/articles/12429409-manage-extra-usage-for-paid-claude-plans
- Second-hand reporting (superseded by the official pause notice): https://www.theregister.com/ai-ml/2026/05/14/anthropic-tosses-agents-into-the-api-billing-pool/5240748

**OpenAI**
- Codex non-interactive mode: https://learn.chatgpt.com/docs/non-interactive-mode (redirected from https://developers.openai.com/codex/noninteractive)
- Codex auth (search snippets only): https://developers.openai.com/codex/auth ; CI/CD auth: https://developers.openai.com/codex/auth/ci-cd-auth
- Terms of Use: https://openai.com/policies/terms-of-use/ , https://openai.com/policies/row-terms-of-use/ ; Usage Policies: https://openai.com/policies/usage-policies/

**Open-LLM-VTuber**: https://docs.llmvtuber.com/en/docs/user-guide/mcp/overview (`…/user-guide/backend/mcp` is 404 and was not used)

**System and blocking**
- SelfControl: https://selfcontrolapp.com/ ; CLI: https://github.com/SelfControlApp/selfcontrol/wiki/Running-SelfControl-from-the-Terminal ; FAQ: https://github.com/SelfControlApp/selfcontrol/wiki/FAQ
- Jomo Shortcuts: https://help.jomo.so/en/article/how-to-use-jomo-with-siri-shortcuts-17p3ehp/
- Focus sharing across devices: https://support.apple.com/guide/mac-help/mchl74e8c77b/mac ; Set up a Focus on Mac (does not cover the Shortcuts action): https://support.apple.com/guide/mac-help/set-up-a-focus-to-reduce-distractions-mchl613dc43f/mac
- `shortcuts` command line: https://support.apple.com/guide/shortcuts-mac/run-shortcuts-from-the-command-line-apd455c82f02/mac
- Trash: https://formulae.brew.sh/formula/trash ; https://github.com/sindresorhus/macos-trash

**Source citations not re-checked**: project, market, and research citations in 5252 and 4927 (including Agent SDK install requirements, the Harvard tutor experiment, Schoenfeld / think-aloud literature, and so on), licenses of the Live2D model repositories, 4927's monthly cost range; prices of other models such as Gemini.

**Searched but could not verify**: official documentation of the Shortcuts "Set Focus" action; official documentation of a Mac triggering Jomo on the iPhone; whether iPhone Shortcuts have a "Focus turns on" trigger and can call Jomo; terms for signing into a subscription on multiple machines; Codex SIGTERM / approval-pass-back (app-server) behavior; SelfControl maximum duration and the stuck-block emergency page; whether "Put Back" for `trash` / `macos-trash` is reliable on the target macOS version. Search scope is given in the individual sections.

---

## Appendix A: Draft Dispatcher MCP tool interface

| Tool | Parameters | Description |
|---|---|---|
| `delegate_task` | `summary, worker(auto/claude/codex), folder, mode(plan_only/execute_in_sandbox), max_minutes, max_events` | Enqueue; `mode` defaults to, and in v0.5 only allows, `plan_only`; `folder` must be on the allowlist; **does not include `max_turns`**; the cap is enforced by Dispatcher counting the event stream; on the API-key path, `--max-budget-usd` is attached internally |
| `task_status` | `task_id` | State, summary of the most recent event, time used |
| `task_list` | `filter(running/queued/recent)` | List |
| `task_cancel` | `task_id` | SIGINT→SIGTERM→SIGKILL (process group), state cancelled |
| `task_reply` | `task_id, text` | Answer a worker's clarification / approval request; uses `--resume` / `codex exec resume` |

Every call first goes through the permission layer and is logged; `delegate_task` is in the "requires confirmation" tier; read-only research-style tasks can be configured to auto-allow.

## Appendix B: Self-check list (this revision)

- [x] Original instruction 1: the option comparison, roadmap, risks, and sources do not contain the abandoned route (the option comparison has three options).
- [x] Original instruction 2: Amadeus is a multi-agent task hub; an independent Dispatcher MCP is kept, concurrency is 1 (a design choice), workers by default produce a list that Amadeus's controlled tools execute, permissions are not bypassed, Codex approval stalls are handled, and details were corrected from verification results.
- [x] Original instruction 3: delete = move to the Trash, `rm` is disabled, out-of-scope paths are forbidden, it is logged, and batch operations plan first then confirm; Homebrew `trash` / `macos-trash` were verified; `trash-put` was only found in search and is not recommended.
- [x] Requirement A: the CLI (local help + official docs), OLV MCP, SelfControl / Jomo / Focus, prices, and subscription terms were all verified in person with URLs given; where verification failed, the search scope is stated.
- [x] Requirement B: (1) Haiku cache hits $0.01, the >100K tier $0.50/$2.50, and Sonnet 5.5 $2/$10 and $0.10 were confirmed against the official page; (2) the §4.3 cross-reference was changed to §6.3; (3) `--max-turns` was removed, enforcement is by Dispatcher, and the API path uses `--max-budget-usd`; (4) concurrency 1 was changed to a design choice, and only three feasibility conditions remain.
- [x] Conversation notes: the v0.1 pipeline, goal tiers, study plan, OLV details and the shallow-change principle, model sources and copyright, all v0.5 features and consent rules (rewritten to real limits), v1.0 thinking diagnosis, and capability boundaries have all been written into the body.
