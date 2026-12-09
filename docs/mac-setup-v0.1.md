# Amadeus v0.1: macOS setup (Open-LLM-VTuber, Kurisu persona, Live2D)

Target machine: Apple Silicon MacBook with 8 GB RAM. Everything heavy runs in the cloud (LLM) or is small and local (SenseVoice ASR, int8). No local LLM.

Order (plan v3, section 10.2): **(A) run Open-LLM-VTuber (OLV) as-is -> (B) switch to the Kurisu persona -> (C) swap the Live2D model, after a license check.** Do not skip ahead: if step A does not work, nothing later will.

Verified on 2026-12-01 against the OLV docs (https://docs.llmvtuber.com/en/docs/quick-start, `.../user-guide/live2d`, `.../user-guide/frontend/mode`, `.../user-guide/backend/asr`, `.../faq`) and the OLV source on `main` (latest release `v1.2.1`, `conf_version: v1.2.1`). Items marked **[unverified]** have not been run on a real Mac yet.

---

## A. Run OLV as-is

### A1. Command-line tools

Open Terminal (zsh is the default shell).

```sh
# Xcode command line tools (git, compilers). Skip if already installed.
xcode-select --install

# Homebrew (official installer, https://brew.sh). Follow the "Next steps" it prints
# to add brew to your PATH, then open a new Terminal window.
/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"

# git, ffmpeg (required by OLV; without it you get missing-audio errors), uv
brew install git ffmpeg uv

# Check
git --version
ffmpeg -version | head -1
uv --version
```

OLV needs Python `>=3.10,<3.13` (from its `pyproject.toml`). `uv` downloads a suitable Python by itself, so you do not need to install Python separately.

### A2. Get the code

The path must contain **only English characters** (OLV docs warning), e.g. `~/dev`.

```sh
mkdir -p ~/dev && cd ~/dev
git clone https://github.com/Open-LLM-VTuber/Open-LLM-VTuber --recursive
cd Open-LLM-VTuber
```

`--recursive` is required: the web frontend is a git submodule. Without it the page shows `Detail: Not found`. Do not use GitHub's "Download ZIP".

### A3. Install dependencies

```sh
uv sync            # creates .venv in the project folder
```

Do not configure a Chinese PyPI mirror unless you are in mainland China (OLV docs).

### A4. Create `conf.yaml`

Copy the template instead of running the server first (running first can start model downloads and leave a broken `models/` folder if interrupted):

```sh
cp config_templates/conf.default.yaml conf.yaml
```

(`config_templates/conf.ZH.default.yaml` is the same file with Chinese comments and a Chinese Edge TTS voice. Either is fine.)

### A5. Cloud LLM (Gemini by default) without putting the key in a file

OLV's config loader replaces `${VAR}` with the environment variable `VAR` (verified in `src/open_llm_vtuber/config_manager/utils.py`, `read_yaml`). So the key can live in your shell profile, not in `conf.yaml`.

1. Get a Gemini API key from Google AI Studio (https://aistudio.google.com/apikey).
2. Add it to your shell profile (this file is on your Mac only, never in any repo):
   ```sh
   echo 'export GEMINI_API_KEY="paste-your-key-here"' >> ~/.zshrc
   source ~/.zshrc
   ```
3. Edit `conf.yaml`:
   - Under `character_config -> agent_config -> agent_settings -> basic_memory_agent`, set
     ```yaml
     llm_provider: 'gemini_llm'
     ```
   - Under `character_config -> agent_config -> llm_configs -> gemini_llm`, set
     ```yaml
     gemini_llm:
       llm_api_key: '${GEMINI_API_KEY}'
       model: 'gemini-3.8-flash'   # pick a current Flash model id from https://ai.google.dev/gemini-api/docs/models
       temperature: 1.0
     ```
   The template's default model `gemini-2.0-flash-exp` is old; replace it. In OLV, `gemini_llm` is a wrapper over Gemini's OpenAI-compatible endpoint (`https://generativelanguage.googleapis.com/v1beta/openai/`, from OLV's `GeminiConfig`), so you do not need to set `base_url`.

   Alternatives (same pattern, key from an env var):
   - Anthropic: `llm_provider: 'claude_llm'`, and under `claude_llm`: `llm_api_key: '${ANTHROPIC_API_KEY}'`, `model:` a current Claude model id.
   - OpenRouter / OpenAI: `llm_provider: 'openai_compatible_llm'`, `base_url: 'https://openrouter.ai/api/v1'` (or `https://api.openai.com/v1`), `llm_api_key: '${OPENROUTER_API_KEY}'`, `model:` e.g. a `vendor/model` id.

> Never commit `conf.yaml` anywhere, and never paste the key into it directly. If you ever share the folder, check that `conf.yaml` contains `${GEMINI_API_KEY}` and not the key.

### A6. ASR (sherpa-onnx SenseVoice) and TTS (Edge TTS)

The template already uses both, so normally nothing to change:

- `asr_config -> asr_model: 'sherpa_onnx_asr'` with `model_type: 'sense_voice'`. The SenseVoiceSmall int8 model (Chinese, English, Japanese, Korean, Cantonese) is **downloaded automatically into `models/` on the first run**. Keep `provider: 'cpu'`. You can lower `num_threads` from 4 to 2 if the Mac gets hot.
- `tts_config -> tts_model: 'edge_tts'`. Edge TTS is a free online service, so it needs internet. Pick a voice:
  ```yaml
  edge_tts:
    voice: 'zh-CN-XiaoxiaoNeural'   # Chinese replies; en-US-AvaMultilingualNeural for English
  ```
  List voices with `uv run edge-tts --list-voices` (`edge-tts>=7.0.0` is an OLV dependency, so its CLI is in OLV's venv).
- `tts_preprocessor_config -> ignore_brackets: True` (default) keeps emotion tags like `[joy]` from being read aloud. Leave it on.

### A7. Start and test

```sh
cd ~/dev/Open-LLM-VTuber
uv run run_server.py      # first run downloads the ASR model; wait for it
```

Open **Chrome** at http://localhost:12393 (OLV only recommends Chrome; Safari and Edge have known issues).

### A8. Microphone permission

- Chrome will ask to use the microphone for `localhost:12393`: click **Allow**. Microphone access only works on `localhost` or HTTPS.
- If Chrome never asks or you hear nothing being recognised: macOS **System Settings -> Privacy & Security -> Microphone**, turn on **Google Chrome**, then quit and reopen Chrome.
- If speech is not detected, check the input level in **System Settings -> Sound -> Input**; quiet or very short speech may not trigger voice detection (OLV FAQ).

Success criterion for A (plan week 1-2): **10 minutes of voice chat with the cloud model** without crashes. While it runs, note memory pressure in Activity Monitor (Memory tab) and write it down; it is a v0.5 input (plan section 6.7).

### A9. Optional: desktop-pet mode

Download the macOS `.dmg` of `open-llm-vtuber-electron` from the Open-LLM-VTuber-Web releases page; it connects to the running backend. Because the app is not notarised, macOS may say it "is damaged". The OLV docs suggest disabling Gatekeeper globally; **do not do that**. The narrower fix is to remove the quarantine flag from this one app only:

```sh
xattr -d com.apple.quarantine "/Applications/open-llm-vtuber-electron.app"
```

---

## B. Switch to the Kurisu persona

The persona lives in this repo under `persona/kurisu/` (English text; replies are in the language set by `reply_language`, default `zh-CN`). `persona/kurisu/olv_persona_prompt.txt` is the version rendered for OLV.

1. Get this repo on the Mac (it is public; read-only clone is enough):
   ```sh
   cd ~/dev && git clone https://github.com/Kimili2008/amadeus.git
   ```
2. Copy the character template into OLV's `characters/` folder (OLV loads alternative characters from `system_config -> config_alts_dir: 'characters'`; they can be switched in the web UI):
   ```sh
   cp ~/dev/amadeus/config/olv/amadeus_kurisu.yaml ~/dev/Open-LLM-VTuber/characters/
   ```
   Then open `characters/amadeus_kurisu.yaml` and paste the contents of `persona/kurisu/olv_persona_prompt.txt` under `persona_prompt: |` (indented two spaces), or regenerate it first with `uv run amadeus render-persona` inside the amadeus repo.
3. OLV appends its own emotion-tag instructions (`tool_prompts -> live2d_expression_prompt`) and fills in the tag names from the model's `emotionMap` in `model_dict.json`. Our persona uses the same 8 keys as OLV's sample model: `neutral, anger, disgust, fear, joy, smirk, sadness, surprise`. Keep `live2d_expression_prompt` enabled.
4. Restart `uv run run_server.py`, reload Chrome, pick "Amadeus Kurisu" in the character switcher, and chat. Check: replies are 1-3 sentences, start with an emotion tag, and the model's expression changes.

At this stage Kurisu still uses the default `mao_pro` model; that is expected.

---

## C. Swap the Live2D model (license check first)

### C1. License check (do this before downloading anything)

Kurisu models are **not** in this repo and must never be committed to it (the repo is public). Rules (plan section 10.2):

- **CC BY-NC 4.0** models: personal, non-commercial use only, with attribution.
- Models **unpacked from the game** belong to MAGES: personal use only.
- Neither may go into a public or commercial version; a public release switches to an original character.

What GitHub's license detection showed on 2026-12-01 (this is only the repository-level license; **read each repo's README and LICENSE yourself**, and remember that a code license such as MIT does not cover character art):

| Source | Repo license detected | Notes |
|---|---|---|
| RealAmadeus (dsuv-sg/RealAmadeus), Android port JulienQ1/AmadeusMobile | AmadeusMobile README: CC BY-NC 4.0 (inherited from RealAmadeus) | Live2D Kurisu, Cubism 5. Non-commercial, attribution required; also cites Nitroplus fan-work guidelines |
| handsome90415/kurisu-live2d-runtime | none detected | No license = all rights reserved by default; treat as personal use only |
| Lx1228/Amadeus2026 (`public/live2d/kurisu`) | none detected | Same |
| afterRain-2005/Amadeus | none detected | Same; has 10 emotion-motion mappings |
| reflectors02/Amadeus-Project | MIT (code) | MIT covers the code; the Kurisu model art is very likely not theirs to license |

Write down which model you chose and its license in a private note (not in this repo).

### C2. Install the model into OLV

OLV supports **Cubism 3 to 5** models (`.model3.json`), not Cubism 2.

1. Put the model folder in `~/dev/Open-LLM-VTuber/live2d-models/kurisu/` (so the file is e.g. `live2d-models/kurisu/kurisu.model3.json`; the exact file name depends on the model).
2. Open the `.model3.json` and look at the `Expressions` array (names and order) and the `Motions` groups (the idle group name, usually `Idle` or `idle`).
3. Add an entry to `~/dev/Open-LLM-VTuber/model_dict.json` (it is a JSON list; add a comma after the existing `mao_pro` entry):
   ```json
   {
     "name": "kurisu",
     "description": "Kurisu (local, personal use only)",
     "url": "/live2d-models/kurisu/kurisu.model3.json",
     "kScale": 0.4,
     "initialXshift": 0,
     "initialYshift": 0,
     "idleMotionGroupName": "Idle",
     "defaultEmotion": "neutral-expression-name",
     "emotionMap": {
       "neutral": "EXPRESSION_NAME",
       "anger": "EXPRESSION_NAME",
       "disgust": "EXPRESSION_NAME",
       "fear": "EXPRESSION_NAME",
       "joy": "EXPRESSION_NAME",
       "smirk": "EXPRESSION_NAME",
       "sadness": "EXPRESSION_NAME",
       "surprise": "EXPRESSION_NAME"
     }
   }
   ```
   - `url` must start with `/live2d-models/`, not `./live2d-models/`.
   - `emotionMap` values may be expression names (strings, must match exactly) or indices (numbers, 0-based order of `Expressions`). Several keys may map to the same expression.
   - **Keep exactly these 8 keys**, because the Kurisu persona and the Amadeus validator only allow them. If the model has fewer expressions, map several keys to the same one.
   - `defaultEmotion` is the expression shown at rest; set it to the neutral expression's name or index.
4. In `characters/amadeus_kurisu.yaml` set `live2d_model_name: 'kurisu'` (must equal `name` in `model_dict.json`).
5. Restart the server, reload Chrome. If the model is too big or small, scroll to resize (OLV remembers the size per browser).

Check: ask something that should make her embarrassed or annoyed and see the expression change; replies still 1-3 sentences.

---

## D. Live loop: Kurisu speaks on her own (`amadeus run`)

The Amadeus core watches what you are doing, decides (gatekeeper rules first, then the LLM) whether a line is worth saying, and sends it to the open OLV browser session, so voice, Live2D expression and chat text all play there.

### D1. One-time setup

```sh
cd ~/Developer/amadeus
git pull
uv sync --extra openai          # the openai SDK also talks to OpenRouter
uv run amadeus check-config     # expects active=openrouter and OPENROUTER_API_KEY set
```

The default LLM is OpenRouter (`config/llm.yaml`: `active: openrouter`, model `google/gemini-3.8-flash`). The key is read only from the `OPENROUTER_API_KEY` environment variable (set it in `~/.zshrc`; never in a file in this repo). Kurisu answers in Japanese: `context.reply_language: ja-JP` in `config/amadeus.yaml`.

For window titles, give your terminal app Accessibility permission (System Settings -> Privacy & Security -> Accessibility). Without it only app names are used. The first run may also ask to allow the terminal to control "System Events".

### D2. Every time: three terminal tabs

1. Local voice server (only for the `local` TTS backend, see section E):
   ```sh
   ~/Developer/kurisu-tts/start.sh
   ```
2. OLV with the Amadeus bridge (instead of `uv run run_server.py`):
   ```sh
   cd ~/Developer/Open-LLM-VTuber
   uv run python ~/Developer/amadeus/integrations/olv/run_server_amadeus.py
   ```
   Then open http://localhost:12393 in Chrome and keep the tab open. The bridge adds two local-only endpoints, `GET /amadeus/status` and `POST /amadeus/speak`; it does not modify any OLV file. Plain `uv run run_server.py` still works, but then `amadeus run` cannot reach Kurisu.
3. The live loop:
   ```sh
   cd ~/Developer/amadeus
   uv run amadeus run
   ```
   Useful flags: `--console` prints lines instead of speaking, `--llm fake` skips the API, `--dnd` starts with do-not-disturb on. `uv run amadeus check-config --olv` checks the bridge.

### D3. What triggers her

| Source | Event | Notes |
|---|---|---|
| Front app (`lsappinfo`, `osascript`) | the same app and window title stayed in front for `dwell_s` (180 s) | window titles are sent to the LLM; set `include_window_titles: false` to send app names only |
| Idle time (`ioreg` HIDIdleTime) | you come back after at least `threshold_s` (600 s) away | nothing fires while you are away |
| Calendar stub | `calendar.stub_file` entries, `lead_times_min` before start | optional |

Every event goes through the debouncer (45 s window, 120 s max) and the gatekeeper (quiet hours 23:30-07:30, daily cap 6, at least 30 min between proactive lines, DND / focus) before any LLM call. If OLV is busy with a conversation, the loop waits up to `olv.busy_wait_s` and otherwise drops the line (`sink_error` in `data/logs/`). Undelivered lines do not count toward the cap.

## E. Choosing the TTS backend

Set `tts.backend` in `config/amadeus.yaml`, then apply it to OLV and restart OLV:

```sh
cd ~/Developer/amadeus
uv run amadeus tts use            # uses tts.backend; or: uv run amadeus tts use local|api|edge
```

The command rewrites only the `tts_config` block of `~/Developer/Open-LLM-VTuber/conf.yaml` (and of `characters/amadeus_kurisu.yaml` if that file has its own `tts_config`), after writing a timestamped backup next to it (`conf.yaml.bak-tts-YYYYMMDD-HHMMSS`). Everything else in the file, including comments, stays unchanged.

| Backend | OLV engine | When to use | Settings (`tts.<backend>`) |
|---|---|---|---|
| `local` | `openai_tts` | a voice server on this Mac with an OpenAI-compatible `/v1/audio/speech` (default `http://127.0.0.1:8880/v1`); best quality, about 2 GB RAM | `base_url`, `voice` (a style name your server knows), `model` and `file_extension` (null = keep OLV's current value) |
| `api` (default) | `fish_api_tts` | Fish Audio cloud TTS, streamed so a sentence starts playing while the rest is generated; fastest first audio, no local RAM cost | `reference_id` (voice model ID from its fish.audio page; null = keep OLV's), `model` (null = keep OLV's), `latency` (`normal`/`balanced`/`low`), `streaming`, `base_url`, `api_key_env` (default `FISH_API_KEY`) |
| `edge` | `edge_tts` | free fallback, no local model and no key | `voice` (default `ja-JP-NanamiNeural`) |

For `api`, the key is never written to any file: OLV's conf.yaml gets `api_key: '${FISH_API_KEY}'` (or the variable named in `api_key_env`), which OLV fills in from the environment when it starts. Export the variable in `~/.zshrc`. The command refuses to switch to `api` if neither `tts.api.reference_id` nor OLV's conf.yaml has a Fish voice model ID. Streaming and in-order sentence requests need the local OLV patches (`fish_api_tts.py` with `async_stream_pcm`, `tts_manager.py`); stock OLV's `fish_api_tts` works but without streaming.

**Kurisu voice for the `local` backend (third-party, link only).** The voice used during development is the `japanese/` folder of [sehaj-notfound/amadeus-kurisu-voice](https://huggingface.co/sehaj-notfound/amadeus-kurisu-voice) on Hugging Face: a Style-Bert-VITS2 JP-Extra model, licensed CC BY-NC 4.0 by its uploader. It is a third-party model that this project is not affiliated with; use it for personal, non-commercial purposes only and check its model card and licence yourself before downloading. Serve it with any Style-Bert-VITS2 server that exposes an OpenAI-compatible `/v1/audio/speech` endpoint on `127.0.0.1:8880`, then set `tts.local.voice` to one of its style names.

No voice model, voice weights, reference audio or voice ID ships in this repository. Local voice models and provider voice IDs stay on your machine and in your provider account, for personal use only.

## F. Report back

Send back (to the Amadeus thread, not into the repo): whether A/B/C worked, the Gemini model id you used, memory pressure during 10 minutes of voice chat, and any error text. Week 1-2 also includes, per plan section 10.3: measuring Finder `delete` vs Homebrew `trash` "Put Back" (see `docs/design/trash-file-tool-spec.md`) and building the "Set Focus" Shortcut once by hand.

## Unverified items

- No step here has been run on the user's Mac yet.
- Whether Gemini's OpenAI-compatible endpoint accepts the model id you pick (check the models page; OLV's template default is outdated).
- Memory use of OLV + SenseVoice + Chrome on 8 GB.
- Licenses of the Kurisu model sources beyond the repo-level detection above.
