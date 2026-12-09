# Amadeus innovation design: the Understanding Ledger

Status: proposal, not yet approved by the user. Date: 2026-12-01.
Process: two brainstorm passes with Claude Code (Opus) on the box, challenged by the orchestrating agent. Pass 1 (4 rounds) produced 37 ideas and a shortlist; the user picked four (Fork Replay, Synthetic Lab Mems, Two-sided Forecast Ledger, and her own revision of "The user as worker"). Pass 2 (3 rounds, `--effort medium`) deepened those four, fused them into one system and attacked every extension against prior art. Working files: `/workspace/amadeus-brainstorm/` (pass 1) and `/workspace/amadeus-brainstorm/v2/` (pass 2).

Inputs: `docs/amadeus-plan-v3.md` (v3), `docs/access-checklist.md`, `docs/deeptutor-integration-v0.5.md` (out of scope here: RAG, question generation over course material, guided learning, review cards, essay feedback).
Tags: **[V]** = checked against v3 or an opened source. **[E]** = estimate. No number in this document was measured on the user's Mac or against real quota.

## 0. Summary

1. **Thesis.** Amadeus runs on *trust earned in both directions and settled by execution*: an AI may act on the user's code only as far as she has shown she understands it, and may interrupt her thinking only as far as it has shown it can predict her.
2. **One data object.** Every idea writes to and reads from one SQLite ledger of **claims** (a proposition, a probability, a holder, and a resolver that settles it). The user, Kurisu and the diagnoser are all holders and are all scored.
3. **The four ideas, as finally designed:**
   - **F6' Probe-gated delegation** (The user's revision): while Claude Code or Codex work on her projects, Kurisu asks one sharp, *pre-settled* question at a natural moment ("before I hand the worker the keys: if a worker ignores SIGINT, what happens next?"). Her answers set how much autonomy the worker gets on that code. Nothing is ever refused; a skipped or wrong answer only shortens the leash.
   - **F1 Fork Replay + Transplant**: she re-enters the diagnosed decision point of a failed solve, then meets the *same control decision* on a different problem, uncued first.
   - **F2 Synthetic Lab Mems as minimal pairs**: single-flaw edits of *her own* confirmed transcripts form a labelled test set that audits the thinking diagnoser per flaw type.
   - **F3 Two-sided Forecast Ledger**: three never-pooled streams (self, machine, code). Kurisu forecasts silently on the same propositions and earns the right to break study-mode silence only by beating dumb baselines.
4. **What changed in pass 2.** "The user as worker" became the core of the system rather than an add-on. Four extensions survived prior-art attack and attach to a parent idea (C2 Mutant Viva, C3 Mental-Model CI, A3.1 Earned Interruption, N2 Debt Drill). Eleven were killed or folded (§8).
5. **Cost.** Human time is capped in code at 60 min a week. Model quota in v0.5 is only the optional one-off 30-question experiment, if run. In v1.0 it is about 7–12% Claude plus 5–8% Codex, with an extra 3–5% Claude for the F6' question pool until Codex takes generation **[E]**.
6. **Nothing here displaces the v1.0 flagship.** F1 and F2 *are* thinking-diagnosis work; the code-side items slip first under the v3 §10.1 hard rule.

## Release placement

None of these features ship in **v0.1** (that release is Live2D and chat only; the work there is to review this schema alongside the task-ledger design in v3 §10.1). The placement below follows §8.1 of this document, written in the pass-2 design with Claude Code (Opus) and revised after a later re-check with Claude Code (Opus, `--effort low`).

- **F6' Probe-gated delegation** — start of **v1.0**, shadow mode first (show "would have: half budget"), then enforced once `execute_in_sandbox` opens. It does not start in v0.5, for three reasons: v0.5 workers are `plan_only` (no write tools, no Bash), so a shadow gate would change nothing; it depends on a Dispatcher MVP that already comes last in v0.5 and may slip; and the weekly question pool would cost about 3–5% of the Claude Pro quota **[E]**. Mid-task probes and Codex question generation also wait for **v1.0**. Question-quality data in v0.5 comes from the 30-question scoring experiment in §3, which needs no permission gate.
- **C2 Mutant Viva** — **v1.0**, with F6' (it is a question format inside F6'; no LLM required). The indexer and resolver runner can still be built in **v0.5** if there is spare capacity.
- **C3 Mental-Model CI** — **v1.0**, once Codex and writable test tooling are available.
- **N2 Debt Drill** — mid **v1.0**, opt-in, after F6' is in regular use.
- **F3 Forecast Ledger, machine stream** — end of **v0.5**, settled from Dispatcher task state and the confirmation dialog; depends on Dispatcher MVP (last in v0.5, may slip).
- **F3 self stream** and **A3.1 Earned Interruption** (shadow) — **v1.0** weeks 1–4, because they need think-aloud capture. A3.1 enforcement only at the end of v1.0, and only if it beats its baseline.
- **F2 Synthetic Lab Mems** — **v1.0** weeks 1–4, before the diagnosis pilot (needs confirmed transcripts and a frozen category table).
- **F1 Fork Replay + Transplant** — **v1.0** pilot (weeks 4–8), after confirmed forks exist.

