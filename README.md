# Amadeus

Anagno is a macOS study assistant. The Python core runs the dialogue loop, tools, voice, and event pipeline. The companion UI is served by the local hub at `/ui/`.

See `docs/amadeus-plan-v3.md` for the full plan.

## v0.1 scope (plan section 10.1)

- In this repo: calendar polling every minute, timers and user speech as event sources, event debounce, the Gatekeeper (DND, Focus mode, quiet hours, daily cap, minimum interval), `today.json` plus an append-only speech log, the Context Builder, strict JSON validation and a pluggable LLM (Gemini, Anthropic, OpenAI or OpenRouter).
- Design only, not implemented in v0.1: the Trash-aware file tool and the task-ledger table structure.
- Later versions: v0.5 adds a life secretary and a minimal task hub; v1.0 adds thinking diagnosis.

## Architecture (plan section 3.1)

```
 Event sources                 Debounce            Gatekeeper (hard rules)          Context Builder
 calendar poller (1/min) ─┐   merge events in     DND / Focus / quiet hours       today.json + speech log
 timers                  ─┼─► a 45 s window, ──►  daily cap / min interval   ──►  + persona + few-shots
 user speech (immediate) ─┘   max wait 120 s      blocked => log "blocked"        + event batch
                                                                                        │
                                                                                        ▼
 Output sink  ◄── pass ── Validate {"should_speak": bool, "message": str}  ◄──  LLM (active provider)
 (core voice or console;   schema, 1-3 sentences, emotion tags              error => silent, log llm_error
  list in tests)        fail => silent, log validation_failed (no retry)
```

```mermaid
flowchart LR
  E[Event sources<br/>calendar / timers / user speech] --> D[Debounce]
  D --> G{Gatekeeper}
  G -- blocked --> L[(Speech log)]
  G -- allowed --> C[Context Builder]
  C --> M[LLM]
  M -- error --> L
  M --> V{Validate JSON}
  V -- fail --> L
  V -- should_speak=false --> L
  V -- speak --> S[Output sink<br/>Core voice]
  S --> L
```

Key behaviours:

- **User speech** is flushed immediately instead of waiting for the debounce window, and any pending proactive events are folded into the same batch. It bypasses DND, Focus and quiet hours (it is a reply, not a reminder) and does not count toward the daily cap. Both behaviours can be changed in `config/amadeus.yaml`.
- **Counts come from the speech log**, so a restart still knows that she has already reminded you twice today. The day boundary uses the configured timezone (default `Europe/London`, DST-aware).
- **No retries.** An LLM error or invalid output means silence plus a log line. Each LLM call (provider, model, tokens) is appended to an audit JSONL file.

## Repository layout

```
core/                 Python package (installed as `amadeus`)
  clock.py            injectable Clock (SystemClock / FakeClock)
  events.py           Event, CalendarPoller + StubCalendar, TimerSource, UserSpeechSource
  debounce.py         Debouncer (+ optional asyncio runner)
  gatekeeper.py       hard rules -> Decision(allowed, reasons)
  speech_log.py       append-only JSONL per local day
  context.py          today.json schema + Context Builder -> chat messages
  validation.py       JSON/schema/sentence/emotion-tag validation
  pipeline.py         one batch end to end; OutputSink, ConsoleSink, ListSink
  app.py              wiring + Runtime tick loop
  persona.py          persona loading + standalone prompt rendering
  config.py           config/amadeus.yaml models
  cli.py              `amadeus run | simulate | check-config | render-persona`
  mac_sources.py      macOS activity sources: front app / window title, idle time
  dialogue/           dialogue loop, context and tools
  voice/              speech recognition, synthesis and streaming
  llm/                base protocol, FakeLLM, factory, usage audit, providers/
config/               amadeus.yaml, llm.yaml, today.example.json
persona/kurisu/       system_prompt.md, few_shots.yaml, persona.yaml, persona_prompt.txt
examples/             events-demo.json (simulation scenario)
tests/                pytest suite (deterministic, no network)
docs/                 plan, proposals, setup guides
  design/             design-only specs: Trash-aware file tool, task-ledger schema
data/                 runtime only (today.json, logs, audit); ignored by git
```

## Development quickstart

Requires [uv](https://docs.astral.sh/uv/) and Python 3.11 or newer.

```bash
uv sync                      # runtime deps + dev group (pytest, pytest-cov)
uv run pytest -q --cov=core  # full test suite, no network or API keys needed
uv run amadeus check-config  # validate config, persona and LLM settings
uv run amadeus simulate --events examples/events-demo.json   # dry run with FakeLLM
uv run amadeus render-persona --persona-dir persona/kurisu   # regenerate persona_prompt.txt
uv run amadeus run --console --llm fake                      # live loop with console output and a fake model
```

`python -m core ...` works as well as the `amadeus` script.

To use a real model:

1. Install its SDK with `uv sync --extra gemini`, `--extra anthropic` or `--extra openai`. The `openai` extra also covers OpenRouter.
2. The default is OpenRouter with `google/gemini-3.8-flash`; the other providers' model ids are placeholders to pin in `config/llm.yaml`.
3. Export the key variable named there, for example `GEMINI_API_KEY`.
4. Run `uv run amadeus simulate --events examples/events-demo.json --llm configured`.

Switching provider is the single `active:` line in `config/llm.yaml`. Keys are read only from environment variables and are never written to logs.

For daily use, copy `config/today.example.json` to `data/today.json` and edit it.

## macOS companion

The app loads the core UI and receives native window, call, and lock events from the hub. See [the macOS shell](macapp/README.md). Configure speech with `voice.asr` and `voice.tts` in `config/amadeus.yaml`. Offline recognition uses a SenseVoice model directory containing `model.int8.onnx` and `tokens.txt`. Set `voice.asr.model_dir` to its location and install `sherpa-onnx` and `numpy` in the core environment or the interpreter named by `voice.asr.python`.

## Licensing

- **Code:** license to be decided. There is no LICENSE file yet, so until one is added no license is granted.
- **Live2D models and character assets are not in this repository** and never will be. Download them yourself, subject to their own licenses. For example, the RealAmadeus model is CC BY-NC 4.0 (non-commercial, attribution required). Models extracted from the game belong to MAGES and are for personal use only. Neither may go into a public or commercial version.
- The persona prompt and few-shot lines in `persona/` are original writing inspired by the character. They do not reproduce game script.
