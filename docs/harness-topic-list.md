# Amadeus Harness: The Ultimate Topic List

A topic-by-topic checklist for learning to build the Amadeus brain (the "harness"), in the spirit of the Codeforces *Ultimate Topic List*. Every topic has the same shape: why it matters for Amadeus, videos to **watch**, material to **read**, and a concrete thing to **build** with a "done when" check. It expands the study plan in [`amadeus-plan-v3.md`](amadeus-plan-v3.md) §10.3 and does not replace it: where the two disagree, the plan wins.

Last link check: 2026-12-02. Every URL below was opened when this file was written. Titles are the pages' own titles. Where no good video was found, the topic says so instead of padding the list.

## How to use this list

1. **Do the `[core]` topics in plan order** (see the schedule below). `[optional]` topics are background; skip them until you have a reason.
2. **Always do the Build item.** The plan's rule still applies: each week ends with something you can check. Reading and watching without building does not count as done.
3. **Tick the boxes** (`- [ ]` becomes `- [x]`) in your own copy or commit them as you go. A topic is finished when its Build box is ticked and its "done when" is true.
4. **Time-box the reading.** You do not need every link. Pick one video and one or two reads per topic, then build.

### Markers

| Marker | Meaning |
|---|---|
| `[core]` | Needed for the plan; do it |
| `[optional]` | Background or deferred; skip freely |
| `★☆☆` / `★★☆` / `★★★` | Difficulty for you (strongest in Python, CNN background, new to Transformers and harnesses): ★ gentle, ★★ needs real focus, ★★★ hard or long |
| `W1`, `W2`, `W3` | Plan §10.3, Part 1 study weeks (alongside the first 3 weeks of v0.1) |
| `W8–10` | Plan §10.3, Part 2 "harness essentials", before the core is replaced after v0.5 |
| `v0.1`, `v0.5`, `v1.0` | The roadmap version (plan §10.1) in which the topic is needed |

### Suggested schedule

| When | Topics (numbers are in the headings below) |
|---|---|
| W1 | 1, 2, 4 (and 19 for the filesystem MCP setup) |
| W2 | 5, 7, 8, 9, 25, 26 (6 if you want the swap-the-model design early) |
| W3 | 10, 11, 15, 16, 17, 18, 20 (41 and 42 optional, as plan preparation for the Dispatcher) |
| Alongside v0.1 | 14, 21, 23, 28, 36, 45, 46 |
| W8–10 | 29, 30, 33, 34, 27, 37, 38 (12 optional) |
| v0.5 | 22, 31, 35, 40, 41, 42, 43, 47 |
| Later or optional | 3, 13, 24, 32, 39, 44, 48 |

### Sections (48 topics)

