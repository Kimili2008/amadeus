# Anagno plugin developer guide

This guide shows you how to build, test and share a plugin for Anagno. You need a text editor and a terminal. You only need JavaScript if you want to replace the interface.

It describes **plugin format 2** on **core 0.9.0**.

**Contents**

1. [Overview](#1-overview)
2. [Quickstart: your first plugin in 5 minutes](#2-quickstart-your-first-plugin-in-5-minutes)
3. [Manifest reference](#3-manifest-reference)
4. [Feature guides](#4-feature-guides)
5. [Testing, debugging and troubleshooting](#5-testing-debugging-and-troubleshooting)
6. [Distribution and licensing checklist](#6-distribution-and-licensing-checklist)

Conventions used below:

- `<core>` is the Anagno core folder: the one that contains `core/`, `config/` and `ui/`. Run the terminal commands from there.
- "The core config" is the main YAML file in `<core>/config/`, the one with a `plugins:` section.
- The manifest is a YAML file named **`plugin.yaml`**. There is no `manifest.json`; a package that has only that file is refused.

---

## 1. Overview

A plugin is a folder of data files with a `plugin.yaml` at its root, usually shared as a `.zip`. The core checks every file, then uses the plugin to decide how the assistant sounds and looks.

### What a plugin can change

| Area | What you provide | What happens |
| --- | --- | --- |
| Persona | A Markdown system prompt, optional examples and fixed lines | Used in chat, in calls, or in both |
| Voice | A voice provider and a voice ID | Tried first; the core voice is the fallback |
| Colors and fonts | A theme file | Colors the mini orb, and the whole window if the user chooses **Plugin colors** |
| Names | Assistant name, caller name, input hint | The input hint appears in the ask line |
| Speaking first | A request for `calls` or `idle_opener` | Works only after the user allows it |
| Sounds and images | MP3, M4A, WAV, PNG and WebP files | Served by the core while the plugin is active (see the note below) |
| A whole interface | JavaScript, CSS, HTML and a theme | **Private packages only**, and only after the user chooses it |

> **Sounds, images and avatars.** The built-in window does not play a plugin's `sounds`, and does not draw its `look.images`, `look.call_skin`, sprites or Live2D models. The core checks these files and serves them, but something has to use them. In practice that is an interface you write yourself ([section 4.4](#a-custom-interface-ui-shell)).

### What a plugin cannot do

- Run Python, shell scripts or native programs. Executables are refused by file type and by their first bytes.
- Add tools, change permission levels, add API routes or run commands. Unknown manifest keys are refused.
- Turn on screen control. That stays in Settings.
- Put web addresses or API keys in the manifest.
- Speak first without permission. The plugin must ask, the user must grant it, and the matching core module must be on.
- Change the user's memory, agenda or study history by being switched on or off.

One exception to "data only": an interface runs JavaScript in the Anagno window, with the rights of that page. Install such a package only if you trust its author.

Only one plugin is active at a time.

---

## 2. Quickstart: your first plugin in 5 minutes

You will build "Study Buddy": a persona with a small color theme.

```text
study-buddy/
  plugin.yaml
  persona/
    system.md
  theme/
    theme.yaml
```

Only `plugin.yaml` and the system prompt are required.

### Step 1: create the files

Paste this into a terminal. It creates the folder in `~/anagno-plugins`.

```bash
mkdir -p ~/anagno-plugins/study-buddy/persona ~/anagno-plugins/study-buddy/theme

cat > ~/anagno-plugins/study-buddy/plugin.yaml <<'EOF'
format: 2
id: dev.example.study-buddy
name: Study Buddy
version: 1.0.0
min_core: 0.9.0
distribution: shareable
authors: [Example Developer]
languages:
  reply: en
persona:
  system: persona/system.md
look:
  theme: theme/theme.yaml
identity:
  assistant_name: Study Buddy
  input_hint: What are we studying today?
EOF

cat > ~/anagno-plugins/study-buddy/persona/system.md <<'EOF'
You are Study Buddy, a friendly and patient study partner.

- Explain one idea at a time, then ask a short question to check it.
- Praise effort, not talent.
- When you are not sure, say so.

Reply in {reply_language}.
EOF

cat > ~/anagno-plugins/study-buddy/theme/theme.yaml <<'EOF'
accent: "#2f7d6b"
orb-dot: "#2f7d6b"
dark:
  accent: "#6cc5b0"
EOF
```

### Step 2: package it

Use the official packer, from `<core>`:

```bash
uv run --no-sync python -m core.plugins.pack ~/anagno-plugins/study-buddy ~/anagno-plugins/study-buddy-1.0.0.zip
```

It validates the folder, builds the zip, then unpacks and validates the result again. On success it prints the SHA-256 and writes two files: the `.zip` and a `.zip.sha256`. It never overwrites an existing file, so use a new name or delete the old files first.

If you cannot run the packer, an ordinary zip works too:

```bash
cd ~/anagno-plugins/study-buddy && zip -r -X ../study-buddy-plain.zip .
```

`plugin.yaml` must be at the root of the zip, or inside a single top-level folder.

### Step 3: install and enable it in the app

1. Open **Plugins**, from the plug icon in the rail or from **Settings > Plugins**.
2. Under **Add your own**, click **Import .zip** and choose the file. If the page asks for the full path, paste it. In Finder, select the file and press Option-Command-C to copy its path.
3. Click **Import**. If you have an expected SHA-256, paste it first.
4. Check the summary, then click **Install & enable**. If you click **Cancel**, the plugin stays installed but off.
5. To color the whole window, choose **Settings > Appearance > Plugin colors**. With **Paper**, the theme only colors the mini orb.

The switch happens at the next idle moment: no reply running, no confirmation open, no call ringing and no study lock card.

> **Install & enable** and **Enable** also grant everything the plugin asks for, such as calls or a Fish Audio voice. The user can switch these off again on the same page.

### Or install and enable through the local API

There is no command-line tool for installing plugins, but the running core has a local HTTP API. Its default address is `http://127.0.0.1:12394`, and plugin calls need the session secret. The core writes a new secret to `<core>/data/state/hub-token` each time it starts. Treat it like a password.

From `<core>`:

```bash
api() {   # api <route> [json body]; no body = GET
  local auth="X-Anagno-Token: $(cat data/state/hub-token)"
  if [ -n "${2:-}" ]; then
    curl -sS -H "$auth" -H "Content-Type: application/json" --data "$2" "http://127.0.0.1:12394/$1"
  else
    curl -sS -H "$auth" "http://127.0.0.1:12394/$1"
  fi
}

api plugins/import "{\"path\": \"$HOME/anagno-plugins/study-buddy-1.0.0.zip\"}"
api plugins/enable '{"id": "dev.example.study-buddy"}'
api plugins
```

In the reply to `plugins/enable`, `"applied": false` means the switch is waiting for an idle moment. Unlike the app, the API grants no permissions when you enable a plugin ([section 4.3](#43-calls-and-speaking-first)).

---

## 3. Manifest reference

### Complete example

This shows every field a **shareable** package can use. Every file it names must exist.

```yaml
format: 2
id: dev.example.study-buddy
name: Study Buddy
version: 1.1.0
min_core: 0.9.0
distribution: shareable
authors: [Example Developer]
content_rating: general
languages:
  reply: en
  subtitle: ja
subtitle_marker: "||JA||"
persona:
  system: persona/system.md
  examples: persona/examples.yaml
  lines: persona/lines.yaml
  applies_to: [chat, calls]
voice:
  provider: fish
  voice_id: your-voice-id
  fallback: core
sounds:
  ringtone: sounds/ring.mp3
look:
  kind: orrery
  theme: theme/theme.yaml
  call_skin: look/call.png
  images:
    portrait: look/portrait.png
identity:
  assistant_name: Study Buddy
  caller_name: Study Buddy
  input_hint: What are we studying today?
requests: [calls, idle_opener]
```

### Top-level fields

| Field | Required | Type and rules |
| --- | --- | --- |
| `format` | Yes | The number `2` |
| `id` | Yes | See [ID rules](#id-and-version-rules) |
| `name` | Yes | Text, 1 to 80 characters |
| `version` | Yes | Three numbers, such as `1.2.3` |
| `min_core` | Yes | Same form as `version`; must not be newer than the running core |
| `distribution` | Yes | `shareable` or `private` |
| `languages` | Yes | See below |
| `persona` | Yes | See below |
| `authors` | No | List of text; default empty |
| `content_rating` | No | `general` (default), `teen` or `mature` |
| `subtitle_marker` | If `languages.subtitle` is set | Text, 1 to 16 characters |
| `voice` | No | See below |
| `sounds` | No | Map of asset key to audio file; at most 32 |
| `look` | No | See below |
| `identity` | No | See below |
| `requests` | No | List with `calls`, `idle_opener` or both |
| `shell` | No | A custom interface; needs `distribution: private` |

There is no field for a license, description or homepage. Put those in `LICENSE.txt` and `README.md`.

### Nested fields

| Field | Required | Type and rules |
| --- | --- | --- |
| `languages.reply` | Yes | Text, 2 to 16 characters, such as `en` |
| `languages.subtitle` | No | Text, 2 to 16 characters |
| `persona.system` | Yes | Path to a `.md` file that is not empty |
| `persona.examples` | No | Path to a `.yaml` file |
| `persona.lines` | No | Path to a `.yaml` file |
| `persona.applies_to` | No | `chat`, `calls` or both; default both |
| `voice.provider` | If `voice` is set | Starts with a lowercase letter, then lowercase letters, digits, `_` or `-`; at most 32 characters |
| `voice.voice_id` | If `voice` is set | Starts with a letter or digit, then letters, digits, spaces, `_`, `.` or `-`; at most 100 characters |
| `voice.fallback` | No | Only `core`, which is the default |
| `look.kind` | No | `orrery` (default), `sprites` or `live2d`. This is a label; the built-in window does not draw sprites or Live2D |
| `look.theme` | No | Path to a `.yaml` file |
| `look.call_skin` | No | Path to a `.png` or `.webp` file |
| `look.images` | No | Map of asset key to `.png` or `.webp` file; at most 32 |
| `identity.assistant_name` | No | One line, at most 60 characters |
| `identity.caller_name` | No | One line, at most 60 characters. The core reports it, but the built-in window does not show it |
| `identity.input_hint` | No | One line, at most 120 characters. Without it, the ask line says "Ask" and the assistant name |
| `shell.script` | If `shell` is set | Path to a `.js` file |
| `shell.style` | If `shell` is set | Path to a `.css` file |
| `shell.html` | No | Path to a `.html` file |
| `shell.boot` | No | Path to a `.png` or `.webp` file |
| `shell.live2d.model` | If `shell.live2d` is set | Path to a `.json` file |
| `shell.live2d.fallback` | No | Path to a `.png` or `.webp` file |
| `shell.phone.wallpapers` | If `shell.phone` is set | Path to a folder |
| `shell.phone.ringtones` | If `shell.phone` is set | Path to a folder |
| `shell.theme` | No | Path to a `.yaml` theme file |

Asset keys (in `sounds` and `look.images`) start with a lowercase letter, followed by lowercase letters, digits or `_`, at most 32 characters.

### ID and version rules

- An ID is a reverse domain name in lowercase, such as `dev.example.study-buddy`.
- It needs at least two parts separated by dots, and at most 100 characters in all.
- Each part starts with a letter or digit. Hyphens are allowed after that. Underscores are allowed in every part except the first.
- The installed folder has the same name as the ID.
- Versions are exactly three numbers. `1.0`, `v1.0.0` and `1.0.0-beta` are refused.
- Never change the ID between releases. The core uses it to recognize an update.

### Rules for the whole manifest

- **Unknown keys are refused**, at every level. Check for typos first.
- **No web addresses in any value.** Text that contains `://` or `www.`, or starts with `http:`, `https:`, `file:`, `data:`, `javascript:` or `mailto:`, is refused.
- **Paths are relative to the package**, use `/`, and have at most 200 characters. Absolute paths, `..`, `./`, backslashes, and names that start with a dot are refused.

### Common validation errors

| Message contains | How to fix it |
| --- | --- |
| `Extra inputs are not permitted` | Remove or correct the key named in the message |
| `Field required` | Add the field named in the message |
| `id must be reverse-DNS, lowercase` | Follow the ID rules above |
| `must look like 1.2.3` | Use three numbers |
| `plugin needs core ...` | Lower `min_core` if you can, or update the core |
| `addresses are not allowed in a manifest` | Move links to `README.md` |
| `must be a path inside the package` | Use a plain relative path |
| `file type must be one of ...` | Use a listed file type |
| `... is missing` | Add the file, or correct its path |
| `... is not a png file` (or another type) | Export the file again; renaming it does not convert it |
| `subtitle_marker is required ...` | Add `subtitle_marker`, or remove `languages.subtitle` |
| `only a private package may bring an interface` | Set `distribution: private`, or remove `shell` |
| `file type not allowed: ...` | Delete the file, or see [allowed files](#45-assets-types-limits-and-path-safety) |

The core reports one manifest error at a time, so fix it and run the packer again.

> **Format 1.** The core still loads an older format with `format: 1` and fixed file locations. Use format 2 for new plugins: voice, sounds, identity, requests and interfaces need it.

---

## 4. Feature guides

### 4.1 Persona and system prompt

**System prompt.** `persona.system` points to a UTF-8 Markdown file. Write it as instructions to the assistant. `{reply_language}` is replaced by the reply language.

- The core always adds its own rules. A persona cannot change tools or permissions.
- Keep it short. In chat, the prompt and its examples share about 1,200 tokens, which is roughly 4,800 characters of English. Longer text is cut from the end.
- In chat, the user's language settings take priority over `languages.reply`. Use `{reply_language}` instead of naming a language.

**Examples.** `persona.examples` teaches tone:

```yaml
# persona/examples.yaml
- user: I failed my mock exam.
  reply: "[sadness] That hurts. Let's look at one question together and see what went wrong."
- user: I finally understand limits!
  reply: "[joy] Great work! Can you explain it to me in one sentence?"
- user: The user is in a meeting.
  situation: A calendar entry has just started.
  should_speak: false
```

- The only allowed keys are `user`, `reply`, `situation` and `should_speak`.
- `user` always needs text. `reply` needs text too, unless `should_speak` is `false`; then leave it out.
- Every spoken reply must start with one of these tags: `[neutral]`, `[anger]`, `[disgust]`, `[fear]`, `[joy]`, `[smirk]`, `[sadness]`, `[surprise]` or `[shy]`.
- Quote replies in YAML, because `[` at the start of a value means a list.
- Chat uses the first two spoken examples, so put your best ones first.

**Fixed lines.** The core says some lines without asking a model. Without `persona.lines`, it uses neutral ones. If you provide the file, all eight of these keys are required, each with a list of one or more variants:

```yaml
# persona/lines.yaml
core_offline: ["[neutral] I can't reach the core. Try again in a moment."]
call_answer_ack: ["[joy] Hi, I'm here."]
lock_started: ["[neutral] Study time has started."]
lock_ended: ["[joy] Study time is over. Well done!"]
sleep_call: ["[neutral] It's late. Time to rest."]
idle_open: ["[neutral] Hello again.", "[joy] Ready for another round?"]
memory_saved: ["[neutral] I'll remember that."]
memory_forgotten: ["[neutral] It's forgotten."]
```

Each variant has at most 500 characters. If the manifest sets `languages.subtitle`, every variant must also contain the `subtitle_marker`, with the spoken text before it and the subtitle after it.

You can also reword these optional lines. Keep exactly the placeholders shown:

| Key | Placeholders |
| --- | --- |
| `lock_confirm` | `{hhmm}` |
| `lock_failed` | `{code}` |
| `study_failed` | `{name}` |
| `study_timeout` | `{name}`, `{seconds}` |
| `lock_declined`, `screen_lock_refused`, `screen_lock_stopped`, `screen_confirm`, `screen_token_cap`, `screen_done`, `screen_failed`, `screen_unverified`, `screen_working`, `screen_paused_loop`, `screen_paused_budget`, `screen_wait_timeout` | None |

**Where the persona applies.** With `applies_to: [chat]`, turns that the assistant starts itself use the default persona. With `applies_to: [calls]`, ordinary chat does.

### 4.2 Voice and API keys

```yaml
voice:
  provider: fish
  voice_id: your-voice-id
```

| Provider | What `voice_id` means | What the user needs |
| --- | --- | --- |
| `fish` | A Fish Audio voice model ID | Their own API key, and permission for the plugin |
| `system` | The name of a macOS voice, such as `Samantha` | Nothing. If the voice is not installed, macOS uses its own default |
| `openai` | A voice name on the user's local OpenAI-compatible speech server | A server running at `tts.local.base_url` in the core config |

The plugin's voice is tried first, then the core voice from **Settings > Voice output**. The core voice is **Off, text only** by default, so without a working plugin voice, normal replies are silent. An unknown provider is not an error; the core voice is used instead.

**Never ship an API key.** The manifest has no field for one, and an unknown key such as `api_key` is refused. The Fish Audio key belongs to the user and is read from the environment variable named by `tts.api.api_key_env` in the core config, which is `FISH_API_KEY` by default.

- In a developer setup, the user can export it in `~/.zshrc`: `export FISH_API_KEY="..."`. The core looks there if its own environment does not have the key.
- In a packaged beta install, the app loads it from the `keys.env` file in its install folder.
- Restart the core after adding or changing a key.

Do not list `fish_tts` under `requests`; that is refused. The core adds this permission request itself when the provider is `fish`.

A voice ID is not a secret, but anyone with the package can read it.

### 4.3 Calls and speaking first

```yaml
requests: [calls, idle_opener]
```

- `calls`: the assistant may ring, for example for a calendar reminder.
- `idle_opener`: the assistant may start small talk after a quiet time, and may give the late-night "time for bed" nudge.

Three things must be true before either one works:

1. The active plugin requests it.
2. The user has granted it to this plugin.
3. The core module is on. All modules are off by default.

In the app, one switch on the Plugins page handles 2 and 3. Through the API, use the `api` helper from the quickstart. The installed plugin must already have the `requests` line above:

```bash
api plugins/grant '{"id": "dev.example.study-buddy", "capabilities": ["calls"]}'
api plugins/modules '{"calls": true}'
```

`plugins/grant` takes the complete list and replaces the earlier one. The capability names are `calls`, `idle_opener` and `fish_tts`. You can only grant what the plugin asks for.

### 4.4 Colors, fonts and a custom interface

#### Theme file

`look.theme` points to a flat YAML map. Set only what you want to change:

```yaml
# theme/theme.yaml
accent: "#2f7d6b"
bg: "#f7faf8"
font-reply: 'Georgia, serif'
radius-card: 18px
dark:
  accent: "#6cc5b0"
  bg: "#121816"
```

| Kind | Keys | Accepted values |
| --- | --- | --- |
| Color | `bg`, `bg-wash`, `surface`, `stage`, `text`, `text-dim`, `text-faint`, `text-past-sub`, `icon`, `user`, `thinking`, `hint`, `hairline`, `rule`, `rule-soft`, `rule-input`, `pin-line`, `accent`, `on-accent`, `danger`, `ok`, `mute-fill`, `mute-line`, `orb-glass`, `orb-dot`, `orb-edge` | Hex, `rgb()`, `rgba()` or `transparent` |
| Font | `font-reply`, `font-ui`, `font-digits` | Up to 8 font family names, separated by commas |
| Length | `reply-size`, `ui-size`, `radius-card`, `radius-button` | A number (px), or a value in `px`, `rem`, `em` or `%` |
| Weight | `reply-weight` | `100` to `999` |
| Shadow | `shadow` | Up to 4 plain CSS shadows, or `none` |

- **Quote hex colors.** Without quotes, YAML reads `#` as a comment.
- Values are plain ASCII, at most 160 characters. `url()`, `var()`, `@import` and similar CSS are refused.
- Keys may also be written as CSS variables, such as `--accent`.
- `dark` applies when macOS is in dark mode and the user has chosen **Plugin colors**.
- A theme can name fonts but cannot load font files.

#### A custom interface (UI shell)

A shell replaces the look of the window with your own HTML, CSS and JavaScript.

> A shell is **private only**: the package needs `distribution: private`, and a catalog will not offer it. It runs with the rights of the Anagno page, so be careful with what you install and share.

```text
study-buddy-shell/
  plugin.yaml
  persona/system.md
  shell/
    shell.js
    shell.css
    shell.html
    theme.yaml
```

`plugin.yaml`:

```yaml
format: 2
id: dev.example.study-buddy-shell
name: Study Buddy Shell
version: 1.0.0
min_core: 0.9.0
distribution: private
languages:
  reply: en
persona:
  system: persona/system.md
shell:
  script: shell/shell.js
  style: shell/shell.css
  html: shell/shell.html
  theme: shell/theme.yaml
```

`persona/system.md`:

```markdown
You are Study Buddy, a friendly study partner. Reply in {reply_language}.
```

`shell/shell.html`:

```html
<header class="sb-title">Study Buddy</header>
<main class="sb-chat"></main>
<footer class="sb-line"></footer>
```

`shell/shell.css`:

```css
#shellRoot .sb-title { position: fixed; top: 16px; left: 24px; color: var(--accent); }
```

`shell/theme.yaml`:

```yaml
bg: "#101715"
text: "#e8f0ed"
accent: "#6cc5b0"
```

`shell/shell.js`:

```js
AnagnoShell.register(host => {
  const { root } = host;
  host.adopt('chat', root.querySelector('.sb-chat'));   // the real conversation
  host.adopt('line', root.querySelector('.sb-line'));   // the real input line
  host.place({ left: 24, top: 64, right: 24, bottom: 24, rail: true });
  host.on('emotion', name => { root.dataset.emotion = name || 'neutral'; });

  return {
    parts() { /* the user changed a switch: read host.parts */ },
    unmount() { /* stop your timers, remove your own global listeners */ },
  };
});
```

Your script must call `AnagnoShell.register` once while it loads. The returned `parts()` and `unmount()` are both optional. On exit, Anagno removes your element, script and stylesheet, and puts the conversation and input line back.

The most useful parts of `host`:

| Member | Purpose |
| --- | --- |
| `root` | Your element, `#shellRoot`, holding the content of your HTML file |
| `info` | Name, version, file addresses, wallpapers, ringtones, saved `values` and `files`. `info.base` is the address of your package folder |
| `parts` | Which parts are on |
| `place({left, top, right, bottom, rail})` | Where Anagno's own pages stand, in px from the window edges |
| `adopt('chat' or 'line', element)` | Moves the conversation or the input line into your element |
| `open(view)` | Opens `home`, `curriculum`, `board`, `study`, `review`, `competition`, `points`, `plugins`, `settings` or `interface` |
| `send(text)`, `stop()` | Sends a message; stops the reply |
| `conversation()` | The messages on the page |
| `mic`, `camera`, `level()` | Microphone and camera state; voice level |
| `on(event, fn)` | Listens for `page`, `state`, `turn`, `emotion`, `language`, `camera`, `call`, `compact` or `subtitle` |
| `save(key, value)` | Keeps a JSON value of up to 16 KB; at most 32 keys |
| `keep(key, file)` | Keeps a picture or sound of up to 16 MB; pass `null` to delete it |

The comment at the top of `<core>/ui/shell.js` lists the full host API.

**Browser limits.** The page's security policy still applies to your code:

- Scripts, styles and fonts come from your package only. Inline scripts, `eval` and requests to other hosts are blocked. Images may also be `data:` addresses.
- `<audio>` and `<video>` sources are blocked. To play a sound, `fetch` its address and decode it with Web Audio.
- Scripts inside your HTML file do not run. Put all code in the script file.
- `.js`, `.html` and `.woff2` files are allowed only inside the `shell/` folder.

**Optional parts.** `boot` is a start image. `phone` names one folder of wallpapers and one of ringtones; the core lists their files in `host.info.phone`. `live2d` gives your script the addresses of a model and a fallback image. For each of these, the core only provides files and a switch: **your script does the drawing and playing**. Anagno does not include a Live2D runtime. If you use one, bring your own and check its license. `.wasm` files are not an allowed type, so a WebAssembly runtime has to be embedded in your script.

Folders named in `phone` must contain at least one file, because empty folders are not kept in a zip.

**Shell theme.** `shell.theme` uses the same keys as `look.theme`, but colors the whole window while the shell is on. Its `dark` map is not used.

**Turning a shell on.** Installing the plugin is not enough, and neither is enabling it. The user opens **Settings > Interface & Plugins** and chooses it under **Active UI shell**. This also enables the plugin. Enabling another plugin, or disabling this one, also ends the shell. That page has a switch for each part the package brings: boot screen, avatar, phone, theme, persona, voice and calls. Choosing **Anagno (default Paper-Ink)** goes back, and restores the plugin that was active before.

Through the API:

```bash
api plugins/shell '{"id": "dev.example.study-buddy-shell"}'
api plugins/shell/parts '{"theme": false}'
api plugins/shell '{"id": null}'
```

#### `ui_shell.json` and the Settings window

The core saves the choice in `<core>/data/state/ui_shell.json`:

```json
{
  "shell": "dev.example.study-buddy-shell",
  "before": "default",
  "parts": {
    "dev.example.study-buddy-shell": { "theme": false }
  }
}
```

- `shell` is the chosen plugin, or `null` for the built-in interface.
- `before` is what to restore when the user goes back: a plugin ID, `default` for no plugin, or `null` if there is nothing to restore.
- `parts` holds the switches the user has changed. A missing part counts as on.

The desktop app's native Settings window reads the same file:

- If `shell` is a non-empty ID, native Settings uses its built-in **retro** look.
- If the file is missing, or `shell` is `null` or empty, it uses the **plain** look.
- While Settings is open, the app checks once a second, so the look follows without a restart.

Your CSS, theme and JavaScript never reach the native Settings window. A plugin cannot choose between the two looks or add its own.

Do not write this file yourself. The core reads it only when it starts, and may overwrite it. Use the app or the API.

### 4.5 Assets: types, limits and path safety

**Allowed files**

| Where | File types |
| --- | --- |
| Anywhere | `.yaml`, `.md`, `.json`, `.css`, `.png`, `.webp`, `.mp3`, `.m4a`, `.wav`, `.moc3`, and a file named exactly `LICENSE.txt` |
| Only in `shell/`, when the manifest has a `shell` | `.js`, `.html`, `.woff2` |

Everything else is refused, including `.jpg`, `.svg`, `.gif`, `.ttf`, `.txt` and `.yml`, and hidden files such as `.gitignore`. A license file named just `LICENSE` is refused too. `.DS_Store` is ignored.

**Limits**

| Item | Limit |
| --- | --- |
| Zip file | 100 MB by default (`plugins.max_zip_mb` in the core config, up to 200) |
| Unpacked package | 200 MB |
| Files in a package | 500 |
| Each text file the core reads (manifest, prompt, examples, lines, themes) | 256 KB |
| `sounds` | 32 entries |
| `look.images` | 32 entries |

**Safety checks**

- Symbolic links, encrypted zips, and paths that lead out of the package are refused.
- Two names that differ only in upper and lower case are refused.
- The files in `sounds`, `look.images` and `look.call_skin` must really be the type their name says.
- If an install fails, the version installed before stays in place.

**Addresses.** While a plugin is active, `GET /plugins/active` lists its assets. A sound has the address `/plugin-assets/<id>/sound.<key>`, and an image `/plugin-assets/<id>/look.<key>`. Files of a shell are served at `/api/plugins/<id>/assets/<path>`, only while that shell is in use.

---

## 5. Testing, debugging and troubleshooting

### Check a folder without packaging it

From `<core>`:

```bash
uv run --no-sync python -c 'import sys; from core.plugins import validate_plugin_dir as v; p = v(sys.argv[1]); print("OK:", p.id, p.version)' ~/anagno-plugins/study-buddy
```

An invalid plugin ends with `PluginError` and the reason. Nothing is installed.

### Where things live

The user plugins folder is set by `dialogue.plugins_dir`. By default it is in the app's folder under `~/Library/Application Support/`. Print the exact path from `<core>`:

```bash
uv run --no-sync python -c 'from pathlib import Path; from core.config import load_config; print(Path(load_config().dialogue.plugins_dir).expanduser())'
```

| What | Where |
| --- | --- |
| Installed plugins | `<plugins folder>/<id>/` |
| Local development plugins | `<core>/data/plugins/<id>/` (`dialogue.local_plugins_dir`) |
| Active plugin, permissions, modules, install records | `<core>/data/state/plugin.json` |
| Chosen interface and its switches | `<core>/data/state/ui_shell.json` |
| What the user saved in a shell | `<core>/data/state/plugin_data/<id>/` |
| Core log | `<core>/data/logs/core.log` |

The state and log rows use the default `paths.state_dir` and `paths.log_dir`.

### A quick development loop

1. Put your plugin in `<core>/data/plugins/<id>/`. The folder name must be exactly the ID. If the same ID is also in the user plugins folder, that copy wins.
2. Enable it on the Plugins page.
3. Edit the files.
4. Load the changes: click **Disable**, then **Enable**, or call `plugins/enable` again. The core keeps the loaded plugin in memory, so editing a file is not enough.
5. For a shell, switch to the built-in interface and back. This loads your script and styles again.

Plugins in this folder cannot be removed from the app. Delete the folder yourself after disabling the plugin.

### Update, disable, uninstall

- **Update:** raise `version`, package it and import the new zip. It replaces the old version, and permissions are kept. If the plugin is active, the new version starts at the next idle moment.
- **Disable:** click **Disable**, or run `api plugins/disable '{}'`. The files and permissions stay.
- **Uninstall:** click **Remove**, or run `api plugins/uninstall '{"id": "dev.example.study-buddy"}'`. This also deletes its permissions and anything the user saved in its shell.
- **Re-verify:** checks the installed files again and says whether they have changed since the install. It does not reload the plugin.

### API overview

| Method and route | Body |
| --- | --- |
| `GET /plugins` | |
| `GET /plugins/active` | |
| `GET /plugins/catalog` | |
| `POST /plugins/import` | `{"path", "sha256"?}`: a full path to a `.zip` on this Mac |
| `POST /plugins/install` | `{"url", "sha256"?}` or `{"catalog_id"}` |
| `POST /plugins/enable` | `{"id"}` |
| `POST /plugins/disable` | `{}` |
| `POST /plugins/grant` | `{"id", "capabilities": []}` |
| `POST /plugins/modules` | `{"calls"?, "idle_opener"?, "fish_tts"?}`: each `true` or `false` |
| `POST /plugins/verify` | `{"id"}` |
| `POST /plugins/uninstall` | `{"id"}` |
| `GET /plugins/shell` | |
| `POST /plugins/shell` | `{"id"}`: an ID, or `null` for the built-in interface |
| `POST /plugins/shell/parts` | One or more parts, each `true` or `false` |

A `?` marks an optional field. Errors from the plugin routes contain `ok: false`, a stable `code` and an `error` text. A call without a valid secret gets only `code` and `error`.

### Logs

Choose **Show Logs** in the app's menu, or watch the log from `<core>`:

```bash
tail -f data/logs/core.log | grep -E 'plugins:|voice:|keys:'
```

`GET /plugins` also shows a problem with the last switch in `error`. An installed plugin that cannot be used has `"valid": false` and its own `error`.

### Common problems

| Symptom or code | Cause and fix |
| --- | --- |
| `invalid_plugin` | The manifest or a file is wrong. The message says which |
| `file_type` | Remove the file, or see [allowed files](#45-assets-types-limits-and-path-safety) |
| `unsafe_zip` | The zip has a link, a bad path, encryption or a duplicate name. Use the official packer |
| `bad_zip` | The file is damaged or is not a zip |
| `too_large` | The zip or its contents are over a limit |
| `hash_mismatch` | The file is not the one the SHA-256 belongs to. Download it again and check the hash |
| `bad_url` | Use an `https` address without a user name or a special port |
| `unsafe_address` | The address leads to a private network. Use **Import .zip** for local files |
| `private_plugin` | A catalog offered a private package. Import the zip directly |
| `not_requested` | You tried to grant something the plugin does not ask for |
| `busy` | The plugin is in use. Try again in a moment |
| `not_removable` | The plugin is not in the user plugins folder |
| `auth_required` | The API call has no valid secret. Read `hub-token` again; it changes at every core start |
| Status stays **Pending** | The core is not idle. Finish the reply, call or confirmation |
| The window keeps its colors | Choose **Settings > Appearance > Plugin colors** |
| No voice, or the wrong voice | Check the voice switch on the Plugins page, the API key, and the `voice:` lines in the log |
| The assistant never calls | Check the calls switch on the Plugins page. Request, permission and module must all be in place |
| "... could not be started" on the interface page | The script or styles failed to load, or `AnagnoShell.register` was not called. Check the browser console if you have one |

---

## 6. Distribution and licensing checklist

### Shareable or private?

| | `shareable` | `private` |
| --- | --- | --- |
| Install from a file or an `https` address | Yes | Yes |
| Offered by a catalog | Yes | No |
| May contain a custom interface | No | Yes |

`private` is a label that catalogs respect. It does not encrypt the package or stop anyone from copying it.

No catalog is set up by default, so expect to share the zip and its SHA-256 directly. If you run your own catalog, it is a JSON file at an `https` address, set as `plugins.catalog_url` in the core config:

```json
{
  "format": 1,
  "plugins": [
    {
      "id": "dev.example.study-buddy",
      "name": "Study Buddy",
      "version": "1.0.0",
      "description": "A friendly study partner.",
      "url": "https://example.com/study-buddy-1.0.0.zip",
      "sha256": "<64 hex digits printed by the packer>"
    }
  ]
}
```

An entry needs `id`, `name`, `version`, an `https` `url` and a valid `sha256`; otherwise it is left out. `description`, `homepage`, `content_rating` and `size` are optional.

### Before you publish

**Package**

- [ ] The official packer finishes without an error.
- [ ] `version` is higher than in the last release, and `id` has not changed.
- [ ] `min_core` is the oldest core version you have tested.
- [ ] You installed the final zip and tried chat, voice and colors.
- [ ] You tested with permissions refused and without a voice API key.
- [ ] The `.sha256` file is published next to the zip.

**Privacy and safety**

- [ ] No API keys, tokens, private notes or personal details in any file. Users can read everything in the package.
- [ ] `requests` lists only what the plugin needs.
- [ ] `content_rating` is honest.
- [ ] If there is a shell, its code is readable and the user is told that it runs code.

**Rights**

- [ ] You made, or have permission to share, every image, sound, font, model and text.
- [ ] You have permission for any cloned or imitated voice, and follow the voice provider's terms.
- [ ] You do not use characters, names, logos or artwork that belong to someone else without permission.
- [ ] Licenses of third-party code, fonts and any Live2D runtime or model allow redistribution.
- [ ] `LICENSE.txt` states your license, and `README.md` gives credits and links.

This list is practical advice, not legal advice. Anagno checks file types and structure; it does not check rights.
