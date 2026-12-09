# DeepTutor-like features for Amadeus v0.5: integration proposal

Status: proposal, not yet approved by the user. Date: 2026-12-01.
Process: three review rounds with Claude Code (Opus 5.5) on the box, challenged by the orchestrating agent; Codex was asked for a second opinion (its sandbox could not read the files, so only its general points are used, see §11). Working files: `/workspace/amadeus-plan/deeptutor/` (REPORT.md = DeepTutor research, PROPOSAL-r2/r3).

Inputs: `amadeus/docs/amadeus-plan-v3.md` (v3), DeepTutor source `deeptutor/src` (commit `122cd98`, v1.7.4), the official Claude and Gemini PDF docs (§8).
Tags: **[V]** = verified in the plan, the source, or official docs. **[E]** = my estimate. None of the RAM or latency numbers here were measured on the user's Mac.

## 0. TL;DR

1. **No embeddings or vector RAG in v0.5.** The pilot is **two courses chosen by the user: Analog Circuits and Western Philosophy** (§2.2), each assumed roughly 100–300 pages. Retrieval is a **lecture map** (lecture → PDF page range, written by hand) plus an optional **SQLite FTS5/BM25** index over page text. For card generation and hints, the **relevant PDF pages go natively to a multimodal cloud model**. Both Gemini and Claude read each page as an image plus extracted text, so equations and figures survive. This removes the embedding provider, the rebuild rules and the pypdf-mangles-equations problem.
2. **No DeepTutor process anywhere**, not on the Mac and not on the Linux box. That verdict is final for v0.5.
3. **`review_grade` is pure code.** Kurisu reads out the back and the user gives a self-rating. There is no model call per card. LLM feedback runs only when the user asks "why?".
4. **Hints are strictly pull.** No silence-timeout offers. The `study` server never emits events and so never goes through the Gatekeeper.
5. **Effort re-estimated for a learning developer:** about 4.5–6 days for the minimum slice, about 8–10.5 days for everything. Work follows a priority order (§6).
6. **Amadeus owns the review schedule** (its own SM-2). Anki export is optional, for phone review only.
7. **Hints never present AI-generated steps as official.** Problem sheets have official final answers only. Amadeus first asks whether the user has her own answers (`user_provided`, highest priority); only if not does the AI extract them from the sheet PDFs into `official_answers` with provenance, stored as `extracted` until the user confirms them; low-confidence extractions are flagged, not guessed (§5.2).
8. **Western Philosophy essay feedback is rubric-based** (configurable rubric file, replaceable by the tutor's rubric), per criterion, labelled unverified, never changes the schedule (§5.3).
9. **Pluggable LLM provider** (Gemini default; Anthropic, OpenAI, OpenRouter ready), switched with one config line (§2.1).
10. Borrowed from DeepTutor: **only** the ~30-line SM-2 `schedule()` logic, retyped by hand after reading it, and the Anki text-format idea. DeepTutor's exporter **does** convert `$…$`/`$$…$$` to MathJax `\(…\)`/`\[…\]` [V].

## 1. Constraints (from v3)

- 8 GB RAM. Voice or Live2D stutter is the worst failure (§6.7). Every resident process has to justify itself.
- v0.5 priorities: (1) study mode, briefing, calendar and search; (2) late-night reminders and forced blocking (SelfControl, app killer); (3) Dispatcher MVP. Study cards appear only in weeks 7–8, **next to priority-2 work** (§10.3).
- The user is learning Python, LLM APIs and agents while building (§2, §10.3).
- Two pilot courses with different needs: Analog Circuits (equations, circuit diagrams, numeric answers) and Western Philosophy (concepts, arguments, objections, essay-style answers) (§2.2).
- In study/Focus mode the Gatekeeper is on Do Not Disturb and Kurisu does not speak proactively. The hard rule is try first → hint → answer, with answers taken from notes and official solutions (§7.1). The user's sheets have official final answers only, so see §5.1.
- Thinking diagnosis is the v1.0 flagship and must not be crowded out (§10.1). An independent MCP server survives the harness swap.

## 2. Retrieval: Option D vs embeddings (challenges 1 and 2)

| | **D: lecture map + FTS5 + native PDF** (chosen) | r2: pypdf chunks + cloud embeddings + hybrid |
|---|---|---|
| Ingest | the user types `lectures.yaml` (lecture, title, file, pages, topics); optionally `pypdf` page text → FTS5 (search only) | Parse, chunk, embed, store vectors; rebuild if the model changes |
| Equations | **Model sees the page images**, so equations, derivations and figures are intact [V: §8] | Text extraction mangles them; LaTeX sources usually unavailable |
| Dependencies | `pypdf` (optional), SQLite built-in FTS5, one LLM SDK | + embedding API, numpy, rebuild/versioning logic |
| Extra RAM [E] | ~20–50 MB in the `study` process | 50–150 MB |
| Quality | Good for "which lecture covers X?" because a human wrote the map. FTS5 on prose and headings works even if equations are garbled. Weak on vague semantic queries | Better on paraphrased queries; worse on equation content |
| Effort [E, for the user] | map 0.5 d, FTS5 1 d (optional) | 3–5 d |

**Cost and latency, per call (token math from the docs [V]; prices not quoted, so check the pricing page):**
- Gemini: ~560 tokens/page at the default resolution (258 on 2.5) → a 25-page lecture ≈ 14k tokens; the whole 250-page course ≈ 140k.
- Claude: 1,500–3,000 text tokens + ≤1,568 image tokens per page → a 25-page lecture ≈ 75–115k tokens; the whole course doesn't fit under 1M context with the 100-page limit (600 pages only with a ≥1M window).
- So: **Gemini is roughly 5–8× cheaper per page here and stays the default.** The user may use the Anthropic API for now; switching is one config line (§2.1). **Never send the whole course.** Send one lecture (cards) or 2–6 pages (hints).
- Latency [E, unmeasured]: a 25-page call ~5–20 s. That's fine for card generation, which is a batch job outside the voice loop. A hint on 2–6 pages is maybe 2–6 s, so Kurisu should say a short filler line ("Let me look at lecture 4…") before it. Measure in week 7.
- Uploading: Gemini Files API keeps a file for 48 h [V], so cache the `file_id` per lecture and re-upload after expiry. Claude has a Files API and also accepts base64.
- **Permission:** The user confirmed (2026-12-01) that her school allows uploading lecture PDFs to cloud LLMs, so PDF-page card generation stays. Only files listed in `lectures.yaml` are ever uploaded.
- **Scanned or handwritten notes:** native PDF still works because the model reads the images. FTS5 would be empty for them, so the map carries search.

### 2.1 LLM provider configuration (pluggable)

All model calls in the `study` server go through one small adapter with two backends: **native** (Gemini SDK, Anthropic SDK) and **OpenAI-compatible** (OpenAI, OpenRouter, and Gemini's compatibility endpoint). Switching provider is **one line**: `active:` in `config/llm.yaml`. Keys come only from environment variables (names below); the file never contains secrets. Model ids are placeholders: pin them after checking each provider's current model list.

```yaml
# config/llm.yaml
active: gemini            # one-line switch: gemini | anthropic | openai | openrouter

providers:
  gemini:
    api: native                     # google-genai SDK
    base_url: https://generativelanguage.googleapis.com
    openai_compat_url: https://generativelanguage.googleapis.com/v1beta/openai/
    key_env: GEMINI_API_KEY         # SDK also reads GOOGLE_API_KEY, which takes precedence if both are set
    model: <gemini-model-id>
    pdf: native                     # pages rendered as images + embedded text
  anthropic:
    api: native                     # anthropic SDK, Messages API
    base_url: https://api.anthropic.com   # POST /v1/messages
    key_env: ANTHROPIC_API_KEY
    model: <claude-model-id>
    pdf: native                     # document blocks: base64, URL or Files API
  openai:
    api: openai                     # Responses API (input_file) or Chat Completions (file part, PDF only)
    base_url: https://api.openai.com/v1
    key_env: OPENAI_API_KEY
    model: <openai-model-id>
    pdf: native                     # text + page images for vision-capable models
  openrouter:
    api: openai                     # OpenAI-compatible fallback
    base_url: https://openrouter.ai/api/v1
    key_env: OPENROUTER_API_KEY
    model: <vendor/model-id>
    pdf: native_or_parsed           # native if the routed model supports files, else a parser plugin
    pdf_engine: native              # native | cloudflare-ai (free, text only) | mistral-ocr (paid OCR)
```

| Provider | Base URL [V] | Key env var | PDF / vision support [V] | Notes |
|---|---|---|---|---|
| **Gemini (default)** | `https://generativelanguage.googleapis.com` (native); `https://generativelanguage.googleapis.com/v1beta/openai/` (OpenAI-compatible, beta) | `GEMINI_API_KEY` (`GOOGLE_API_KEY` wins if both set) | Native PDF: ≤1,000 pages, ≤50 MB; pages as images + text; ~560 tokens/page default; Files API keeps files 48 h | Cheapest per page here. Use the native SDK for PDFs; the compat endpoint is beta |
| **Anthropic (allowed now)** | `https://api.anthropic.com` (`/v1/messages`) | `ANTHROPIC_API_KEY` | Native PDF on all active models: ≤600 pages (100 if context < 1M), ≤128 MB request; each page = text + image | Higher tokens per page; good quality check |
| **OpenAI** | `https://api.openai.com/v1` | `OPENAI_API_KEY` | Responses API `input_file`: PDF text + page images for vision models, `detail` low/high; Chat Completions accepts PDF `file` parts only | Prefer the Responses API for PDFs |
| **OpenRouter (fallback)** | `https://openrouter.ai/api/v1` | `OPENROUTER_API_KEY` | PDF on any model: native when the model supports files, otherwise parsed by a plugin (`cloudflare-ai` free, `mistral-ocr` $2 per 1,000 pages) | One key, many models. For equation-heavy pages pin a model with native file support, since parsed text loses equations |

Rules in code: the adapter records `provider, model, tokens, cost` per call in the audit log (v3 §8.4 cost caps); a provider without native PDF support is refused for `cards_generate` unless `pdf_engine` is set explicitly; JSON output is validated with pydantic whichever provider is active.

Sources: Gemini document processing https://ai.google.dev/gemini-api/docs/document-processing ; Gemini OpenAI compatibility https://ai.google.dev/gemini-api/docs/openai ; Gemini API keys https://ai.google.dev/gemini-api/docs/api-key ; Claude PDF support https://platform.claude.com/docs/en/build-with-claude/pdf-support ; OpenAI file inputs https://platform.openai.com/docs/guides/pdf-files ; OpenRouter PDF inputs https://openrouter.ai/docs/features/multimodal/pdfs ; OpenRouter quickstart https://openrouter.ai/docs/quickstart (all checked 2026-12-01).

### 2.2 Course profiles: Analog Circuits and Western Philosophy

Each course has a profile in `lectures.yaml` that sets card types, grading and hint behaviour. Both use the same `study` server and tables.

| | **Analog Circuits** | **Western Philosophy** |
|---|---|---|
| Material | Equations, circuit diagrams, plots, numeric problem sheets | Argument- and text-heavy lectures and readings |
| PDF handling | Pages go to a **vision model** natively (§2.1); equations and diagrams read from the page image | Pages go natively too, though text extraction alone would mostly work; FTS5 search is more useful here |
| Card types | `formula` (LaTeX), `figure` (a crop of a circuit diagram or plot, stored in `figures` with file, page and crop box), `concept`, `short_calc` with a numeric answer and unit | `concept` (define, distinguish), `argument` (reconstruct premises and conclusion), `objection` (state an objection and a reply), `attribution` (who argued what, in which text) |
| Voice | Mostly `voice_ok=false`: formula and figure on screen, Kurisu speaks the question stem | Mostly `voice_ok=true`; answers spoken aloud |
| Grading | Self-rating (pure code). `short_calc` may also show whether the spoken number matches within tolerance, for information only | Self-rating (pure code). **Optional rubric-based AI feedback** on essay-style answers via `essay_feedback` (§5.3), on request only, per criterion, always labelled `ai_unverified`, never changes the rating or SM-2 state |
| Official answers | Final numeric or symbolic answers extracted from sheets (§5.2) | Usually none; essay questions only (open question 8) |
| Hints | Full ladder with the answer check (§5.1) | Notes pointers and unverified Socratic prompts; no numeric check |
| Main risk | Misread component values or figure crops | Plausible but wrong AI feedback; mitigated by the label and the configurable rubric (§5.3) |

Effort for the second course profile: about +1–1.5 days [E] (figure crops and `essay_feedback`), on top of the estimates in §3.

## 3. Feature table

| Feature | What it does | v0.5? | Method | RAM [E] | Effort for the user [E] | Main risks |
|---|---|---|---|---|---|---|
| **Lecture map** | `lectures.yaml` → which pages cover a topic | **Min** | C | ~0 | 0.5 d | Map is incomplete (The user edits it) |
| **Review cards + SM-2** | Store cards, schedule due items, voice review, pure-code grading | **Min** | B (SM-2 logic retyped) + C | ~0 | 2–3 d | Too many cards (daily cap in code) |
| **Card generation** | One lecture PDF → ≤8 draft cards (strict JSON) → the user approves | **Min** | C, prompt idea from DeepTutor `agents/question/prompts` | ~0 (cloud) | 1–1.5 d | Hallucinated or wrong cards, hence the approval gate; JSON failures (retry once) |
| **Attempt log** | Append-only evidence for v1.0 diagnosis | **Min** | C | 0 | 0.5–1 d | Schema drift (add `schema_version`) |
| FTS5 search | Keyword search over page text, cite `lecture p.N` | Optional | C | ~20–50 MB | 1 d | Garbled equation text (acceptable for search) |
| Hint ladder | Pull-only hints, level-gated; top level reveals only the official final answer; AI step guidance labelled unverified (§5.1). Mainly Analog Circuits | Optional (wk 9–10 ok) | C | ~0 | 1.5–2 d | Answer leakage; wrong AI steps (mitigated by the answer check) |
| LLM "why?" feedback | Explains a card on request | Optional | C | ~0 | 0.5 d | Cost (on request only) |
| Anki export | Optional TSV export with GUID, MathJax delimiters, for phone review | Optional (wk 9–10) | B idea + C | 0 | 0.5 d | Schedules diverge if the user also grades in Anki (Amadeus stays the scheduler of record) |
| Deep research | Cited summary via Dispatcher `plan_only` worker | After Dispatcher MVP | B prompts | worker | 0.5 d | Dispatcher slip |
| Embedding RAG | Semantic search over many courses | **v1.x, only if** FTS5 + map fail on real queries | C | 50–150 MB | 3–5 d | — |
| Mastery path, full solve | DeepTutor `learning/`, `capabilities/solve` | No (v1.0+, inverted for diagnosis) | B ideas | — | weeks | Crowds out diagnosis |
| DeepTutor sidecar | — | **No** (§7) | — | +0.6–1.2 GB | — | RAM, API churn, two brains |

**Minimum slice ("Min") = about 4.5–6 days. Everything listed for v0.5 including the optionals = about 8–10.5 days.** I widened r2's numbers by about 2× to account for a learning developer: API debugging, JSON validation, the MCP plumbing done for the first time, and tests.

## 4. MCP tool sketch (`study` server, Python + `mcp` SDK, `study.db`)

All tools go through the permission layer and the audit log (v3 §5.6). **The server has no timers and no outbound events.**

| Tool | Params | Returns | Notes |
|---|---|---|---|
| `study_status` | `course?` | `{due, new_left_today, lectures}` | Read-only. Used by the boot briefing, which is the only place review is *proposed* |
| `lecture_find` | `query` | `[{lecture, title, pages, why}]` | Map match + FTS5 if built. Always cites pages |
| `cards_generate` | `lecture, n≤8` | drafts `[{draft_id, course, front, back, type, voice_ok, figure?, source}]` | Native-PDF call on that lecture's pages via a vision model; card types depend on the course profile (§2.2); writes drafts only; counts toward the v3 §8.4 cost cap |
| `cards_add` | `front, back, source` | `{card_id}` | Hand-written cards (any time) |
| `cards_approve` | `draft_ids, edits?` | `{approved, rejected}` | "Keep 1 and 3, drop 2" |
| `review_next` | `course?` | `{card_id, front, voice_ok, source}` | **Never includes `back`** |
| `review_reveal` | `card_id` | `{back}` | Marks the reveal time; logs time-to-reveal |
| `review_grade` | `card_id, self_rating: again/hard/good/easy, answer_text?` | `{next_due}` | **Pure code**: SM-2 update + `review_events` + `attempts`. Refuses if not revealed |
| `card_explain` | `card_id, question?` | `{explanation, source}` | Only when the user asks "why?". LLM on the card's source pages |
| `hint` | `problem_ref/text, level 1–4, pages?` | `{hint, level, provenance, verified, source}` | Pull only (§5). Level n requires level n−1 or an explicit "just show me". Level 4 returns **only the official final answer**. See §5.1 for provenance labels and the answer check |
| `answers_ask` | `sheet_file` | `{has_user_answers}` | First step of answer sourcing (§5.2): The user is asked once per problem sheet whether she has her own answers or answer files for it. The reply is stored per sheet and never asked again. Never calls the AI |
| `answers_add_user` | `sheet_file, question_no?, final_answer? or answer_file?` | `{added}` | Stores the user's own answers (typed, spoken or from a file she points to; files must be on the allowlist) with `status=user_provided` |
| `answers_extract` | `sheet_file, question_nos?` | `{extracted, flagged}` | Only called after `answers_ask` returned no user answers for those questions. AI reads the problem-sheet PDF and writes final answers to `official_answers` with `status=extracted` (§5.2). Low-confidence items get `status=flagged` and no answer value |
| `answers_review` | `sheet?, status?` | list of answers with file, page, question no., confidence | For the user's spot-checks |
| `answers_correct` | `answer_id, final_answer?, confirm?` | `{status}` | the user confirms (`status=confirmed`) or corrects (`status=corrected`) an answer |
| `essay_feedback` | `card_id or prompt, answer_text, rubric?` | `{rubric_id, rubric_version, criteria: [{id, level, comment, evidence_quote}], overall_comment, provenance: ai_unverified}` | Optional, on request only, Western Philosophy. Uses the active rubric (§5.3). Never changes the self-rating or the schedule |
| `attempt_log` | `item_ref, outcome, note?, media_path?` | `{attempt_id}` | Homework done off-card; media path must be on the allowlist |

Hard rules in code: daily caps on new cards and reviews; `back` is hidden until reveal; hint level gating; network only to the configured LLM endpoint; uploads only of files listed in `lectures.yaml`.
Tables: `cards, card_state, review_events, attempts(id, ts, course, topic, item_ref, kind, answer_text, outcome, self_rating, hint_levels, t_first_action_s, t_reveal_s, media_path, note, schema_version), drafts, official_answers(id, course, sheet_file, page, question_no, final_answer, unit, answer_kind, confidence, status: user_provided|extracted|flagged|confirmed|corrected, source: user|ai, extracted_by_model, extracted_at, corrected_value, note), essay_feedback_log(id, ts, card_id, rubric_id, rubric_version, criteria_json, model), figures(card_id, sheet_or_lecture_file, page, crop_box, image_path), meta, pages_fts`.

## 5. Voice UX, Study/Focus mode and the Gatekeeper (challenges 5 and 8)

- **Two separate activities.** *Study/Focus* (working on problem sheets): Kurisu is silent. The `study` server is still reachable, but **only when the user speaks first** ("Kurisu, hint for 3b"). *Review* (cards) is an explicit session the user starts ("five cards"), or accepts from the boot briefing. The briefing goes through the Gatekeeper like any proactive line, and never during Focus.
- **Pull-only hints, enforced.** r2's "silence timeout → offer a hint" is **removed**, because it was push. The `study` MCP has no scheduler or event source, so it can't trigger speech at all. Hints come only from tool calls the brain makes in reply to an ASR turn. Defence in depth: `hint` requires a `user_turn_id` and the server rejects the call if that turn is older than ~60 s (by reading the core service's speech/ASR log). Whether OLV exposes a usable turn id is **unverified**. If it doesn't, the persona rule plus the audit log are the fallback.
- **The Gatekeeper's role:** it governs *proactive* speech only (briefing proposals, Dispatcher callbacks). Replies to the user's own request aren't proactive and pass straight through, so a hint is never blocked or counted against the reminder cap. Review proposals in the briefing **do** count toward the cap.
- **Grading loop with no model call:** front (spoken if `voice_ok`, otherwise shown in the bubble with "card on screen") → the user answers aloud or says "show me" → `review_reveal` → Kurisu reads the back → "Again, hard, good, easy?" → `review_grade`. Latency per card is about one TTS turn. Saying "why?" calls `card_explain`. The ASR'd answer text is stored for v1.0 but isn't graded.
- Analog Circuits cards with formulas or circuit figures are `voice_ok=false`: Kurisu says "card on screen" and the bubble shows the formula and the figure crop. Western Philosophy cards are mostly speakable.
- Equation-heavy backs go on screen, not through TTS (`voice_ok=false`). How OLV renders LaTeX in the bubble is **unverified**, so test it in week 7. Plain Unicode for simple expressions may be the pragmatic choice.
- Persona lines that refer to history ("third lapse on this topic this week") must come from `attempts` counts and are never invented.

### 5.1 Hint policy: official final answers only

The user's problem sheets come with **official final answers only, no worked solutions**. So:

- **Every hint carries a provenance label** stored with it and spoken or shown with it: `official` (the final answer from `official_answers`), `notes` (a pointer to lecture pages, quoting the notes), or `ai_unverified` (model-generated guidance).
- **Level 1:** which lecture pages are relevant (`notes`). **Level 2:** a strategic nudge, e.g. which principle or method applies (`ai_unverified`). **Level 3:** the next step (`ai_unverified`). **Level 4:** **only the official final answer** (`official`). If no official answer is stored, level 4 says so and offers nothing more. It never substitutes an AI answer.
- **AI-generated steps are never presented as official.** Kurisu introduces them as her own unverified suggestion ("My guess at the next step, not from the official solutions"); the bubble shows an "unverified" tag.
- **Answer check in code:** before any `ai_unverified` step guidance is returned, the server asks the model to carry the approach through to a final result and compares it with the official final answer (numeric tolerance or symbolic/string match). If they disagree, or the check can't be done, the hint is withheld or returned with `verified=false` and the wording "this may be wrong". A match makes it "consistent with the official answer", which is still not "official".
- The hint never reveals the official final answer below level 4, even inside an AI step.
- Answer priority for level 4 and the answer check: `user_provided` > `corrected`/`confirmed` > `extracted`. `user_provided` answers are spoken as "your own answer", not as official. Only `confirmed`, `corrected` or `extracted` answers count as official, and `extracted` ones are spoken as "the official answer, as I read it from sheet N page P; not yet checked by you". `flagged` answers are never revealed; level 4 then says the answer couldn't be read reliably and points to the sheet page.
- **Western Philosophy:** there is usually no single final answer. Hints are `notes` pointers (relevant lecture or reading pages) and `ai_unverified` prompts such as "what is the strongest objection to this premise?". The numeric answer check does not apply; level 4 reveals an official answer only if the sheet has one.
- Every hint (level, provenance, verified flag) is written to `attempts`, which feeds v1.0 diagnosis.

### 5.2 Answer sourcing: The user's own answers first, then AI extraction

**Sourcing order (enforced in code):**
1. **Once per problem sheet** (decided by the user), the first time a sheet needs an answer (a hint request, or the user adds the sheet), Amadeus **asks the user whether she has her own answers or answer files** for that sheet (`answers_ask`). The reply is stored per sheet and never asked again for that sheet. This is a reply in an ongoing conversation, not proactive speech.
2. If she does, they are stored with `answers_add_user` as `status=user_provided`, `source=user`, with the same provenance fields (sheet file, page if known, question number, and the answer file path if any). If she points to an answer file, the AI may read that file to transcribe it, but rows still count as `user_provided`, with low-confidence transcriptions flagged for her to check.
3. **Only if she has none** for those questions does `answers_extract` run on the sheet PDFs. The server refuses `answers_extract` for questions that already have a `user_provided` answer or where `answers_ask` hasn't been answered.
4. **Priority:** `user_provided` answers always win over extracted ones. If both exist (e.g. she adds her own later), the extracted row is kept for audit but not used; a disagreement between them is shown to her once, never silently resolved.

**AI extraction** (step 3): `answers_extract(sheet_file)` sends the problem-sheet PDF to the active vision model (§2.1) and asks for strict JSON, one item per question:
`{question_no, page, final_answer, unit, answer_kind: numeric|symbolic|text|none, confidence: 0-1, evidence_quote}`.

- **Provenance is mandatory:** every row stores the sheet file, page number and question number, plus the model id and time of extraction.
- **Status:** rows are written as `extracted`. They are official answers *as read by the AI*, not yet checked by the user.
- **Flag, don't guess:** a row is set to `flagged`, with no `final_answer`, when the model's confidence is below a threshold (e.g. 0.8), the evidence quote isn't found in the page text, the answer is illegible, or the question number is ambiguous. Code also flags rows where a second extraction pass (same or another provider) disagrees.
- **Spot-check and correct:** `answers_review` lists answers by sheet and status; the user can confirm (`confirmed`) or fix (`corrected`, keeping the original extracted value for audit) by voice or in a simple table view. The briefing can mention "3 flagged answers on sheet 2" once, through the Gatekeeper.
- **Use in hints:** see §5.1. Flagged answers are never revealed or used for the answer check.
- Western Philosophy sheets without final answers produce rows with `answer_kind=none`, so hints know there is nothing official to reveal.

### 5.3 Western Philosophy essay feedback: rubric-based

Essay feedback is driven by a **configurable rubric file**, `config/rubrics/western-philosophy.yaml`. The default below ships with Amadeus; **the user's tutor's rubric can replace it** by dropping in a file with the same schema and pointing `active_rubric` at it in the course profile. No code change.

```yaml
# config/rubrics/western-philosophy.yaml (default; replaceable by the tutor's rubric)
id: wp-default
version: 1
course: western-philosophy
levels: [1, 2, 3, 4]          # 1 = weak, 4 = excellent
criteria:
  - id: thesis_clarity
    name: Thesis clarity
    levels:
      1: No identifiable thesis, or it does not answer the question
      2: Thesis present but vague or only partly answers the question
      3: Clear thesis that answers the question
      4: Precise, contestable thesis that frames the whole answer
  - id: argument_structure
    name: Argument structure
    levels:
      1: Assertions without reasons
      2: Some reasons, but gaps or unclear links between premises and conclusion
      3: Valid structure with explicit premises and conclusion
      4: Tight, well-ordered argument; each step earns its place
  - id: use_of_sources
    name: Use of sources and texts
    levels:
      1: No reference to the texts
      2: Mentions texts loosely or inaccurately
      3: Accurate reference to the relevant texts and positions
      4: Precise, well-chosen textual evidence that supports the argument
  - id: objections_replies
    name: Objections and replies
    levels:
      1: No objections considered
      2: A weak or strawman objection
      3: A serious objection with a reasonable reply
      4: The strongest objection, charitably stated, with a convincing reply
  - id: conceptual_accuracy
    name: Conceptual accuracy
    levels:
      1: Key concepts misused
      2: Concepts mostly right with notable errors
      3: Concepts used accurately
      4: Concepts used precisely, with relevant distinctions drawn
```

- **Per-criterion output:** for each criterion, a level, a one or two sentence comment, and an `evidence_quote` from the user's answer. Code validates that every criterion in the active rubric is present and every level is in range; otherwise the feedback is discarded and retried once.
- **Always labelled unverified:** the result carries `provenance: ai_unverified`, Kurisu introduces it as "my unofficial reading against the rubric", and the bubble shows the tag and the rubric id and version.
- **Never changes the schedule:** feedback is stored in `essay_feedback_log` for v1.0 diagnosis only. The SM-2 state changes only through the user's self-rating.
- **Voice:** Kurisu speaks only the overall comment and the weakest criterion; the full table is on screen.
- **Tutor rubric:** any number of criteria and levels is allowed; the schema check uses whatever the active file defines. Rubric changes bump `version`, so old feedback stays interpretable.

## 6. Week fit and priority order

| When | Work | Days [E] |
|---|---|---|
| Wk 5–6 | Schema for `attempts`/`review_events` on paper; write `lectures.yaml` for Analog Circuits and Western Philosophy while studying | 0.5 (no code) |
| Wk 7–8 (alongside priority 2) | **Minimum slice:** `study` skeleton, `cards_add`, `review_next/reveal/grade` + SM-2, `attempts`, `study_status` in the briefing; then `cards_generate/approve` | 4.5–6 |
| Wk 9–10 (with the Dispatcher slip) | FTS5 `lecture_find`, `answers_ask/add_user/extract/review/correct` + `hint`, rubric-based `essay_feedback`, `card_explain`, optional Anki export | 4–5 |
| v1.0 | Media capture for think-aloud, FSRS replay over `review_events` | — |

**Priority order** (The user decides scope as she goes): v3's v0.5 priorities stay as they are (study mode / briefing / calendar / search, then late-night reminders and forced blocking, then the Dispatcher MVP). Within the `study` server, build in this order: (1) `attempts` schema + review loop with SM-2 + `cards_add` + `study_status`; (2) `cards_generate/approve`; (3) `answers_ask/add_user`, then `answers_extract/review/correct`, + `hint` (Analog Circuits) and rubric-based `essay_feedback` (Western Philosophy); (4) `lecture_find` (FTS5) and `card_explain`; (5) optional Anki export. Whatever is not done by the end of v0.5 rolls into the next version without changing the order. The v3 rule still applies that none of this may eat into v1.0 thinking-diagnosis time.

## 7. Verdicts on the narrower challenges

- **DeepTutor on the always-on Linux box (challenge 4): No, not in v0.5 or v1.0.** It would need a Mac→box network path (Tailscale or similar), auth in front of an API that has no MCP surface, TLS, and university notes stored on a third machine with its own backups and patching. It would also run a repo that had a credential incident on 2026-11-20. That's at least 2–3 days of ops work with no learning payoff for v1.0, for features (mastery, deep solve) that §3 defers anyway. Revisit only if a future multi-course v1.x needs heavy RAG and the self-built harness already runs on that box.
- **Supply chain, copying vs pip (challenge 7):** I read the ~30 lines of `schedule()` in full and retype them, so the copy contains only arithmetic I've inspected, with no imports, network or file I/O. That carries essentially no supply-chain risk. `pip install deeptutor` would instead run its code with my credentials and pull a large transitive tree (and PyMuPDF/AGPL in `[full]`). **Don't pip-install it.** Keep the Apache-2.0 attribution in a header plus `THIRD_PARTY_NOTICES.md`. Caveat: my local checkout is shallow, so I couldn't check whether `scheduler.py` was touched by the incident commits. That doesn't matter for retyped arithmetic, but **don't copy any file wholesale without reading it**.
- **Anki export (challenge 6), updated [V]:** `deeptutor/notes/anki_export.py`'s `markdown_to_anki_html` docstring (~l.73) says `$…$`/`$$…$$` become MathJax `\(…\)`/`\[…\]`. The code (~l.104–106) stashes `\[…\]` for block math and `\(…\)` for inline math, with HTML escaping inside. So **store cards in `$…$` and convert on export**, following that approach.

## 8. Verified facts with sources

- Claude PDF support [V]: max request 128 MB; **600 pages per request (100 when context < 1M tokens)**; each page goes in as extracted text + an image; 1,500–3,000 text tokens + ≤1,568 image tokens per page; dense PDFs can hit context before the page limit. Haiku 4.5, Sonnet/Opus 4.6+ and the 5-family are supported. https://platform.claude.com/docs/en/build-with-claude/pdf-support
- Gemini document processing [V]: **≤1,000 pages per PDF, ≤50 MB per file** (inline or Files API); pages rendered to images plus embedded text at no extra charge; ~280/560/1,120 tokens per page (low/medium-default/high) on Gemini 3/4, 258 on 2.5; Files API storage 48 h; slicing bills only the pages you send. https://aistudio.google.com/docs/document-processing (redirected from ai.google.dev/gemini-api/docs/document-processing)
- DeepTutor [V, source]: `services/practice/scheduler.py` (60 lines, SM-2-style cold-start, again/hard/good/easy); `notes/anki_export.py` MathJax conversion as above; no MCP server; `agents/question/pipeline.py` 2,340 lines (so don't vendor it).
- v3 [V]: §7.1 quiet in study mode and try-first; §10.1 one-course pilot (The user has since chosen two: Analog Circuits and Western Philosophy); §10.3 weeks 7–8 also hold priority-2 work and the study plan runs in parallel.
- Unverified: all RAM and latency numbers; card quality on the user's actual notes; OLV LaTeX rendering; OLV turn ids; current per-token prices (check the pricing pages before setting the §8.4 cost cap).

## 9. Open questions for the user

1. ~~Which pilot course?~~ **Answered:** Analog Circuits and Western Philosophy. Still open: what format are the notes for each (typed PDF, scanned slides, handwritten), and roughly how many pages and lectures?
2. ~~May lecture PDFs be uploaded?~~ **Answered: yes**, the school allows it.
3. ~~Default provider?~~ **Answered:** Gemini default, Anthropic API allowed for now. Still open: monthly cost cap for `study`, and which model ids to pin.
4. Scheduler: **default is Amadeus** (The user doesn't use Anki yet). Still open: whether she wants the optional Anki export for phone review at all.
5. Daily caps: new cards per day, review proposals per day, and whether those proposals share the Gatekeeper's reminder cap.
6. ~~Official solutions / who enters answers?~~ **Answered:** final answers only. Amadeus first asks whether the user has her own answers or answer files (`user_provided`, highest priority); only if not does the AI extract them from the sheet PDFs (§5.2). Still open: in what form her own answers usually are (handwritten photos, typed notes, PDFs), and for extraction where the answers sit (same PDF as the questions, a separate answer sheet, or an end-of-book page), and how many extracted answers per sheet the user wants to spot-check (e.g. all flagged plus a random 20%).
7. Should answer text (and later audio) go into `attempts` from day one, or text only?
8. Western Philosophy: do the sheets have any official answers at all (e.g. model points or reading lists), or only essay questions? If none, hints for that course use notes only and level 4 says there is no official answer.
9. ~~Essay feedback rubric?~~ **Answered:** rubric-based, default rubric in `config/rubrics/western-philosophy.yaml` (§5.3). Still open: can the user get her tutor's rubric or marking criteria to replace the default, and is a 4-level scale right?
10. Analog Circuits: tolerance for numeric answer matching (e.g. ±2%, or by significant figures), and whether component values in diagrams are reliably legible in the PDFs.
11. ~~Should Amadeus ask about her own answers once per sheet, or per question?~~ **Answered: once per sheet.**


## 10. DeepTutor at a glance (verified 2026-12-01)

- HKUDS/DeepTutor, Apache-2.0, v1.7.4 released 2026-11-20, about 64.6k stars, very active (about 600 commits in November 2026). https://github.com/HKUDS/DeepTutor , https://github.com/HKUDS/DeepTutor/releases/tag/v1.7.4
- Architecture: FastAPI backend on port 8001 (REST + WebSocket), Next.js frontend on 3782, Electron desktop app (macOS Apple Silicon DMG, 482 MB), Docker image, CLI and Python SDK. One in-house agent loop (no LangChain); features are "capabilities" on that loop.
- MCP: DeepTutor is an MCP *client* only (`requirements/core.txt`: `mcp`; `api/routers/space_mcp.py` manages servers it consumes). It does **not** expose an MCP server, so using it from OLV would need a wrapper.
- Features: tutor chat, knowledge bases (LlamaIndex + FAISS by default; LightRAG, GraphRAG, PageIndex, Obsidian optional; RAG-Anything not used), Deep Solve (solve mode tools on the chat loop), question generation + question bank with SM-2-style spaced review (`services/practice/scheduler.py`), Mastery Path (`capabilities/mastery`, `deeptutor/learning/`), Deep Research, Learning Notebook with Anki export, Books, Visualize, Audio Overview, and more.
- Requirements: no GPU or PyTorch in the standard install; cloud LLMs (OpenAI-compatible, Anthropic, Gemini and others) or local (Ollama, LM Studio, llama.cpp). Default PDF parser is text-only; MinerU is optional (local or cloud). Python >= 3.11.
- Licensing notes: PyMuPDF (AGPL-3.0) is in the base parsing stack; MinerU has extra attribution terms; Remotion (video lessons) is source-available.
- Security: the v1.7.4 release notes report desktop release credentials exposed in GitHub Actions artifacts on 2026-11-20 and a rotated update-signing key. Use >= v1.7.4 if the desktop app is ever tried.
- No official RAM figure exists. The 0.7-1.5 GB sidecar estimate is unmeasured.

## 11. Review notes from the orchestrating agent

Points where the orchestrator disagreed with Claude's round-2 draft, and the outcome:

| Point | Round-2 position | Challenge | Outcome |
|---|---|---|---|
| Retrieval | pypdf chunks + cloud embeddings + hybrid search | One or two courses need no vectors; pypdf mangles STEM equations | Conceded: lecture map + optional FTS5 + native PDF pages to Gemini/Claude |
| Effort | 5-7 days | the user is learning Python in parallel; weeks 7-8 hold priority-2 work | Conceded: minimum slice 4.5-6 days, all items 8-10.5 days (§6 now gives a neutral priority order) |
| DeepTutor on the Linux box | "Maybe, on another machine" | Needs a clear verdict | Clear no for v0.5 and v1.0 |
| Hints | Offered after a silence timeout | That is push, against study-mode quiet | Pull-only; the server has no timers |
| Grading | LLM proposes a rating per card | Unnecessary cost and voice latency | Pure-code grading; LLM explanation only on request |
| Anki math | Unverified | Checked in source | DeepTutor converts `$...$` to MathJax `\(...\)`; reuse the approach |

Still open between the orchestrator and Claude: Claude keeps FTS5 as an optional week 9-10 item; hint latency (estimated 2-6 s) is unmeasured.

Additional points (orchestrator and Codex general advice):
- **Language mismatch.** The user talks to Amadeus mostly in Chinese while the notes are English. SQLite FTS5's default tokenizer does nothing useful for Chinese queries, so `lecture_find` should let the LLM translate the query to English keywords first, or match against the hand-written English `topics` in `lectures.yaml`.
- **ASR correction before logging.** Technical terms are often misrecognised; let the user say "no, I said ..." before an answer is stored in `attempts`.
- **Voice commands for review:** repeat, slower, skip, show on screen, stop; resume an interrupted review session; fail gracefully when offline (review loop works offline because grading is pure code; generation and hints do not).
- **Measure before committing:** in week 7, measure the `study` process RSS, one 25-page Gemini call's latency and cost, and OLV's LaTeX rendering in the bubble.