If capacity is short, F6', C2 and C3 slip first; F1 and F2 count as thinking-diagnosis work under the v3 §10.1 hard rule.

## 1. Why this is different

- **Tutors grade the student; nobody grades the tutor against that student.** Here Kurisu's forecasts sit in the same ledger as the user's and are scored the same way.
- **Coding assistants set autonomy by permission settings, not by what the human understands.** Here a worker's mode and `max_events` are a function of the user's settled understanding of the code it touches.
- **The problem is documented.** Prather et al. found GenAI compounds novices' metacognitive difficulties and that struggling students accepted more suggestions ([arXiv 2405.17739](https://arxiv.org/abs/2405.17739)) [V]. "Comprehension debt" is an established 2025 term ([Osmani](https://addyosmani.com/blog/comprehension-debt/)), and the closest academic study ([Ahmad, arXiv 2604.13277](https://arxiv.org/abs/2604.13277)) calls for "operational and measurable indicators" as future work [V].
- **What we claim, precisely:** not the term, and not "ask questions about code" ([AutoMCQ, arXiv 2505.16430](https://arxiv.org/abs/2505.16430) generates code-comprehension questions). We claim (a) an execution-settled, per-symbol, per-person ledger, (b) claims that go stale when the code changes, and (c) using the ledger as a *control signal* on the AI. Among systems found in both passes, none ties an AI's agency budget to measured human understanding. That is "none we found", not "none exist".

## 2. Design principles

1. **Settled by execution, not opinion.** Every number has a resolver (pytest, mutant run, planted truth, timestamp, task state). LLM-judged settlements are tagged `llm_flagged`, shown as second class, and never pay debt or open a gate.
2. **Trust is earned both ways, and "not earned" is the default.** Kurisu's interruption right may never switch on; that is an acceptable outcome.
3. **Beat the dumb baseline or stay off.** Every predictor, selector and gate is compared with base-rate and last-outcome baselines and runs in shadow mode until it wins.
4. **Conversation first, ledger underneath.** One question per moment she already opened; skipping is free; the UI never says "debt" or shows a score.
5. **Hard human-time cap in code** with a declared drop order (§6.2), in the same spirit as v3 §8.4.
6. **Diagnosis stays the flagship, and personal data stays on the Mac.** Transcripts and photos never go to the box (access-checklist: anything Claude on the box can read, it might exfiltrate) [V].

Three corrections found by checking v3 during pass 2 [V]:
- v3 has no `awaiting_kimi` state; mid-task questions reuse `awaiting_approval` with a reason field (§6.4 state machine).
- v0.5 opens only `plan_only` (no write tools, no Bash; §6.9, Appendix A), so a gate in v0.5 could only run in shadow mode and would change nothing. F6' therefore starts in v1.0: shadow first, then enforcement once `execute_in_sandbox` opens.
- In study mode the Gatekeeper is in Do Not Disturb and Kurisu does not speak proactively (§7.1). Any in-session speech must earn an exception (A3.1).

## 3. F6': Probe-gated delegation (workers question the user)

**Problem.** When workers build Amadeus or her RL project, code accumulates that the user could not explain or modify. Asking questions afterwards (AutoMCQ-style) reports the gap but changes nothing.

**Mechanism.**
1. **Debt.** The Indexer marks AI-written or mixed Python symbols that have no live, execution-settled, passed the user claim. Symbols she wrote herself are not debt until an AI changes them.
2. **Nightly question pool.** Take the top K debt symbols by `debt × fan_in × churn`, plus 20% uniformly random picks (so the evaluation is not biased by the selector). Claude generates questions at the start of v1.0 (`--json-schema`), and for the optional v0.5 30-question experiment; Codex takes over in v1.0 once available (`codex exec -s read-only --output-schema`), per the §6.5 preference for Codex on repo work. The C2 mutator adds questions with no LLM.
3. **Pre-settle.** The resolver runner executes each candidate twice in a throwaway `git worktree`; nondeterministic results are dropped. The answer is known before she is asked, so the reveal is instant and cannot be argued by an LLM.
4. **Anti-trivia filters.**
   - Format allowlist: predict an output, predict whether a test passes, predict whether a test catches a mutant, predict an edge case. No recall ("which file?").
   - Blind-guess filter: a cheap model sees the question without the code 3 times; 2+ correct means too guessable.
   - Relevance: the question must touch behaviour the pending task changes or depends on.
5. **Ask at a seam.** Seams are moments she already opened: a plan is ready; she just committed AI-written code; the wake/login briefing (§7.3, at most 1); "quiz me" (uncapped). Never in study mode, never on files flagged `assessed`.
6. **Settle and budget.** Her answer plus a confidence tap (sure / think so / guess) becomes a claim settled by `exec`. Coverage over touched symbols, `c = Σwᵢ·paidᵢ / Σwᵢ` with `wᵢ = 1 + log(1 + fan_inᵢ)`, sets the worker budget:

   | Coverage | Worker gets |
   |---|---|
   | c ≥ 0.6 | `execute_in_sandbox`, full `max_events` |
   | 0.3 ≤ c < 0.6 | execute, 0.5× `max_events` |
   | c < 0.3 | `plan_only`; she applies the patch suggestion herself (typing it is repayment) |

   Thresholds live in `rules.yaml`. At the start of v1.0, shadow mode shows "would have: half budget" only. Enforcement begins once `execute_in_sandbox` opens.
7. **Mid-task questions (v1.0).** If a worker's plan touches unchecked symbols it did not declare, the Dispatcher holds the task in `awaiting_approval` with `reason='probe'`; her answer returns through `task_reply` (§6.4, Appendix A).

**What she sees and hears.**
> **Kurisu:** "The plan's ready. It rewrites the grace period in `task_cancel`. Before I hand the worker the keys: if a worker ignores SIGINT, what happens next?"
> Card: snippet of at most 12 lines · **A** wait · **B** SIGTERM to the process group · **C** SIGKILL the pid · sure / think so / guess · **Skip** · **Dispute**
> Right: "B. I ran it: exit 143. Full budget, then." Wrong: "It's B. Here's the line and the run. The plan goes ahead on a shorter leash." Skip: "Busy? Fine. Shorter leash."

The weekly report (§5.6) shows a lab notebook per module: ✓ checked and current, ◐ code changed since she checked, ○ never checked.

**Why it breaks the mold.** Autonomy is set by the human's demonstrated understanding, not by permissions or task size (v3 §6.9). Prior art asks comprehension questions after the code passes ([Sorva 2021, arXiv 2103.11138](https://arxiv.org/abs/2103.11138)) or uses content guardrails ([CodeHelp, arXiv 2308.06921](https://arxiv.org/abs/2308.06921)); "decide before seeing the AI" is a known cognitive forcing function ([Buçinca 2021, arXiv 2102.09692](https://arxiv.org/abs/2102.09692)). None closes the loop back into the agent's budget.

**Where it runs.**

| Mac | Box | Claude | Codex |
|---|---|---|---|
| Indexer, resolver runner, Gatekeeper, card UI, ledger | Development and tests; optional resolver sweeps on pure-Python modules | v1.0 question generation until Codex opens; optional v0.5 30-question experiment | v1.0 question generation once Codex opens, C3 assertions |

**Integration with v3.** Dispatcher (§6.3–6.5), `tasks/<id>/events.jsonl` and `structured_output` (§6.4), the §6.9 change list (drives staleness), confirmation dialog (§6.12), Gatekeeper and speech log (§3.1), wake briefing (§7.3), `delegate_task` / `task_reply` (Appendix A). Depends on the §6.9 spike item "`dontAsk` + `--add-dir` reads".

**Risks.** Trivia or guessable questions (filters). Wrong resolver truth (double run, Dispute button). Running model-written tests on the Mac (AST allowlist with no `os`/`subprocess`/`socket`/`shutil` imports, worktree, §6.8 process-group kill). Resentment (caps, free skip, no refusal). A shadow gate in v0.5 would have no teeth (workers are `plan_only`); F6' therefore starts in v1.0, shadow first.

**First cheap experiment (end of v0.5, 3 weeks, Amadeus repo, if earlier v0.5 priorities ship on time).** 30 questions; she rates each 👍/👎. This is how v0.5 collects question-quality data: there is no permission gate and no Dispatcher dependency.
- **Pass:** 👍 ≥ 70%, failure rate 20–60%, median answer ≤ 60 s, skip rate ≤ 30%.
- **Kill or redesign:** 👍 < 50% or failure rate < 10%.

### 3.1 Extension C2: Mutant Viva (a question format)
A deterministic AST mutator (~100 lines: swap a comparison, shift a boundary by one, return a constant, negate a condition) applies one mutant in a worktree and asks "Does `test_min_interval` still catch this?". Zero LLM, zero quota. Prior art uses mutation testing to grade *students' test suites* ([Perretta et al.](https://ccs.neu.edu/~arjunguha/main/papers/perretta-mut-testing-students.html)); here the human is the test suite, on AI-written code in her own repo. C2 ships with F6' in v1.0, because it is a question format inside F6'. The indexer and resolver runner it uses can still be built in v0.5 if there is spare capacity.
- **Experiment:** 30 mutants. **Pass:** ≥ 90% deterministic, her failure rate 20–60%. **Fail:** < 75% deterministic.

### 3.2 Extension C3: Mental-Model CI
1. Inputs: her optional one-sentence "why" from a question, or two input→output examples she gives for a new public function in a gated file.
2. Codex drafts pytest assertions; she taps accept / edit (≤ 1 line) / reject on "Is this what you meant?".
3. Accepted assertions run after every commit (Mac post-commit hook).
4. On failure, Kurisu asks at the next seam: "Your claim stopped holding at abc123. Is the code wrong, has your belief gone out of date, or was the assertion wrong?" (opens a task / marks the symbol as debt again / retires the assertion as a false alarm).

Prior art turns plain-English explanations into code to *grade* them once ([Smith & Zilles, arXiv 2311.14903](https://arxiv.org/abs/2311.14903); [Denny et al., arXiv 2403.06050](https://arxiv.org/abs/2403.06050)). C3 turns them into persistent assertions against changing code: an understanding-drift alarm with zero model cost per run.
- **Experiment:** 10 assertions over 4 weeks. **Pass:** ≥ 8 accepted with ≤ 1 line of edits, ≥ 1 real drift caught, false alarms ≤ 30%. **Fail:** < 6 accepted or false alarms > 50%.

### 3.3 Extension N2: Debt Drill (opt-in, preregistered n-of-1)
Every two weeks, pick a module at random within a debt stratum; she makes a specified change unaided for 25 min while thinking aloud. Outcomes: time to pass a hidden test, error count, and explanation latency (one of Ahmad's candidate indicators). Preregister the hypothesis "ledger debt predicts unaided modification cost for this learner" and the analysis (within-person Spearman). With about 24 drills a year it detects only large effects (about r ≈ 0.55 at 80% power) **[E]**. It cannot validate a measure; it can produce honest single-subject evidence and, if the user chooses, an anonymised dataset. The transcript also feeds the flagship diagnoser, so building and studying share one data stream.
- **Continue rule (week 8):** she completes ≥ 80% of scheduled drills; otherwise stop. First item dropped when time is short.

## 4. F1: Fork Replay and Transplant

**Problem.** v3 diagnosis (§10.1) is a retrospective report. Knowing "I started computing without checking constraints at minute 7" does not change what she does next time.

**Mechanism.**
1. A the user-confirmed critical moment becomes a fork record: problem, transcript span, control-error category with category-table version, the decision she took, and the move the official solution made instead (v3: stay close to the official solution).
2. Before she has seen the solution, the box-free pipeline rebuilds a "you are here" card (cropped handwriting plus her last spoken line). She taps p(unstuck within N min), then restarts from the fork.
3. **Transplant.** Claude *selects* (never generates) a problem from her current or earlier sheets that needs the same control decision on a different surface. The match reasoning is stored but hidden from her.
4. **Uncued attempt** with think-aloud; if she fails, a **cued attempt** where Kurisu names the original fork.
5. Outcomes: "solved within N min" (timestamp, exec-grade) and "same control error recurred" (`llm_flagged`). Both feed F3's self stream; replays reschedule 2–7 days later using the FSRS-style scheduling v3 §10.1 already names.

**Why it breaks the mold.** Diagnosis becomes a re-enterable, testable intervention. [R3L, arXiv 2601.03715](https://arxiv.org/abs/2601.03715) restarts *LLM* rollouts from pivotal failure points; here a human restarts from her own diagnosed fork. Isomorphic-problem research defines similarity by the physics principle and finds transfer fragile unless cued ([Holyoak & Koh 1987](https://dx.doi.org/10.3758/bf03197035)); the transplant defines it on the *control decision* (Schoenfeld's control layer), so the literature's prediction that she fails uncued makes it a real test.

**Where it runs.** Entirely on the Mac (personal transcripts). Claude does transplant selection and recurrence judging via the Dispatcher. No Codex, no box.

**Integration with v3.** §10.1 thinking diagnosis (episodes, versioned category table, "The user confirms facts only", two-weekly statistics, where F1 results appear).

**Risks.** Mislocated forks; a transplant that does not really match (match reasoning is reviewable in the report); enforcing "not seen the solution" when sheets ship with answers; time (one session a week, second on the drop list).

**First experiment (inside the 4–8 week thermodynamics pilot).** Randomly assign confirmed forks to replay or no replay; outcome is recurrence of that category on the next 4 weeks of sheets.
- **Continue if:** replayed recurrence ≤ half of control, and ≥ 4 of the first 6 sessions rated useful. Otherwise go fortnightly or drop. With about 12 forks this is directional only.
- Pass 1's no-code version still applies before building: on 4 stuck problems she marks the fork by hand from transcript and photo; pass if ≥ 3 of 4 restarts get unstuck within 10 min.

## 5. F2: Synthetic Lab Mems as minimal pairs

**Problem.** v3 says to check the diagnoser on 20–30 confirmed problems before the pilot. That set is small, and her confirmation of the model's output is partly circular. Fully synthetic think-alouds are known to be too clean: LLM "students" are overly coherent, verbose and confident ([arXiv 2602.01015](https://arxiv.org/abs/2602.01015)) [V].

**Mechanism.**
1. Source: the 20–30 confirmed problems v3 §10.1 already requires.
2. For each flaw type in the *frozen* category table, Claude edits one localized span of a real transcript: insert one flaw into a clean segment (for example, remove the verification episode) or repair one real flaw. Each pair differs only in that span. This replaces whole-transcript generation from pass 1, which kept her voice and fixed the over-coherence problem.
3. Validity: an automatic diff-size limit plus a second-model check ("exactly one change?"); the user spot-checks 1 pair in 5 for realism (about 5 min). This doubles as diagnosis practice for her.
4. Blind run: the frozen diagnoser (v3 freezes the model during the pilot) scores shuffled items.
5. `diag_audit` reports sensitivity and false-positive rate per flaw type. Types below threshold show as **"unverified"** in the two-weekly statistics and cannot drive A3.1 nudges.
6. Secondary stream, reported separately: real failure traces from failed Dispatcher tasks' `events.jsonl`, coded with the same episodes (Schoenfeld episodes have been applied to LLM reasoning traces: [Li et al., EMNLP 2025](https://aclanthology.org/2025.emnlp-main.922/)).

**Why it breaks the mold.** Simulated students are usually used to train humans ([review, arXiv 2511.06078](https://arxiv.org/abs/2511.06078)). Here single-flaw edits of the learner's own speech form a labelled regression suite for a metacognition coder, with per-flaw sensitivity.

**Where it runs.** Mac, Claude via the Dispatcher with no tools and structured output. Never on the box. Codex is not needed (pass 1's "plant with Codex, detect with Claude" split is kept as an option if style-recognition shows up in the clean-half false-positive rate).

**Integration with v3.** Directly strengthens the §10.1 pre-pilot check; counts as diagnosis work under the §10.1 hard rule. Rerun whenever the prompt, model or category table changes.

**Risks.** Synthetic flaws easier than real ones (always report real confirmed moments alongside). The diagnoser spots edit style rather than the flaw (clean-half false positives must stay ≤ 0.2). Category drift (pin the version in every row).

**First experiment (one-off).** 20 pairs over 4 flaw types.
- **Method passes:** ≥ 80% of pairs valid and realistic; **kill** under 60%.
- **A flaw type is "verified"** at sensitivity ≥ 0.7 and false-positive rate ≤ 0.2.

## 6. F3: Two-sided Forecast Ledger

**Problem.** Calibration training usually uses a few exam-level judgements, which gives almost no data. And Kurisu's own claims about the user are never checked.

**Mechanism.**
1. **Three streams, never pooled** (calibration about machines may not transfer to calibration about herself):
   - **machine** (from v0.5): in the `delegate_task` confirmation dialog she taps p(task succeeds and I accept the result); settled from task state and her accept/reject (§6.4, §6.12).
   - **self** (from v1.0): when a think-aloud recording starts, p(solved without a hint within 30 min); settled by the photo upload or a done-tap timestamp.
   - **code**: the confidence taps from F6', C2 and C3.
2. **Kurisu posts silently on the same propositions** before the user answers, using brain calls that already exist (Gemini Flash, v3 §2.3).
3. **Reporting** per stream: Brier score split into reliability and resolution (3 bins matching the taps), always shown beside base-rate and last-outcome baselines, with skill against the better baseline. Count effective sample size by session, not by forecast. Sandbagging at 0.5 collapses resolution and shows up.

**Why it breaks the mold.** The learner and the AI forecast the same propositions and are held to the same scoring rule. Prior calibration work is exam-level and learner-only; LLM-forecasts-novice work scores only the model.

**Where it runs.** Mac; arithmetic only. No Claude or Codex quota.

**Integration with v3.** Confirmation dialog (§6.12), task states (§6.4), two-weekly statistics (§10.1), weekly report (§5.6).

**Risks.** Tap fatigue (one tap; dropped last). Forecasting before a problem may change behaviour (keep it to one tap before she reads the problem in full).

**First experiment (4 weeks).** **Pass:** she taps on ≥ 80% of eligible delegations and problems, and the self and machine streams each reach ≥ 40 settled forecasts. **Fail:** tap rate < 60%; move the tap into an existing step or drop that stream.

### 6.1 Extension A3.1: Earned Interruption
- **The privilege:** breaking study-mode silence for at most one metacognitive nudge per session (for example, "20 minutes in implementation without checking constraints"). Off by default, per §7.1.
- **Switches on only if all hold:** The user opted in via `rules.yaml`; Kurisu's self-stream Brier beats the better baseline by ≥ 0.02 over ≥ 100 settled forecasts across ≥ 15 sessions; the nudge's flaw type is F2-verified.
- **Revoked automatically** if skill falls below baseline on a rolling window or the user rates 2 of the last 5 nudges unhelpful.
- **Shadow first:** each would-be nudge is logged with whether what followed would have justified it.
- **Prior art:** negotiable open learner models show system and student beliefs side by side ([Bull & Pain 1995, Mr Collins](https://research.birmingham.ac.uk/en/publications/mr-collins-a-collaboratively-constructed-inspectable-student-mode)); the assistance-dilemma literature gates the *student's* help-seeking ([Koedinger & Aleven 2007](https://link.springer.com/doi/10.1007/s10648-007-9049-0)). We found no tutor whose own right to intervene is gated by its calibration on one learner.
- **Expected result:** it may never switch on. That still confirms the thesis.

## 7. How the ideas fit together

### 7.1 Shared machinery (built once)

| Component | Job | Runs on |
|---|---|---|
| Indexer | Python symbol level (`module.qualname`); normalized-AST hash so reformatting is not a change; fan-in, 30-day churn, `author_kind` (from the §6.9 change list for Dispatcher tasks; a commit trailer such as `AI-Assisted: yes` for interactive sessions). A hash change makes her claims on that symbol `stale`. | Mac (post-commit hook + nightly); developed on the box |
| Resolver runner | Owned by the Dispatcher, not a worker. Runs pytest node ids or mutants in a throwaway worktree, reusing the §6.8 timeout/kill path and the §6.6 concurrency-1 queue. AST allowlist on generated tests. | Mac in idle-and-charging windows |
| Seam router | Turns seams into Gatekeeper events (§3.1 DND, daily cap, minimum interval, plus the new time-budget check); logs every asked or blocked question to the speech log and audit log (§5.6). | Mac |
| Settings | New `rules.yaml` keys (§7.4): weekly cap, question cap, A3.1 opt-in, coverage thresholds. | Mac |

### 7.2 Human time budget (enforced)

Caps: ≤ 60 min a week of system-requested time, ≤ 8 min a day of system-started interruptions, ≤ 3 questions a day. Time is measured from card shown to answered or skipped (`time_log`).

| Item | Per week [E] |
|---|---|
| F6' questions incl. mutants (≤ 20, median ≤ 45 s) | ≤ 15 min |
| F3 confidence taps | ~2 min |
| C3 "is this what you meant?" (≤ 3) | ≤ 5 min |
| F2 realism spot-checks (≤ 4) | ≤ 4 min |
| F1 replay or transplant (1 session) | ≤ 15 min |
| Lab-notebook section of the weekly report | ~5 min |
| N2 drill (25 min fortnightly) | ~12.5 min |
| **Total** | **≈ 58.5 min** |

**Drop order** when the rolling 7-day total exceeds 60 min, she says "busy week", or the calendar shows collections/exams: (1) N2 drill (recorded missing, never imputed); (2) F1 transplants; (3) new C3 assertions (accepted ones keep running); (4) F2 spot-checks (pairs marked "unreviewed"); (5) F6' questions to 1 a day, then 0, with worker budgets back to plain v3 defaults. If she skips more than 50% of questions in a week, next week's cap halves. Everything that costs her nothing (indexing, staleness, resolver runs, mutants, Brier arithmetic, silent forecasts, reports) is never dropped.

### 7.3 Ledger schema sketch (same SQLite file as the v3 task ledger, §6.4)

```sql
CREATE TABLE artifacts (artifact_id INTEGER PRIMARY KEY,
  kind TEXT CHECK (kind IN ('code_symbol','sheet_step','fork')),
  repo TEXT, path TEXT, symbol TEXT, problem_ref TEXT,
  content_hash TEXT, head_commit TEXT,
  author_kind TEXT CHECK (author_kind IN ('the user','ai','mixed')),
  fan_in INTEGER, churn_30d INTEGER, excluded TEXT, updated_at TEXT);

CREATE TABLE resolvers (resolver_id INTEGER PRIMARY KEY,
  kind TEXT CHECK (kind IN ('pytest','mutant','planted','timestamp','task_state','llm_judge')),
  spec_path TEXT, at_commit TEXT, expected TEXT, deterministic INTEGER, last_run_at TEXT);

CREATE TABLE claims (claim_id INTEGER PRIMARY KEY,
  artifact_id INTEGER REFERENCES artifacts, hash_at_post TEXT,
  stream TEXT CHECK (stream IN ('code','self','machine','diagnoser')),
  holder TEXT CHECK (holder IN ('the user','kurisu','diagnoser')),
  proposition TEXT, p REAL, posted_at TEXT, resolver_id INTEGER REFERENCES resolvers,
  status TEXT CHECK (status IN ('open','settled','stale','void','disputed')),
  outcome INTEGER, settled_at TEXT,
  settled_by TEXT CHECK (settled_by IN ('exec','planted_truth','outcome','llm_flagged')),
  task_id TEXT, probe_id INTEGER);

CREATE TABLE probes (probe_id INTEGER PRIMARY KEY, artifact_id INTEGER, resolver_id INTEGER,
  format TEXT CHECK (format IN ('predict_output','test_result','mutant','edge_case')),
  question TEXT, options_json TEXT, correct TEXT, generated_by TEXT,
  blind_guess_hits INTEGER, selected_by TEXT,            -- 'heuristic' | 'random'
  status TEXT CHECK (status IN ('pool','asked','answered','skipped','expired')),
  seam TEXT, asked_at TEXT, answered_at TEXT, answer TEXT, confidence TEXT,
  why_text TEXT, rating INTEGER);

CREATE TABLE assertions (assertion_id INTEGER PRIMARY KEY, artifact_id INTEGER, claim_id INTEGER,
  kimi_text TEXT, test_path TEXT, accepted_at TEXT,
  status TEXT CHECK (status IN ('live','failing','retired')), retire_reason TEXT, last_checked_commit TEXT);

CREATE TABLE forks (fork_id INTEGER PRIMARY KEY, artifact_id INTEGER, problem_ref TEXT,
  transcript_span TEXT, category TEXT, category_version TEXT, decision_taken TEXT,
  official_move TEXT, kimi_confirmed INTEGER,
  arm TEXT CHECK (arm IN ('replay','control')), replay_due TEXT, transplant_ref TEXT, cued INTEGER);

CREATE TABLE diag_audit (item_id INTEGER PRIMARY KEY, pair_id INTEGER, source_ref TEXT,
  flaw_type TEXT, category_version TEXT,
  variant TEXT CHECK (variant IN ('flawed','clean','real')),
  kimi_valid INTEGER, flagged INTEGER, model_version TEXT, run_at TEXT);

CREATE TABLE budget_decisions (task_id TEXT, coverage REAL, touched_json TEXT,
  mode_granted TEXT, max_events_granted INTEGER, shadow INTEGER, rule_version TEXT, decided_at TEXT);

CREATE TABLE time_log (id INTEGER PRIMARY KEY, feature TEXT, initiated_by TEXT,
  shown_at TEXT, closed_at TEXT, seconds INTEGER, outcome TEXT);

CREATE VIEW debt AS
SELECT a.* FROM artifacts a
WHERE a.kind = 'code_symbol' AND a.author_kind IN ('ai','mixed') AND a.excluded IS NULL
  AND NOT EXISTS (SELECT 1 FROM claims c
    WHERE c.artifact_id = a.artifact_id AND c.holder = 'the user' AND c.status = 'settled'
      AND c.outcome = 1 AND c.settled_by = 'exec' AND c.hash_at_post = a.content_hash);
```

### 7.4 The full loop

```mermaid
flowchart TD
  subgraph Code["Code side: Amadeus repo, RL project"]
    G["git commits + Dispatcher change list §6.9"] --> IX["Indexer: symbol, AST hash, fan-in, author"]
    IX -->|"hash changed"| ST["The user claims go stale"]
    IX --> DEBT["debt view"]
    ST --> DEBT
    DEBT --> GEN["Nightly pool: Claude then Codex in v1.0 + C2 mutator"]
    GEN --> RR["Resolver runner pre-settles in worktree"]
    RR --> FIL["Filters: format, deterministic, blind-guess, relevance"]
    FIL --> POOL[("Probe pool")]
  end
  subgraph Talk["Conversation"]
    SEAM["Seams: plan ready / after AI commit / wake briefing / quiz me"] --> GK{"Gatekeeper §3.1: DND, study mode, caps, time budget"}
    POOL --> GK
    GK -->|"allowed"| ASK["Kurisu asks one question + card"]
    GK -->|"blocked"| LOG["Speech log only"]
    ASK --> ANS["The user: answer + confidence, or Skip"]
  end
  ANS --> CL[("Ledger: claims settled instantly")]
  ANS -->|"why / 2 examples"| C3["C3: Codex drafts assertion, the user accepts"]
  C3 --> CI["Runs on every commit"]
  CI -->|"fails"| ST
  CL --> COV["Coverage of touched symbols"]
  COV --> DISP["Dispatcher §6.5: mode + max_events; v1.0 shadow then enforce"]
  DISP --> W["Worker"]
  W -->|"undeclared unchecked symbol"| AW["awaiting_approval reason=probe, then task_reply"]
  AW --> ASK
  W --> G
  subgraph Study["Study side, v1.0"]
    TA["Think-aloud + photos"] --> DIAG["Thinking diagnosis §10.1"]
    DIAG --> FK["Confirmed forks"]
    FK --> REP["F1 replay, then transplant: uncued, then cued"]
    PAIRS["F2 minimal pairs"] --> AUD["Per-flaw sensitivity / FP"]
    AUD -->|"verified types"| DIAG
    KF["Kurisu silent forecasts"]
  end
  REP --> CL
  KF --> CL
  CL --> BR["Brier per stream vs baselines"]
  BR --> A31{"A3.1: opt-in + beats baseline + F2-verified?"}
  AUD --> A31
  A31 -->|"yes"| NUDGE["At most 1 nudge per session via Gatekeeper"]
  A31 -->|"no"| QUIET["Stay silent per §7.1"]
  CL --> WR["Weekly report §5.6: lab notebook"]
  AUD --> WR
```

In words: the code side and the study side both produce claims; claims are settled by execution or ground truth; settled claims set two budgets (how far a worker may act, and whether Kurisu may speak during study); F2 audits the instrument that produces study-side claims.

## 8. Rollout and quota

### 8.1 Rollout relative to v3

| When | Items | Depends on |
|---|---|---|
| v0.1 | Design only: review this schema alongside the task-ledger design (§10.1) | — |
| End of v0.5 (Dispatcher MVP is last in v0.5) | Indexer and resolver runner if spare capacity, `time_log`, F3 machine stream; optional 30-question scoring experiment (no gate) | Dispatcher MVP (for the F3 machine stream); §6.9 `--add-dir` read check if the experiment runs |
| Start of v1.0 (week 1) | F6' in shadow mode, C2 Mutant Viva (a question format inside F6') | — (enforcement waits for `execute_in_sandbox`) |
| v1.0 weeks 1–4 | F2 (before the pilot), F3 self stream, A3.1 in shadow | Think-aloud capture; frozen category table |
| v1.0 pilot (4–8 weeks) | F1 with transplant | Confirmed forks |
| v1.0, once Codex and `execute_in_sandbox` open | F6' enforcement, C3, Codex takes question generation | §6.2 conditions |
| Mid v1.0, opt-in | N2, preregistered first | — |
| End of v1.0 | A3.1 enforcement, only if it clears its bar | — |

If capacity is short, code-side items (F6', C2, C3) slip first; F1 and F2 count as diagnosis work (§10.1 hard rule).

### 8.2 Weekly quota (all estimates)

There are no official per-week figures for Claude Pro or ChatGPT Plus (v3 §8.3 lists them as "searched but could not verify"). Assumption: one week supports about 100 medium headless tasks of ~50K mostly cached tokens (the §8.2 unit). Recalibrate in the week-4 spike (§10.3) by reading the usage page before and after a known batch.

| Item | Engine | Jobs/week | Claude Pro % [E] | Codex Plus % [E] |
|---|---|---|---|---|
| F6' 30-question experiment, end of v0.5 (optional, one-off, no gate) | Claude | one-off | not a weekly cost | 0 |
| F6' question pool, v1.0 start (until Codex opens) | Claude | 7 light | 3–5% | 0 |
| F6' question pool, v1.0 once Codex opens | Codex | 7 light | 0 | 4–6% |
| C2 mutator, resolver runs | none | — | 0 | 0 |
| C3 assertions | Codex | ≤ 3 light | 0 | 1–2% |
| F2 pairs + blind diagnoser runs | Claude | 1 + ~12 short | 4–8% | 0 |
| F1 transplant selection + recurrence | Claude | 1–2 | 2–3% | 0 |
| F3, A3.1, blind-guess filter | Brain API (Gemini) | — | 0 (cents; price unverified) | 0 |
| N2 drill diagnosis | Claude | 0.5 | ~1% | 0 |
| **Total** | | | **v0.5: 0 weekly · v1.0: 7–12%, plus 3–5% until Codex takes the F6' pool** | **v0.5: 0 · v1.0: 5–8%** |

Hard sub-cap in code: ledger jobs may use at most 15% of the Claude week and 10% of the Codex week, counted by task count (§8.4). Over the cap, nightly generation is skipped and questions come from the remaining pool. If the box and the Mac share one Pro account, box development shares this quota.

## 9. Ideas considered and rejected

| Idea | Why |
|---|---|
| Shadow Kurisu (MRT over speak/gesture/silence), Tutor Packet | Not chosen by the user in pass 1 |
| the user's Twin as an agent or market participant | An n-of-1 predictor cannot beat "same as last time" (pass 1 killed the same "Ghost" idea). Selection uses a heuristic with an LLM challenger allowed only if it wins on log-loss; forecasting folds into A3.1 |
| Debt Drill framed as a "validated measure" | n = 1 cannot validate a measure; reframed as a preregistered case study |
| Hard blocking gate that refuses tasks | Would become a compliance gate; replaced by budget changes and free skips, reusing `awaiting_approval` |
| Spoken in-session micro-forecasts | Breaks §7.1 study-mode silence; Kurisu forecasts silently |
| Sealed Diff (predict which files a worker touches) | Mostly measures knowing the repo layout ([PRIMM](https://static.raspberrypi.org/files/curriculum/quickreads/11-Pedagogy_Summary_PRIMM_V4_2023.pdf)-style prediction survives as the question format) |
| Blind Reconstructor (rebuild the design from her explanation) | No executable oracle, so an LLM judges; C3 is strictly better |
| Skeleton Sovereignty (only the user writes signatures, blame-checked) | Blame checks are brittle and writing signatures stalls a novice; only the two input→output examples survive, as C3 input |
| Blackout Drill as an idea | It is "practise without AI"; survives only as the N2 protocol |
| Diagnose the Agent as a separate idea | Prior art (Li et al. EMNLP 2025); survives as F2's secondary stream |
| Branch Museum (take a different branch each revisit) | "Solve it several ways" with nothing new |
| the user as Planter of synthetic flaws | Spends study time making fakes |
| "Comprehension debt" as our own term | Already taken; we cite it and claim only the measurement and control loop |
| Pooling Brier scores across streams | Calibration about machines may not transfer to calibration about herself |
| Running personal-transcript jobs on the box | Access-checklist: anything on the box may be exfiltrated |

## 10. Open questions

1. **university rules on AI use** for assessed and formative work were not checked. Until they are, `excluded = 'assessed'` is on by default and F6' starts on Amadeus and the RL project only.
2. Whether Claude Code and Codex add a co-author commit trailer by default (affects `author_kind` inference).
3. macOS sandboxing for the resolver runner beyond the AST allowlist.
4. The §6.9 spike result on `dontAsk` + `--add-dir` reads; F6' in v1.0, and the optional v0.5 30-question experiment, still depend on it.
5. **Answered.** F6' starts only in v1.0 (shadow first, then enforced once `execute_in_sandbox` exists). To get question-quality data during v0.5, run the 30-question scoring experiment in §3; no permission gate is needed.