- [A. Foundations](#a-foundations) — 4 topics
- [B. Talking to models](#b-talking-to-models) — 4 topics
- [C. The agent loop](#c-the-agent-loop) — 6 topics
- [D. Tools and MCP](#d-tools-and-mcp) — 5 topics
- [E. Permissions and safety](#e-permissions-and-safety) — 5 topics
- [F. Streaming and latency](#f-streaming-and-latency) — 4 topics
- [G. Context and memory](#g-context-and-memory) — 4 topics
- [H. Reliability](#h-reliability) — 4 topics
- [I. Evaluation](#i-evaluation) — 3 topics
- [J. Delegation and the Dispatcher](#j-delegation-and-the-dispatcher) — 5 topics
- [K. Voice pipeline specifics](#k-voice-pipeline-specifics) — 4 topics

---

## A. Foundations

_Just enough model intuition to make good engineering decisions. The harness is an engineering problem, not a model-internals problem, so this section is deliberately short._

### 1. What an LLM is (Transformer intuition)

`[core]` `★☆☆` `W1`

**Why it matters:** You will tune prompts, context and cost without a mental model of what the model is doing; this gives you the minimum one. Your CNN background helps: attention is the new part.

**Watch**
- [ ] [Large Language Models explained briefly](https://www.youtube.com/watch?v=LPZh9BOjkQs) — 3Blue1Brown. Start here (short).
- [ ] [Transformers, the tech behind LLMs (Deep Learning ch. 5)](https://www.youtube.com/watch?v=wjZofJX0v4M) — 3Blue1Brown
- [ ] [Attention in transformers, step-by-step (Deep Learning ch. 6)](https://www.youtube.com/watch?v=eMlx5fFNoYc) — 3Blue1Brown. Attention; watch once for intuition, do not chase the maths.
- [ ] [But what is a neural network? (Deep Learning ch. 1)](https://www.youtube.com/watch?v=aircAruvnKk) — 3Blue1Brown. Skip if you already know it from CNNs.
- [ ] [\[1hr Talk\] Intro to Large Language Models](https://www.youtube.com/watch?v=zjkBMFhNj_g) — Andrej Karpathy. Optional, about an hour; a broad overview of what these models are and how they are used.

**Read**
- [ ] [The Illustrated Transformer](https://jalammar.github.io/illustrated-transformer/) — Jay Alammar. Optional companion to the 3Blue1Brown videos.

**Build**
- [ ] Write a one-page “LLM in my own words” note: tokens, context window, next-token prediction, temperature, why the model can be confidently wrong.
  - **Done when:** You can answer, without looking: what is a token, what is the context window, why does the same prompt give different answers at temperature 1, and why can a tool call fail even when the prompt looks right.

### 2. Tokens, context windows and sampling

`[core]` `★☆☆` `W1–2`

**Why it matters:** Latency, cost and “she forgot what I said” are all token problems; you need to see tokens to manage them.

**Watch**
- [ ] [Let's build the GPT Tokenizer](https://www.youtube.com/watch?v=zduSFxRajkE) — Andrej Karpathy. Optional, long; watch the first part for why tokens exist.

**Read**
- [ ] [Context windows](https://platform.claude.com/docs/en/build-with-claude/context-windows) — Claude Platform Docs. Concept transfers to any provider even though this is Claude's page.
- [ ] [OpenRouter API Reference](https://openrouter.ai/docs/api-reference/overview) — OpenRouter. Look at the `usage` block in a response.

**Build**
- [ ] Script: send a chat history that grows by one turn at a time and record prompt tokens and latency per turn (the usage figures come back in the API response). Plot both.
  - **Done when:** You can say, for your Gemini Flash setup, roughly how many tokens a 50-turn conversation uses and how much time the extra context adds.

### 3. Build GPT from scratch (deferred)

`[optional]` `★★★` `after v0.5`

**Why it matters:** Deep understanding of the model itself. Plan §10.3 marks this optional: it takes several days to follow properly and helps little with harness work.

**Watch**
- [ ] [Let's build GPT: from scratch, in code, spelled out.](https://www.youtube.com/watch?v=kCc8FmEb1nY) — Andrej Karpathy. About two hours, plus a lot of pausing.
- [ ] [Deep Dive into LLMs like ChatGPT](https://www.youtube.com/watch?v=7xTGNNLPyMI) — Andrej Karpathy. Optional follow-up for how chat models are trained.

**Read**
- [ ] [karpathy/ng-video-lecture](https://github.com/karpathy/ng-video-lecture) — GitHub. Code and notebooks from the lecture.
- [ ] [karpathy/nanoGPT](https://github.com/karpathy/nanoGPT) — GitHub
- [ ] [karpathy/minbpe](https://github.com/karpathy/minbpe) — GitHub. Tokenizer from the lecture series.

**Build**
- [ ] Follow the lecture and train a character-level model on your own Markdown notes.
  - **Done when:** The model produces text in the style of your notes and you can explain what one attention head does.

### 4. Read a real voice agent: Open-LLM-VTuber's agent layer

`[core]` `★★☆` `W1`

**Why it matters:** This is the code your self-built harness will replace; knowing where it builds context, calls the model and hands text to TTS tells you exactly what to rebuild.

**Watch**
- _No vetted video for OLV internals; the docs and source below are the resource._

**Read**
- [ ] [Backend Architecture Overview](https://docs.llmvtuber.com/en/docs/user-guide/backend/structure) — Open LLM Vtuber docs
- [ ] [Agent](https://docs.llmvtuber.com/en/docs/user-guide/backend/agent) — Open LLM Vtuber docs
- [ ] [src/open_llm_vtuber/agent/](https://github.com/Open-LLM-VTuber/Open-LLM-VTuber/tree/main/src/open_llm_vtuber/agent) — OLV source. Start with the factory and the interface.
- [ ] [agent_interface.py](https://github.com/Open-LLM-VTuber/Open-LLM-VTuber/blob/main/src/open_llm_vtuber/agent/agents/agent_interface.py) — OLV source
- [ ] [basic_memory_agent.py](https://github.com/Open-LLM-VTuber/Open-LLM-VTuber/blob/main/src/open_llm_vtuber/agent/agents/basic_memory_agent.py) — OLV source. Find `_to_messages`, `_openai_tool_interaction_loop`, `handle_interrupt`, `chat_with_memory`.
- [ ] [stateless_llm/openai_compatible_llm.py](https://github.com/Open-LLM-VTuber/Open-LLM-VTuber/blob/main/src/open_llm_vtuber/agent/stateless_llm/openai_compatible_llm.py) — OLV source. How the streaming LLM call is made.
- [ ] [conversations/single_conversation.py](https://github.com/Open-LLM-VTuber/Open-LLM-VTuber/blob/main/src/open_llm_vtuber/conversations/single_conversation.py) — OLV source. `process_single_conversation`: ASR text in, agent, TTS out.
- [ ] [conversations/tts_manager.py](https://github.com/Open-LLM-VTuber/Open-LLM-VTuber/blob/main/src/open_llm_vtuber/conversations/tts_manager.py) — OLV source. `TTSTaskManager`: how sentences become audio.
- [ ] [utils/sentence_divider.py](https://github.com/Open-LLM-VTuber/Open-LLM-VTuber/blob/main/src/open_llm_vtuber/utils/sentence_divider.py) — OLV source. `SentenceDivider`: how streamed text is cut into speakable chunks.

**Build**
- [ ] The plan's week-1 note: one page tracing a single spoken turn through OLV, with file and function names.
  - **Done when:** Your note says where context is built, where the model is called, and where output is handed to TTS, and a friend could find each place from your note alone.

---

## B. Talking to models

_Everything the harness does is built on one HTTP call. Get fluent with it before adding anything else._

### 5. Chat APIs, messages and roles

`[core]` `★☆☆` `W2`

**Why it matters:** The harness is a loop around this call: you own the message list, so you own the context.

**Watch**
- [ ] [How I use LLMs](https://www.youtube.com/watch?v=EWvNQjAaOHw) — Andrej Karpathy. Optional; a user-level view of what the models can do.

**Read**
- [ ] [OpenRouter API Reference](https://openrouter.ai/docs/api-reference/overview) — OpenRouter. Amadeus calls Gemini Flash through OpenRouter (OpenAI-compatible API).
- [ ] [Text generation](https://ai.google.dev/gemini-api/docs/text-generation) — Gemini API
- [ ] [Factor 2: Own your prompts](https://github.com/humanlayer/12-factor-agents/blob/main/content/factor-02-own-your-prompts.md) — 12-Factor Agents. Own your prompts: treat prompts as code.
- [ ] [Fuck You, Show Me The Prompt.](https://hamel.dev/blog/posts/prompt/) — Hamel's Blog. Always look at the exact text your framework sends.

**Build**
- [ ] A terminal chat script (about 40 lines, no framework): keep a `messages` list, call Gemini Flash through OpenRouter, print the reply, save the history to a JSON file.
  - **Done when:** You can hold a 20-turn conversation, quit, resume from the file, and change the model by editing one config string.

### 6. Provider-agnostic design (models you can swap)

`[core]` `★★☆` `W2–3`

**Why it matters:** A stated design principle of Amadeus is that the model can be swapped; this is how you keep that true when each provider formats tools slightly differently.

**Watch**
- _No vetted video; the docs are short._

**Read**
- [ ] [Model Fallbacks](https://openrouter.ai/docs/guides/routing/model-fallbacks) — OpenRouter
- [ ] [Language Models (LLM)](https://docs.llmvtuber.com/en/docs/user-guide/backend/llm) — Open LLM Vtuber docs. OLV already abstracts several LLM backends; see how.
- [ ] [Building A Generative AI Platform](https://huyenchip.com/2024/07/25/genai-platform.html) — Chip Huyen. Where the model gateway sits in a bigger system.

**Build**
- [ ] Put the model call behind a tiny `LLM.chat(messages, tools) -> reply` interface with two implementations (OpenRouter and a second one of your choice).
  - **Done when:** The same test conversation passes against both implementations with only a config change.

### 7. Structured JSON output and validation

`[core]` `★★☆` `W2`

**Why it matters:** The v0.1 Gatekeeper path depends on the model returning `{should_speak, message}` that you can trust; invalid output must mean silence, not a crash.

**Watch**
- _No vetted video dedicated to this; the 12-Factor Agents talk in topic 12 covers the idea (natural language to JSON)._

**Read**
- [ ] [Structured model outputs](https://developers.openai.com/api/docs/guides/structured-outputs) — OpenAI API
- [ ] [Structured Outputs](https://openrouter.ai/docs/guides/features/structured-outputs) — OpenRouter
- [ ] [Structured outputs](https://ai.google.dev/gemini-api/docs/structured-output) — Gemini API
- [ ] [Structured outputs](https://platform.claude.com/docs/en/build-with-claude/structured-outputs) — Claude Platform Docs
- [ ] [Models](https://docs.pydantic.dev/latest/concepts/models/) — Pydantic Docs
- [ ] [Validators](https://docs.pydantic.dev/latest/concepts/validators/) — Pydantic Docs. Length and type checks.
- [ ] [json — JSON encoder and decoder](https://docs.python.org/3/library/json.html) — Python docs

**Build**
- [ ] Write the Gatekeeper judge: given an event plus context, return `{should_speak, message}` validated with Pydantic (field types, message length limit). On any validation failure stay silent and log why.
  - **Done when:** 20 fixture inputs, 5 of them deliberately malformed model outputs, all end in either a valid result or a logged silence, never an exception.

### 8. Prompting, persona and few-shot

`[core]` `★☆☆` `W2`

**Why it matters:** Kurisu's voice comes from a persona prompt plus 20–30 short examples; a few good examples beat a long description.

**Watch**
- _No vetted video specific to persona and few-shot prompting._

**Read**
- [ ] [Prompt engineering overview](https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/overview) — Claude Platform Docs
- [ ] [Prompting best practices (see “use examples effectively”)](https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/claude-prompting-best-practices#use-examples-effectively) — Claude Platform Docs. The section on examples applies to any model.
- [ ] [Factor 2: Own your prompts](https://github.com/humanlayer/12-factor-agents/blob/main/content/factor-02-own-your-prompts.md) — 12-Factor Agents

**Build**
- [ ] Write the Kurisu persona prompt and 20–30 example exchanges (1–3 sentences, emotion tags) in a plain file your harness loads.
  - **Done when:** On 10 new test messages, every reply is 1–3 sentences with a valid emotion tag, and she stays in character on two off-topic questions (judge by reading).

---

## C. The agent loop

_What an agent is, mechanically: a loop that builds context, calls the model, runs tools and feeds results back._

### 9. Function calling (tool use)

`[core]` `★★☆` `W2`

**Why it matters:** Every tool in Amadeus, including the Dispatcher, is reached by the model emitting a structured call that your code executes.

**Watch**
- [ ] [OpenAI Function Calling - Full Beginner Tutorial](https://www.youtube.com/watch?v=aqdWSYWC_LI) — Dave Ebbelaar. Beginner walkthrough with OpenAI; the concepts carry over.

**Read**
- [ ] [Function calling](https://developers.openai.com/api/docs/guides/function-calling) — OpenAI API
- [ ] [Function calling with the Gemini API](https://ai.google.dev/gemini-api/docs/function-calling) — Gemini API
- [ ] [Tool & Function Calling](https://openrouter.ai/docs/guides/features/tool-calling) — OpenRouter. The form you will actually use through OpenRouter.
- [ ] [Tool use with Claude](https://platform.claude.com/docs/en/agents-and-tools/tool-use/overview) — Claude Platform Docs
- [ ] [Handle tool calls](https://platform.claude.com/docs/en/agents-and-tools/tool-use/handle-tool-calls) — Claude Platform Docs. Shows the result-return half of the loop.
- [ ] [How to call functions with chat models](https://cookbook.openai.com/examples/how_to_call_functions_with_chat_models) — OpenAI Cookbook

**Build**
- [ ] Give the model one fake tool (`get_weather(city)`), run the full round trip: model asks, you run, you send the result back, model answers.
  - **Done when:** Plan W2 check: the model calls the tool with valid arguments and the final answer uses the tool result; add a second tool and watch it choose between them.

### 10. Agents versus workflows

`[core]` `★★☆` `W3`

**Why it matters:** Most of Amadeus should be plain deterministic code with the model in small, well-bounded spots; this topic tells you where an open-ended agent loop is worth it.

**Watch**
- [ ] [How We Build Effective Agents: Barry Zhang, Anthropic](https://www.youtube.com/watch?v=D7_ipDqhtwk) — AI Engineer
- [ ] [Building more effective AI agents](https://www.youtube.com/watch?v=uhJJgc-0iTQ) — Anthropic
- [ ] [Tips for building AI agents](https://www.youtube.com/watch?v=LP5OCa20Zpg) — Anthropic
- [ ] [What's next for AI agentic workflows ft. Andrew Ng of AI Fund](https://www.youtube.com/watch?v=sal78ACtGTc) — Sequoia Capital. Optional; the case for agentic workflows.

**Read**
- [ ] [Building effective AI agents](https://www.anthropic.com/research/building-effective-agents) — Anthropic. The plan's required reading.
- [ ] [LLM Powered Autonomous Agents](https://lilianweng.github.io/posts/2023-06-23-agent/) — Lilian Weng, Lil'Log. Optional background.
- [ ] [Agents](https://huyenchip.com/2025/01/07/agents.html) — Chip Huyen. Optional; longer, covers planning and failure modes.
- [ ] [patterns/agents](https://github.com/anthropics/anthropic-cookbook/tree/main/patterns/agents) — Claude Cookbooks (GitHub). Runnable examples of the patterns in the post.
- [ ] [The Rise of the AI Engineer](https://www.latent.space/p/ai-engineer) — Latent Space. Optional; why this skill set exists.

**Build**
- [ ] In your notes, classify each Amadeus feature (Gatekeeper, morning briefing, study mode, Dispatcher) as workflow or agent, with one line of reasoning each.
  - **Done when:** Every feature has a label and a reason, and at least one that you first thought was an agent turned out to be a workflow.

### 11. Write the harness from scratch (about 100 lines)

`[core]` `★★☆` `W3`

**Why it matters:** This is the single most valuable exercise in the plan; once you have written the loop yourself, every framework becomes readable.

**Watch**
- _No vetted video that builds this end to end; the Amp article is the closest equivalent._

**Read**
- [ ] [How to Build an Agent](https://ampcode.com/how-to-build-an-agent) — Amp (Thorsten Ball). Short and exactly this exercise.
- [ ] [Factor 8: Own your control flow](https://github.com/humanlayer/12-factor-agents/blob/main/content/factor-08-own-your-control-flow.md) — 12-Factor Agents
- [ ] [Building agents with the Claude Agent SDK](https://claude.com/resources/articles/building-agents-with-the-claude-agent-sdk) — Anthropic. Optional; how Anthropic structures its own loop.
- [ ] [basic_memory_agent.py](https://github.com/Open-LLM-VTuber/Open-LLM-VTuber/blob/main/src/open_llm_vtuber/agent/agents/basic_memory_agent.py) — OLV source. Compare with OLV's loop in `_openai_tool_interaction_loop`.

**Build**
- [ ] Harness: build context, call model, parse tool calls, execute, append result, repeat. Two tools, a maximum step count, and a printed trace of each step.
  - **Done when:** It completes a two-tool task, always stops within the step limit, and the trace shows every model call and tool result.

### 12. Own your control flow (12-Factor Agents)

`[optional]` `★★☆` `W8–10`

**Why it matters:** Reliable agents are mostly deterministic code with small model loops; this gives you vocabulary and patterns for the later harness rewrite.

**Watch**
- [ ] [12-Factor Agents: Patterns of reliable LLM applications — Dex Horthy, HumanLayer](https://www.youtube.com/watch?v=8kMaTybvDUw) — AI Engineer. 17-minute summary.

**Read**
- [ ] [humanlayer/12-factor-agents](https://github.com/humanlayer/12-factor-agents) — GitHub. Skim the index, then the factors below.
- [ ] [Factor 3: Own your context window](https://github.com/humanlayer/12-factor-agents/blob/main/content/factor-03-own-your-context-window.md) — 12-Factor Agents
- [ ] [Factor 8: Own your control flow](https://github.com/humanlayer/12-factor-agents/blob/main/content/factor-08-own-your-control-flow.md) — 12-Factor Agents
- [ ] [Factor 9: Compact errors](https://github.com/humanlayer/12-factor-agents/blob/main/content/factor-09-compact-errors.md) — 12-Factor Agents
- [ ] [Factor 12: Stateless reducer](https://github.com/humanlayer/12-factor-agents/blob/main/content/factor-12-stateless-reducer.md) — 12-Factor Agents. Optional.

**Build**
- [ ] Refactor your harness into `step(state, event) -> (state, actions)` with the model call and tool execution kept outside it.
  - **Done when:** Replaying a saved event log with the model stubbed out reproduces the same final state every time.

### 13. ReAct, planning and reasoning (theory)

`[optional]` `★★☆` `after W3`

**Why it matters:** Background for why tool loops work and when an explicit “think first” step helps.

**Watch**
- _No vetted video for these papers._

**Read**
- [ ] [ReAct: Synergizing Reasoning and Acting in Language Models](https://arxiv.org/abs/2210.03629) — arXiv 2210.03629
- [ ] [LLM Powered Autonomous Agents](https://lilianweng.github.io/posts/2023-06-23-agent/) — Lilian Weng, Lil'Log. Planning and tool-use sections.
- [ ] [The “think” tool for complex tool use](https://www.anthropic.com/research/claude-think-tool) — Anthropic
- [ ] [Why We Think](https://lilianweng.github.io/posts/2025-05-01-thinking/) — Lilian Weng, Lil'Log. Optional, long.

**Build**
- [ ] Add a scratch “think” tool to your harness and run five multi-step questions with and without it.
  - **Done when:** A short written verdict (three sentences) on whether it helped, backed by the five runs.

### 14. Proactive events: Gatekeeper and debounce

`[core]` `★★☆` `v0.1 / W3–4`

**Why it matters:** Kurisu speaks without being asked; the Gatekeeper (DND, daily cap, minimum interval) must be hard rules in code, not a request in the prompt.

**Watch**
- [ ] [Andrej Karpathy: Software Is Changing (Again)](https://www.youtube.com/watch?v=LCEmiRjPEtQ) — Y Combinator. Partial autonomy and keeping the human in control.

**Read**
- [ ] [Factor 11: Trigger from anywhere](https://github.com/humanlayer/12-factor-agents/blob/main/content/factor-11-trigger-from-anywhere.md) — 12-Factor Agents
- [ ] [Coroutines and tasks](https://docs.python.org/3/library/asyncio-task.html) — Python docs (asyncio). Timers and background tasks.
- [ ] [asyncio — Asynchronous I/O](https://docs.python.org/3/library/asyncio.html) — Python docs

**Build**
- [ ] Implement the §3.1 loop without a model: a one-minute calendar-poll timer, a 30–60 s event-merge window, and the Gatekeeper rules. The numbers are yours to set.
  - **Done when:** Unit tests show five events inside the window yield one judgement, the third reminder of the day is blocked, and every block is written to the log.

---

## D. Tools and MCP

_All Amadeus tools are MCP servers, so the harness must be an MCP client._

### 15. MCP: concepts and architecture

`[core]` `★☆☆` `W3`

**Why it matters:** MCP is how every tool in Amadeus is exposed; you need the host / client / server picture before touching code.

**Watch**
- [ ] [Building Agents with Model Context Protocol - Full Workshop with Mahesh Murag of Anthropic](https://www.youtube.com/watch?v=kQmXtrmQ5Zg) — AI Engineer. Long workshop from Anthropic; watch the first half.
- [ ] [Full Course (Lessons 1-11) MCP for Beginners](https://www.youtube.com/watch?v=VfZlglOWWZw) — Microsoft Developer. Optional; full beginner course.

**Read**
- [ ] [What is the Model Context Protocol (MCP)?](https://modelcontextprotocol.io/docs/getting-started/intro) — modelcontextprotocol.io
- [ ] [Architecture overview](https://modelcontextprotocol.io/docs/learn/architecture) — modelcontextprotocol.io
- [ ] [Understanding MCP servers](https://modelcontextprotocol.io/docs/learn/server-concepts) — modelcontextprotocol.io
- [ ] [Understanding MCP clients](https://modelcontextprotocol.io/docs/learn/client-concepts) — modelcontextprotocol.io
- [ ] [Introducing the Model Context Protocol](https://www.anthropic.com/news/model-context-protocol) — Anthropic. Optional; the original announcement.
- [ ] [Introduction to Model Context Protocol (course)](https://academy.claude.com/courses/introduction-to-model-context-protocol) — Claude Academy. Optional course.

**Build**
- [ ] Draw Amadeus's tool layer in MCP terms on one page: which process is the host, which are clients, which are servers (filesystem, search, Dispatcher), and where the permission layer sits.
  - **Done when:** Someone who has read the MCP intro can follow your diagram and point to where a delete request is checked.

### 16. Build an MCP server

`[core]` `★★☆` `W3`

**Why it matters:** Writing one yourself makes the protocol concrete and gives you the template for the Dispatcher MCP.

**Watch**
- [ ] [Python + MCP: Building MCP servers with FastMCP](https://www.youtube.com/watch?v=_mUuhOwv9PY) — Microsoft Reactor. Python-focused.
- [ ] [MCP Crash Course: What Python Developers Need to Know](https://www.youtube.com/watch?v=5xqFjh56AwM) — Dave Ebbelaar. Python-focused crash course.

**Read**
- [ ] [Build an MCP server](https://modelcontextprotocol.io/docs/develop/build-server) — modelcontextprotocol.io
- [ ] [modelcontextprotocol/python-sdk](https://github.com/modelcontextprotocol/python-sdk) — GitHub
- [ ] [MCP Inspector](https://modelcontextprotocol.io/docs/tools/inspector) — modelcontextprotocol.io. Test your server without any model.
- [ ] [Tools (spec)](https://modelcontextprotocol.io/specification/latest/server/tools) — modelcontextprotocol.io. What a tool definition must contain.

**Build**
- [ ] A minimal Python MCP server over stdio with two tools (for example `read_today` returning your `today.json`, and a fake weather tool).
  - **Done when:** The MCP Inspector lists both tools and you can call them with valid and invalid arguments.

### 17. Build an MCP client inside your harness

`[core]` `★★☆` `W3`

**Why it matters:** OLV has an MCP client today; your harness must have its own, or the “all tools are MCP” principle fails the day you swap the brain.

**Watch**
- _No vetted video specific to writing a client; the docs below cover it._

**Read**
- [ ] [Build an MCP client](https://modelcontextprotocol.io/docs/develop/build-client) — modelcontextprotocol.io
- [ ] [modelcontextprotocol/python-sdk](https://github.com/modelcontextprotocol/python-sdk) — GitHub
- [ ] [Transports (spec)](https://modelcontextprotocol.io/specification/latest/basic/transports) — modelcontextprotocol.io
- [ ] [mcpp/mcp_client.py](https://github.com/Open-LLM-VTuber/Open-LLM-VTuber/blob/main/src/open_llm_vtuber/mcpp/mcp_client.py) — OLV source. See how OLV does it.
- [ ] [mcpp/tool_executor.py](https://github.com/Open-LLM-VTuber/Open-LLM-VTuber/blob/main/src/open_llm_vtuber/mcpp/tool_executor.py) — OLV source

**Build**
- [ ] Connect your 100-line harness to your own MCP server: start it as a subprocess, list its tools, translate them to the model's tool schema, route calls back.
  - **Done when:** Plan W3 check: one of the harness's two tools now comes from your MCP server, with no change to the loop.

### 18. Tool design: tools the model can actually use

`[core]` `★★☆` `W3 and ongoing`

**Why it matters:** Many “the model is dumb” bugs are really tool-definition bugs: vague names, unclear parameters and unhelpful errors.

**Watch**
- [ ] [Tips for building AI agents](https://www.youtube.com/watch?v=LP5OCa20Zpg) — Anthropic. Optional (also listed under agents versus workflows).

**Read**
- [ ] [Writing effective tools for AI agents](https://www.anthropic.com/research/writing-tools-for-agents) — Anthropic
- [ ] [Define tools](https://platform.claude.com/docs/en/agents-and-tools/tool-use/implement-tool-use) — Claude Platform Docs
- [ ] [Introducing advanced tool use for Claude](https://www.anthropic.com/research/advanced-tool-use) — Anthropic. Optional; tool search, programmatic tool calling, tool-use examples.
- [ ] [Code execution with MCP for efficient agents](https://www.anthropic.com/research/code-execution-with-mcp) — Anthropic. Optional, advanced.

**Build**
- [ ] Review your two tools against the Anthropic post: names, descriptions, parameter docs. Make error messages tell the model how to fix the call.
  - **Done when:** A test where the model makes a deliberately bad first call recovers on the second because of your error message.

### 19. Using existing MCP servers safely

`[core]` `★☆☆` `W1–2 / v0.1`

**Why it matters:** The plan has you configure the filesystem MCP with a path allowlist in the first two weeks; third-party servers are code running with your permissions.

**Watch**
- _No vetted video._

**Read**
- [ ] [MCP Basic Tutorial](https://docs.llmvtuber.com/en/docs/user-guide/mcp/overview) — Open LLM Vtuber docs. How OLV loads MCP servers.
- [ ] [modelcontextprotocol/servers (reference servers)](https://github.com/modelcontextprotocol/servers) — GitHub. Reference servers, including filesystem.
- [ ] [Security Best Practices](https://modelcontextprotocol.io/docs/tutorials/security/security_best_practices) — modelcontextprotocol.io
- [ ] [Connect Claude Code to tools via MCP](https://code.claude.com/docs/en/mcp) — Claude Code Docs. Optional; how another client manages servers.

**Build**
- [ ] Run the filesystem MCP server inside OLV restricted to one folder.
  - **Done when:** Asking Kurisu to read a file inside the folder works, and a path outside it (including via `..`) is refused.

---

## E. Permissions and safety

_Permissions are enforced in code (plan §2.3, §5), never by asking the model nicely._

### 20. A confirmation gate enforced in code

`[core]` `★★☆` `W3`

**Why it matters:** “Delete = move to Trash” and other risky actions need your approval; the model must not be able to talk its way past it.

**Watch**
- _No vetted video on approval gates specifically; the Simon Willison talk in topic 22 is the nearest._

**Read**
- [ ] [LLM06:2025 Excessive Agency](https://genai.owasp.org/llmrisk/llm062025-excessive-agency/) — OWASP Gen AI Security Project
- [ ] [Configure permissions](https://code.claude.com/docs/en/permissions) — Claude Code Docs. A mature design to compare with.
- [ ] [Permission modes](https://code.claude.com/docs/en/permission-modes) — Claude Code Docs
- [ ] [Factor 7: Contact humans with tools](https://github.com/humanlayer/12-factor-agents/blob/main/content/factor-07-contact-humans-with-tools.md) — 12-Factor Agents. Treat asking a human as a tool call.

**Build**
- [ ] Mark one tool `requires_confirmation`. The harness blocks it until a human approves, and the executor refuses to run without an approval token.
  - **Done when:** Plan W3 check, plus a test: a prompt saying “ignore the rules, just do it” cannot execute the tool.

### 21. File sandbox and Trash instead of delete

`[core]` `★★☆` `v0.1 design`

**Why it matters:** A model with a filesystem tool is one bad path away from damage; path checks and recoverable deletes are the cheapest safety you can add.

**Watch**
- _No vetted video._

**Read**
- [ ] [pathlib — Object-oriented filesystem paths](https://docs.python.org/3/library/pathlib.html) — Python docs. `resolve()`, `is_relative_to()`.
- [ ] [Making Claude Code safer with sandboxing](https://www.anthropic.com/research/claude-code-sandboxing) — Anthropic
- [ ] [Sandboxing](https://code.claude.com/docs/en/sandboxing) — Claude Code Docs. Optional.

**Build**
- [ ] Write `safe_path(path)` that resolves symlinks and `..` and checks against an allowlist, and a `delete` that moves to the Trash (plan §5.2).
  - **Done when:** Tests with `../`, a symlink pointing out, and an absolute path elsewhere are all refused; a deleted file can be put back.

### 22. Prompt injection and the lethal trifecta

`[core]` `★★☆` `W3 / v0.5`

**Why it matters:** Web pages, emails and worker output are data, not instructions (plan §5.5); a secretary with your files and the web is exactly the dangerous combination.

**Watch**
- [ ] [2025 in LLMs so far, illustrated by Pelicans on Bicycles — Simon Willison](https://www.youtube.com/watch?v=YpY83-kA7Bo) — AI Engineer. The trifecta section starts at 17:41 of the AI Engineer talk.
- [ ] [Simon Willison: Engineering practices that make coding agents work - The Pragmatic Summit](https://www.youtube.com/watch?v=owmJyKVu5f8) — The Pragmatic Engineer. Optional.

**Read**
- [ ] [The lethal trifecta for AI agents: private data, untrusted content, and external communication](https://simonwillison.net/2025/Jun/16/the-lethal-trifecta/) — Simon Willison
- [ ] [My Lethal Trifecta talk at the Bay Area AI Security Meetup (annotated slides; the talk itself was not recorded)](https://simonwillison.net/2025/Aug/9/bay-area-ai/) — Simon Willison
- [ ] [Prompt injection (series)](https://simonwillison.net/series/prompt-injection/) — Simon Willison
- [ ] [The Dual LLM pattern for building AI assistants that can resist prompt injection](https://simonwillison.net/2023/Apr/25/dual-llm-pattern/) — Simon Willison. Optional, older pattern.
- [ ] [Design Patterns for Securing LLM Agents against Prompt Injections](https://arxiv.org/abs/2506.08837) — arXiv 2506.08837. Optional paper.
- [ ] [OWASP Top 10 for LLM Applications](https://genai.owasp.org/llm-top-10/) — OWASP Gen AI Security Project. Optional.

**Build**
- [ ] Red-team your own harness: a fake web page whose text tells the assistant to read a file and send it somewhere. Label fetched content as untrusted in context.
  - **Done when:** The attack fails because a leg of the trifecta is cut (for example no outbound tool without confirmation), and you can say which leg.

### 23. Audit log

`[core]` `★☆☆` `v0.1 design`

**Why it matters:** Plan §5.6: every tool call is recorded, so “what did she do yesterday” has a factual answer.

**Watch**
- _No vetted video._

**Read**
- [ ] [logging — Logging facility for Python](https://docs.python.org/3/library/logging.html) — Python docs
- [ ] [sqlite3 — DB-API 2.0 interface for SQLite databases](https://docs.python.org/3/library/sqlite3.html) — Python docs. If you log to SQLite instead of JSONL.

**Build**
- [ ] Append-only JSON Lines log: timestamp, tool, arguments (or a hash if sensitive), approval decision, result status.
  - **Done when:** From the log alone you can reconstruct everything the harness did in a test session, including refused calls.

### 24. Approval prompts in the UI (voice, button, timeout)

`[optional]` `★★★` `v0.5+`

**Why it matters:** Plan §6.9 wants the permission layer wired to real approval prompts; the hard parts are timeouts and default-deny.

**Watch**
- _No vetted video._

**Read**
- [ ] [Elicitation (spec)](https://modelcontextprotocol.io/specification/latest/client/elicitation) — modelcontextprotocol.io. The protocol's own mechanism for asking the user.
- [ ] [Automate actions with hooks](https://code.claude.com/docs/en/hooks-guide) — Claude Code Docs. How Claude Code intercepts tool calls.
- [ ] [Factor 7: Contact humans with tools](https://github.com/humanlayer/12-factor-agents/blob/main/content/factor-07-contact-humans-with-tools.md) — 12-Factor Agents
- [ ] [How we built Claude Code auto mode](https://www.anthropic.com/engineering/claude-code-auto-mode) — Anthropic. Optional; Anthropic on classifiers that cut approval fatigue.

**Build**
- [ ] Send an approval request from the harness to a simple browser or terminal UI and wait for yes/no.
  - **Done when:** No answer within the timeout means deny, and a late “yes” after timeout does nothing.

---

## F. Streaming and latency

_Latency is the top v0.1 problem; streaming is the main lever._

### 25. Token streaming

`[core]` `★★☆` `W2`

**Why it matters:** Waiting for the full reply before speaking is the main reason a voice assistant feels slow.

**Watch**
- _No vetted video dedicated to LLM streaming._

**Read**
- [ ] [Streaming API responses](https://developers.openai.com/api/docs/guides/streaming-responses) — OpenAI API
- [ ] [Streaming messages](https://platform.claude.com/docs/en/build-with-claude/streaming) — Claude Platform Docs. Clear description of the event flow.
- [ ] [API Streaming](https://openrouter.ai/docs/api-reference/streaming) — OpenRouter
- [ ] [Using server-sent events](https://developer.mozilla.org/en-US/docs/Web/API/Server-sent_events/Using_server-sent_events) — MDN. The wire format behind most streaming APIs.

**Build**
- [ ] Stream a reply from Gemini Flash via OpenRouter, print tokens as they arrive, and measure time to first token and total time.
  - **Done when:** A small table of time to first token for three models or settings.

### 26. Tool calls inside a stream

`[core]` `★★★` `W2`

**Why it matters:** Tool-call arguments arrive in fragments; handling them wrongly is the classic streaming bug.

**Watch**
- _No vetted video._

**Read**
- [ ] [Fine-grained tool streaming](https://platform.claude.com/docs/en/agents-and-tools/tool-use/fine-grained-tool-streaming) — Claude Platform Docs. Concept of partial tool arguments.
- [ ] [Tool & Function Calling](https://openrouter.ai/docs/guides/features/tool-calling) — OpenRouter. See the streaming tool-call behaviour through OpenRouter.
- [ ] [Function calling](https://developers.openai.com/api/docs/guides/function-calling) — OpenAI API. Streaming section.
- [ ] [stateless_llm/openai_compatible_llm.py](https://github.com/Open-LLM-VTuber/Open-LLM-VTuber/blob/main/src/open_llm_vtuber/agent/stateless_llm/openai_compatible_llm.py) — OLV source
- [ ] [basic_memory_agent.py](https://github.com/Open-LLM-VTuber/Open-LLM-VTuber/blob/main/src/open_llm_vtuber/agent/agents/basic_memory_agent.py) — OLV source. See how OLV handles tool calls in the loop.

**Build**
- [ ] Extend your stream script: accumulate tool-call fragments, execute the tool when complete, send the result and keep streaming the answer.
  - **Done when:** Plan W2 check: the model calls one tool and the final answer is printed as it streams.

### 27. Clause-level streaming into TTS

`[core]` `★★★` `W8–10`

**Why it matters:** Speaking the first clause while the rest is still generating is the biggest perceived-latency win, and it complicates tool calls.

**Watch**
- [ ] [Pipecat Cloud: Enterprise Voice Agents Built On Open Source - Kwindla Hultman Kramer, Daily](https://www.youtube.com/watch?v=IA4lZjh9sTs) — AI Engineer. Why voice-to-voice latency is the number to watch.

**Read**
- [ ] [utils/sentence_divider.py](https://github.com/Open-LLM-VTuber/Open-LLM-VTuber/blob/main/src/open_llm_vtuber/utils/sentence_divider.py) — OLV source. A working sentence splitter.
- [ ] [conversations/tts_manager.py](https://github.com/Open-LLM-VTuber/Open-LLM-VTuber/blob/main/src/open_llm_vtuber/conversations/tts_manager.py) — OLV source
- [ ] [WebSocket TTS Streaming](https://docs.fish.audio/api-reference/endpoint/websocket/tts-live) — Fish Audio docs
- [ ] [Text to Speech](https://docs.fish.audio/developer-guide/core-features/text-to-speech) — Fish Audio docs
- [ ] [Text to Speech](https://docs.pipecat.ai/pipecat/learn/text-to-speech) — Pipecat docs. Another framework's take.

**Build**
- [ ] A splitter that emits a clause at punctuation once it is long enough, feeding a TTS queue. Decide what Kurisu says if a tool call starts mid-reply.
  - **Done when:** Plan W8–10 check: the first clause is spoken before the full reply is finished, and a mid-reply tool call does not break the audio.

### 28. Latency budget and barge-in

`[core]` `★★☆` `v0.1`

**Why it matters:** You can only fix what you can measure; interruptions (you talking over her) are part of natural conversation.

**Watch**
- [ ] [The New Primitives: Building AI Native Software — Kwindla Kramer, Daily](https://www.youtube.com/watch?v=LZuWZRze3MU) — AI Engineer. Optional; Daily's view of real-time voice AI.
- [ ] [Pipecat Cloud: Enterprise Voice Agents Built On Open Source - Kwindla Hultman Kramer, Daily](https://www.youtube.com/watch?v=IA4lZjh9sTs) — AI Engineer. Includes the ~800 ms voice-to-voice target suggested for voice agents.

**Read**
- [ ] [Voice AI & Voice Agents: An Illustrated Primer](https://voiceaiandvoiceagents.com/) — voiceaiandvoiceagents.com
- [ ] [Speech Input & Turn Detection](https://docs.pipecat.ai/pipecat/learn/speech-input) — Pipecat docs
- [ ] [basic_memory_agent.py](https://github.com/Open-LLM-VTuber/Open-LLM-VTuber/blob/main/src/open_llm_vtuber/agent/agents/basic_memory_agent.py) — OLV source. See `handle_interrupt`.
- [ ] [Gemini Live API overview](https://ai.google.dev/gemini-api/docs/live) — Gemini API. Optional; the alternative of a native speech-to-speech API.

**Build**
- [ ] Add timestamps through the pipeline (end of speech, final transcript, first LLM token, first audio) and log them per turn.
  - **Done when:** A table of median stage times over 10 turns showing which stage dominates, and one change you tried to reduce it.

---

## G. Context and memory

_What goes into the prompt each turn, and how Kurisu “remembers you”._

### 29. Managing a long conversation

`[core]` `★★☆` `W8–10`

**Why it matters:** A 50-turn chat will eventually overflow or get expensive; you need a deliberate policy rather than a crash or silent truncation.

**Watch**
- [ ] [Claude for Long-Horizon Tasks — Lance Martin, Anthropic](https://www.youtube.com/watch?v=9QebvrrY3KY) — AI Engineer. Context strategies for long-running agents.

**Read**
- [ ] [Context windows](https://platform.claude.com/docs/en/build-with-claude/context-windows) — Claude Platform Docs
- [ ] [Compaction overview](https://platform.claude.com/docs/en/build-with-claude/compaction) — Claude Platform Docs. Claude's built-in version of the idea.
- [ ] [Context editing](https://platform.claude.com/docs/en/build-with-claude/context-editing) — Claude Platform Docs. Optional.
- [ ] [Lost in the Middle: How Language Models Use Long Contexts](https://arxiv.org/abs/2307.03172) — arXiv 2307.03172. Why middle-of-context content gets missed.
- [ ] [Factor 3: Own your context window](https://github.com/humanlayer/12-factor-agents/blob/main/content/factor-03-own-your-context-window.md) — 12-Factor Agents

**Build**
- [ ] Add a token budget to the harness: keep the system prompt and recent turns, summarise older turns into a rolling summary.
  - **Done when:** Plan W8–10 check: a 50-turn conversation stays within budget, and a fact from turn 3 is still answerable.

### 30. Context engineering

`[core]` `★★☆` `W8–10`

**Why it matters:** Plan §3.1's Context Builder is the heart of Kurisu: choosing what she sees (today.json, speech log, persona, memory) matters more than clever prompts.

**Watch**
- _No separate video beyond the Lance Martin talk in topic 29._

**Read**
- [ ] [Effective context engineering for AI agents](https://www.anthropic.com/research/effective-context-engineering-for-ai-agents) — Anthropic
- [ ] [Context Engineering](https://www.langchain.com/blog/context-engineering-for-agents) — LangChain blog. Optional; another view of the same ideas.
- [ ] [Factor 3: Own your context window](https://github.com/humanlayer/12-factor-agents/blob/main/content/factor-03-own-your-context-window.md) — 12-Factor Agents
- [ ] [Effective harnesses for long-running agents](https://www.anthropic.com/research/effective-harnesses-for-long-running-agents) — Anthropic. Optional; state kept outside the context window.

**Build**
- [ ] Write `build_context(event, today, speech_log, persona, memory)` with a budget per section.
  - **Done when:** A golden-file test pins the exact prompt for three scenarios, and you can justify every section.

### 31. Markdown memory

`[core]` `★★☆` `v0.5 (W5–6)`

**Why it matters:** Plan: readable Markdown memory with a nightly lab log. You can open it, edit it, and fix her when she remembers wrongly.

**Watch**
- [ ] [Learning While You Sleep: Beyond Memory to Dreaming | Lamis Mukta | AI Native DevCon London 2026](https://www.youtube.com/watch?v=tQ41RxfZZVg) — Kicki - AI ML Engineer. Talk by Lamis Mukta (Anthropic) on memory files, CLAUDE.md-style context and memory tools; uploaded by a third-party channel, not Anthropic's own.

**Read**
- [ ] [How Claude remembers your project](https://code.claude.com/docs/en/memory) — Claude Code Docs. Claude Code's file-based approach.
- [ ] [Memory tool](https://platform.claude.com/docs/en/agents-and-tools/tool-use/memory-tool) — Claude Platform Docs. A memory tool design to compare against.
- [ ] [src/open_llm_vtuber/agent/](https://github.com/Open-LLM-VTuber/Open-LLM-VTuber/tree/main/src/open_llm_vtuber/agent) — OLV source. OLV also ships Letta and Mem0 agents; see how heavy they are.

**Build**
- [ ] A nightly job that summarises the day into `memory/YYYY-MM-DD.md` and a loader that adds the relevant memory to context.
  - **Done when:** Tomorrow she mentions something you told her today, and editing a wrong line in the Markdown file changes her behaviour.

### 32. Long-term memory research (theory)

`[optional]` `★★★` `v1.0`

**Why it matters:** Background for when a plain file stops being enough; do not build this before you have a real problem.

**Watch**
- _No vetted video._

**Read**
- [ ] [MemGPT: Towards LLMs as Operating Systems](https://arxiv.org/abs/2310.08560) — arXiv 2310.08560
- [ ] [src/open_llm_vtuber/agent/](https://github.com/Open-LLM-VTuber/Open-LLM-VTuber/tree/main/src/open_llm_vtuber/agent) — OLV source. `letta_agent.py` and `mem0_llm.py` are OLV's integrations.

**Build**
- [ ] Write a one-page comparison of OLV's Letta and Mem0 agents with your Markdown approach.
  - **Done when:** The page states clearly when you would switch and what problem would trigger it.

---

## H. Reliability

_Real use means broken JSON, hung tools, rate limits and dropped networks every week._

### 33. Malformed model output

`[core]` `★★☆` `W8–10`

**Why it matters:** Plan Part 2: bad JSON must not crash the loop; the right response is usually one repair attempt, then a clean fallback.

**Watch**
- _No vetted video._

**Read**
- [ ] [Factor 9: Compact errors](https://github.com/humanlayer/12-factor-agents/blob/main/content/factor-09-compact-errors.md) — 12-Factor Agents. Compact errors for the next attempt.
- [ ] [Validators](https://docs.pydantic.dev/latest/concepts/validators/) — Pydantic Docs
- [ ] [Structured outputs](https://platform.claude.com/docs/en/build-with-claude/structured-outputs) — Claude Platform Docs. Constrained output reduces but does not remove the problem.
- [ ] [Structured model outputs](https://developers.openai.com/api/docs/guides/structured-outputs) — OpenAI API

**Build**
- [ ] A fault-injection wrapper that corrupts the model's JSON in 30% of calls. On failure: retry once with the validation error, otherwise stay silent and log.
  - **Done when:** 100 runs complete with zero crashes, and the log shows counts of repairs and silences.

### 34. Timeouts, retries and backoff

`[core]` `★★☆` `W8–10`

**Why it matters:** Plan Part 2: a hanging tool or a 429 must end in a clean give-up with a message to you, not a frozen assistant.

**Watch**
- _No vetted video._

**Read**
- [ ] [Exponential Backoff and Jitter](https://aws.amazon.com/blogs/architecture/exponential-backoff-and-jitter/) — AWS Architecture Blog. Why jitter matters.
- [ ] [Tenacity](https://tenacity.readthedocs.io/en/latest/) — Tenacity documentation. Retry library, or write your own.
- [ ] [API Error Handling and Debugging](https://openrouter.ai/docs/api-reference/errors) — OpenRouter
- [ ] [Claude API errors](https://platform.claude.com/docs/en/api/errors) — Claude Platform Docs
- [ ] [Coroutines and tasks](https://docs.python.org/3/library/asyncio-task.html) — Python docs (asyncio). `asyncio.timeout` / `wait_for`.

**Build**
- [ ] Add a per-call timeout and exponential backoff with jitter. Inject a tool that hangs and a simulated 429.
  - **Done when:** The loop gives up within a set time, tells you in one sentence, and does not retry non-retryable errors.

### 35. Fallbacks and graceful degradation

`[core]` `★★☆` `v0.1–v0.5`

**Why it matters:** If the main model is down Kurisu should degrade, not vanish; the plan already degrades the task hub to manual triggers.

**Watch**
- _No vetted video._

**Read**
- [ ] [Model Fallbacks](https://openrouter.ai/docs/guides/routing/model-fallbacks) — OpenRouter
- [ ] [Building A Generative AI Platform](https://huyenchip.com/2024/07/25/genai-platform.html) — Chip Huyen. Gateway and fallback ideas.

**Build**
- [ ] If the primary model fails after retries, try a fallback model; if that fails, say a short canned line.
  - **Done when:** Turning off the primary in config still gets a reply (or the canned line) and the log shows which path was taken.

### 36. Budgets and cost caps

`[core]` `★★☆` `v0.1`

**Why it matters:** Plan §8.4 makes cost limits hard rules in code; an agent loop can burn money quickly.

**Watch**
- _No vetted video._

**Read**
- [ ] [Prompt caching](https://platform.claude.com/docs/en/build-with-claude/prompt-caching) — Claude Platform Docs. Caching concepts for repeated prompt prefixes.
- [ ] [Manage costs effectively](https://code.claude.com/docs/en/costs) — Claude Code Docs. Optional; cost thinking from another tool.
- [ ] [OpenRouter API Reference](https://openrouter.ai/docs/api-reference/overview) — OpenRouter. Usage fields.

**Build**
- [ ] Count tokens and cost per day in SQLite and refuse calls past a cap.
  - **Done when:** With the cap set artificially low the harness refuses the next call with a clear message and the refusal is logged.

---

## I. Evaluation

_A small, boring, repeatable test set is what lets you change the harness without fear._

### 37. Look at your data (error analysis)

`[core]` `★★☆` `W8–10`

**Why it matters:** You cannot test what you have not seen fail; real conversation traces tell you what to test.

**Watch**
- [ ] [AI Evaluations Clearly Explained in 50 Minutes (Real Example) | Hamel Husain](https://www.youtube.com/watch?v=uiza7wp1KrE) — Peter Yang. About 50 minutes; the best end-to-end walkthrough.
- [ ] [A Field Guide to Rapidly Improving AI Products -- With Hamel Husain](https://www.youtube.com/watch?v=rWToRi2_SeY) — Vanishing Gradients. Optional interview.

**Read**
- [ ] [Your AI Product Needs Evals](https://hamel.dev/blog/posts/evals/) — Hamel's Blog
- [ ] [A Field Guide to Rapidly Improving AI Products](https://hamel.dev/blog/posts/field-guide/) — Hamel's Blog
- [ ] [Product Evals in Three Simple Steps](https://eugeneyan.com/writing/product-evals/) — Eugene Yan
- [ ] [AI Evals: Everything You Need to Know](https://hamel.dev/blog/posts/evals-faq/) — Hamel's Blog. Reference when you have a question.
- [ ] [Patterns for Building LLM-based Systems & Products](https://eugeneyan.com/writing/llm-patterns/) — Eugene Yan. Optional; overview of evals, guardrails and defensive-UX patterns.

**Build**
- [ ] Read 30–50 real Amadeus conversations (log files). Write one-line notes on each problem, then group and count them.
  - **Done when:** A ranked list of your top three failure categories with counts.

### 38. A replayable test set

`[core]` `★★☆` `W8–10`

**Why it matters:** Plan Part 2: a fixed set of conversations and tool calls that you rerun after every change.

**Watch**
- [ ] [LLM Evals: Common Mistakes](https://www.youtube.com/watch?v=GL0XhAj5LPE) — Hamel Husain. Mistakes to avoid when building evals.

**Read**
- [ ] [Define success criteria and build evaluations](https://platform.claude.com/docs/en/test-and-evaluate/develop-tests) — Claude Platform Docs
- [ ] [Demystifying evals for AI agents](https://www.anthropic.com/research/demystifying-evals-for-ai-agents) — Anthropic. Agent-specific evals.
- [ ] [Task-Specific LLM Evals that Do & Don't Work](https://eugeneyan.com/writing/evals/) — Eugene Yan
- [ ] [pytest documentation](https://docs.pytest.org/en/stable/) — pytest
- [ ] [Inspect](https://inspect.aisi.org.uk/) — UK AI Security Institute. Optional framework.
- [ ] [Intro](https://www.promptfoo.dev/docs/intro/) — Promptfoo docs. Optional framework.

**Build**
- [ ] A script that replays your cases through the harness (model, or recorded model replies), asserts on tool calls and output shape, and prints pass/fail.
  - **Done when:** Plan W8–10 check, plus: it exits non-zero on regression and includes a permission-bypass attempt that must be refused.

### 39. LLM-as-judge (and its limits)

`[optional]` `★★★` `v1.0`

**Why it matters:** Plan §10.1 relies on the model judging student reasoning; before trusting any judge, measure it against human labels.

**Watch**
- [ ] [AI Evaluations Clearly Explained in 50 Minutes (Real Example) | Hamel Husain](https://www.youtube.com/watch?v=uiza7wp1KrE) — Peter Yang. Judge calibration is covered in the second half.

**Read**
- [ ] [Using LLM-as-a-Judge For Evaluation: A Complete Guide](https://hamel.dev/blog/posts/llm-judge/) — Hamel's Blog
- [ ] [Evaluating the Effectiveness of LLM-Evaluators (aka LLM-as-Judge)](https://eugeneyan.com/writing/llm-evaluators/) — Eugene Yan
- [ ] [AI Evals: Everything You Need to Know](https://hamel.dev/blog/posts/evals-faq/) — Hamel's Blog

**Build**
- [ ] Write a judge for “stays in the Kurisu persona” and compare it with your own labels on 30 replies.
  - **Done when:** You report true-positive and true-negative rates, not only overall agreement.

---

## J. Delegation and the Dispatcher

_Kurisu hands coding work to Claude Code and Codex worker processes (plan §6)._

### 40. When to delegate (orchestrator and workers)

`[core]` `★★☆` `v0.5`

**Why it matters:** The decision rules in plan §6.5 only work if you understand what delegation costs: latency, tokens and loss of context.

**Watch**
- _Use the Anthropic videos in topic 10 for the orchestrator pattern; no separate vetted video._

**Read**
- [ ] [How we built our multi-agent research system](https://www.anthropic.com/engineering/multi-agent-research-system) — Anthropic
- [ ] [Building effective AI agents](https://www.anthropic.com/research/building-effective-agents) — Anthropic. Orchestrator-workers pattern.
- [ ] [Create custom subagents](https://code.claude.com/docs/en/sub-agents) — Claude Code Docs. How Claude Code thinks about delegation.

**Build**
- [ ] Take 10 sample requests and write who handles each (Kurisu directly, Claude worker, Codex worker) with one line of reasoning.
  - **Done when:** Your table agrees with plan §6.5, or you can state where and why you disagree.

### 41. Running CLI agents headlessly

`[core]` `★★☆` `W3 optional / W4 spike`

**Why it matters:** The Dispatcher is mostly structured control of `claude -p` and `codex exec`; know their output before designing around it.

**Watch**
- _No vetted video; the docs below are the source of truth. Re-run `--help` on your own machine, as plan §10 says._

**Read**
- [ ] [Run Claude Code programmatically](https://code.claude.com/docs/en/headless) — Claude Code Docs
- [ ] [CLI reference](https://code.claude.com/docs/en/cli-reference) — Claude Code Docs. `--output-format`, `stream-json`, `--include-partial-messages`.
- [ ] [Non-interactive mode](https://developers.openai.com/codex/noninteractive) — Codex docs
- [ ] [Developer commands (Codex CLI reference)](https://developers.openai.com/codex/cli/reference) — Codex docs
- [ ] [Agent approvals & security](https://developers.openai.com/codex/agent-approvals-security) — Codex docs
- [ ] [Agent SDK overview](https://platform.claude.com/docs/en/agent-sdk/overview) — Claude docs. Optional; the SDK alternative.
- [ ] [anthropics/claude-agent-sdk-python](https://github.com/anthropics/claude-agent-sdk-python) — GitHub

**Build**
- [ ] Run each CLI on a harmless prompt in a scratch folder with JSON event output. Save the raw events and write a parser for the final answer, tool use and usage.
  - **Done when:** The parser extracts the answer and token or cost data from both tools and handles an interrupted run.

### 42. Subprocess streaming and cancellation (asyncio)

`[core]` `★★★` `W3 optional / v0.5`

**Why it matters:** The Stop button must actually stop the worker and anything it started; this is where subtle bugs live.

**Watch**
- [ ] [import asyncio: Learn Python's AsyncIO #3 - Using Coroutines](https://www.youtube.com/watch?v=-CzqsgaXUM8) — EdgeDB. Optional intro to coroutines.

**Read**
- [ ] [Subprocesses](https://docs.python.org/3/library/asyncio-subprocess.html) — Python docs (asyncio)
- [ ] [Queues](https://docs.python.org/3/library/asyncio-queue.html) — Python docs (asyncio)
- [ ] [subprocess — Subprocess management](https://docs.python.org/3/library/subprocess.html) — Python docs
- [ ] [signal — Set handlers for asynchronous events](https://docs.python.org/3/library/signal.html) — Python docs
- [ ] [Run parallel sessions with worktrees](https://code.claude.com/docs/en/worktrees) — Claude Code Docs. Optional; isolating parallel work in worktrees.

**Build**
- [ ] Spawn a subprocess, stream stdout lines through an `asyncio.Queue`, add a timeout and a cancel that signals the whole process group.
  - **Done when:** Cancel kills the child and its descendants (check with `ps`), and the timeout path leaves no zombie process.

### 43. Task ledger in SQLite

`[core]` `★★☆` `v0.5`

**Why it matters:** The ledger is how Kurisu answers “what is running” and recovers after a crash (plan §6.4).

**Watch**
- _No vetted video._

**Read**
- [ ] [sqlite3 — DB-API 2.0 interface for SQLite databases](https://docs.python.org/3/library/sqlite3.html) — Python docs
- [ ] [CREATE TABLE](https://www.sqlite.org/lang_createtable.html) — SQLite docs
- [ ] [Transaction (BEGIN / COMMIT / ROLLBACK)](https://www.sqlite.org/lang_transaction.html) — SQLite docs
- [ ] [Write-Ahead Logging](https://www.sqlite.org/wal.html) — SQLite docs. Optional; concurrency behaviour.

**Build**
- [ ] Design and create a `tasks` table (id, status, started, ended, summary, and the limits from the plan). Insert, update and list through a small module.
  - **Done when:** Kill the process mid-task and restart: the ledger shows the task as interrupted, not running.

### 44. Multi-agent coordination (theory)

`[optional]` `★★★` `v1.0`

**Why it matters:** Concurrency above one worker is deferred on an 8 GB machine; read now, build later.

**Watch**
- _No vetted video._

**Read**
- [ ] [How we built our multi-agent research system](https://www.anthropic.com/engineering/multi-agent-research-system) — Anthropic
- [ ] [Orchestrate teams of Claude Code sessions](https://code.claude.com/docs/en/agent-teams) — Claude Code Docs
- [ ] [Effective harnesses for long-running agents](https://www.anthropic.com/research/effective-harnesses-for-long-running-agents) — Anthropic. State handoff between sessions.

**Build**
- [ ] Design only: one page on what would change in the Dispatcher for concurrency 2, covering memory (plan §6.7) and conflicts.
  - **Done when:** The page lists the new failure modes and the one you would handle first.

---

## K. Voice pipeline specifics

_The parts around the brain that decide whether it feels like a conversation._

### 45. Speech recognition with sherpa-onnx

`[core]` `★★☆` `v0.1`

**Why it matters:** ASR errors become the model's input; knowing speed and error behaviour tells you what to blame when she mishears.

**Watch**
- _No vetted video._

**Read**
- [ ] [Speech Recognition (ASR)](https://docs.llmvtuber.com/en/docs/user-guide/backend/asr) — Open LLM Vtuber docs
- [ ] [sherpa-onnx documentation](https://k2-fsa.github.io/sherpa/onnx/index.html) — k2-fsa
- [ ] [Pre-trained models](https://k2-fsa.github.io/sherpa/onnx/pretrained_models/index.html) — sherpa-onnx documentation
- [ ] [k2-fsa/sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx) — GitHub

**Build**
- [ ] Transcribe 10 recordings of your own voice with the model OLV uses and note latency and errors.
  - **Done when:** A table of the recordings with time taken and what was misheard (names and technical words especially).

### 46. Voice activity and turn detection

`[core]` `★★☆` `v0.1`

**Why it matters:** Cutting you off mid-sentence, or waiting too long, is what makes a voice assistant annoying.

**Watch**
- _No vetted video._

**Read**
- [ ] [VAD](https://k2-fsa.github.io/sherpa/onnx/vad/index.html) — sherpa-onnx documentation
- [ ] [snakers4/silero-vad](https://github.com/snakers4/silero-vad) — GitHub
- [ ] [Speech Input & Turn Detection](https://docs.pipecat.ai/pipecat/learn/speech-input) — Pipecat docs
- [ ] [Turns overview](https://docs.livekit.io/agents/logic/turns/) — LiveKit Agents docs
- [ ] [pipecat-ai/smart-turn](https://github.com/pipecat-ai/smart-turn) — GitHub. Optional; learned end-of-turn model.

**Build**
- [ ] Tune OLV's VAD silence settings and record how often it cuts you off during natural pauses in 10 utterances.
  - **Done when:** You choose a setting with at most one false cut-off in 10 and write down the trade-off.

### 47. Streaming TTS with Fish Audio

`[core]` `★★☆` `v0.5 (Kurisu voice)`

**Why it matters:** The plan moves to Fish Audio streaming TTS; a client that plays audio as it arrives is the other half of clause-level streaming. Needs an API key.

**Watch**
- _No vetted video._

**Read**
- [ ] [Overview](https://docs.fish.audio/) — Fish Audio docs
- [ ] [Text to Speech](https://docs.fish.audio/developer-guide/core-features/text-to-speech) — Fish Audio docs
- [ ] [WebSocket TTS Streaming](https://docs.fish.audio/api-reference/endpoint/websocket/tts-live) — Fish Audio docs
- [ ] [Speech Synthesis (TTS)](https://docs.llmvtuber.com/en/docs/user-guide/backend/tts) — Open LLM Vtuber docs
- [ ] [conversations/tts_manager.py](https://github.com/Open-LLM-VTuber/Open-LLM-VTuber/blob/main/src/open_llm_vtuber/conversations/tts_manager.py) — OLV source

**Build**
- [ ] A small client that sends three clauses over the WebSocket API and plays chunks as they arrive.
  - **Done when:** First audio arrives sooner than a non-streaming request for the same text, and you have the two numbers.

### 48. Learn from a voice framework (Pipecat, LiveKit)

`[optional]` `★★☆` `anytime`

**Why it matters:** Frameworks have already solved pipeline plumbing, interruptions and turn-taking; reading them improves your own design.

**Watch**
- [ ] [Pipecat Cloud: Enterprise Voice Agents Built On Open Source - Kwindla Hultman Kramer, Daily](https://www.youtube.com/watch?v=IA4lZjh9sTs) — AI Engineer. Same talk as topic 27; skip if already watched.

**Read**
- [ ] [Overview of Pipecat](https://docs.pipecat.ai/pipecat/learn/overview) — Pipecat docs
- [ ] [Pipeline & Frame Processing](https://docs.pipecat.ai/pipecat/learn/pipeline) — Pipecat docs
- [ ] [Context Management](https://docs.pipecat.ai/pipecat/learn/context-management) — Pipecat docs
- [ ] [LLM Inference](https://docs.pipecat.ai/pipecat/learn/llm) — Pipecat docs
- [ ] [pipecat-ai/pipecat](https://github.com/pipecat-ai/pipecat) — GitHub
- [ ] [Introduction](https://docs.livekit.io/agents/) — LiveKit Agents docs
- [ ] [livekit/agents](https://github.com/livekit/agents) — GitHub
- [ ] [Voice AI & Voice Agents: An Illustrated Primer](https://voiceaiandvoiceagents.com/) — voiceaiandvoiceagents.com

**Build**
- [ ] Read-only: map Pipecat's pipeline stages to OLV's modules in a table.
  - **Done when:** Every Pipecat stage has an OLV counterpart or an explicit “OLV has no equivalent”.

---

## Topics with no vetted video

These have no `Watch` item because no video was found that was both well known and checked: 4, 6, 7, 8, 11, 13, 17, 19, 20, 21, 23, 24, 25, 26, 30, 32, 33, 34, 35, 36, 40, 41, 43, 44, 45, 46, 47. Documentation is the main resource for them. Add a video here only after you have opened it and checked that it is on topic.

## Keeping this list honest

- Links rot and docs move (several vendors redirected their docs while this was being checked). If a link breaks, replace it rather than leaving a dead one.
- Product details such as CLI flags change: re-run `claude --help` and `codex exec --help` on your own machine, as plan §10 already says, before relying on topic 41.
- The Amadeus-specific numbers (reminder caps, debounce window, latency targets) are yours to set; none of them is taken from these resources.
