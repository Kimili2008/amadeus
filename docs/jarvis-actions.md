# Jarvis actions: protocol, hub and hands

Amadeus can do small things besides speaking: dim the screen, show a CRT power-off,
ring a "phone call" in the browser, or pop a macOS alert. These are **actions**.
Code: `core/actions.py` (whitelist, clamps, audit, dispatch), `core/hub.py` (browser side),
`core/hands.py` (Hammerspoon side).

## Ports (127.0.0.1 only)

| port  | who                                        |
|-------|--------------------------------------------|
| 12393 | Open-LLM-VTuber (browser UI); not touched  |
| 12394 | Amadeus hub (this core, `hub.port`)        |
| 12396 | amadeus-hands, Hammerspoon (`hands.url`)   |

## Action format

One JSON object `{"type": ..., ...params}`. Unknown types and bad params are dropped
and audited, never raised. Out-of-range numbers are clamped, long strings truncated,
unknown keys ignored (each noted in the audit).

| type          | params (clamped)                                      | consumers      | from LLM |
|---------------|-------------------------------------------------------|----------------|----------|
| dim           | level 0..0.85, fade_ms 0..5000 (default 1500)         | browser, hands | yes      |
| clear_overlay | none                                                  | browser, hands | yes      |
| crt_off       | none                                                  | browser, hands | no       |
| phone_ring    | call_id (<=32), title (<=40), timeout_s 10..120 (45)  | browser        | no       |
| phone_missed  | call_id, title, at (ISO time)                         | browser        | no       |
| phone_end     | call_id                                               | browser        | no       |
| notify        | text (<=80)                                           | hands          | yes      |
| summon        | state "on"/"off" (#4 summon HUD)                      | browser        | no       |
| motion        | name dismiss/lean/perch/stop (Live2D test motions)    | browser        | no       |

**Sources.** `policy` (code) may use every type. `llm` may only use dim, clear_overlay
and notify, at most 3 per reply, via an optional `actions` list in its JSON output:

    {"should_speak": true, "message": "[neutral] ...", "actions": [{"type": "dim", "level": 0.3}]}

LLM actions run only when the Gatekeeper allowed the batch **and** the line was actually
spoken; otherwise they are audited as `dropped` with a `not spoken: ...` note.

**Audit.** Every action is one line in `data/audit/actions.jsonl` (`paths.actions_audit_file`):
`{ts, source, type, params, status, targets, batch_id, note}`. `targets` maps each consumer
to its result; `status` is `delivered` when all consumers got it, otherwise the first
failure (`no_client`, `hands_unavailable`, `failed: ...`), `dropped` when rejected, or
`accepted` when no consumer is enabled.

## Hub (127.0.0.1:12394)

- `GET /events`: Server-Sent Events. On connect: `event: state` (snapshot), then the
  actions that rebuild it (dim with `fade_ms: 0` or crt_off, ringing call, missed calls).
  After that every action is `event: action` + JSON data. `: heartbeat` every 15 s.
- `GET /state`: `{"overlay": {"level", "crt"}, "ringing", "missed", "hud"}` (`hud` is "on" or "off", default "on").
- `POST /overlay/clear`: built in. Broadcasts clear_overlay and resets the overlay state.
  When hands is enabled the core also clears the Hammerspoon overlay, unless the body is
  `{"source": "hands"}` (the hotkey path, which already cleared it locally).
- `POST /phone/answer {call_id}`: speak the held reminder line (see "Phone call").
- `POST /phone/seen`: clear the missed-call list (lid opened).
- `POST /debug/ring {title, text?}`: test call with a fixed line, no LLM, no Gatekeeper.
  Default text: `[neutral] <title>` + "no jikan yo." in Japanese. Without a browser on
  `/events` it is spoken directly and the reply says `"fallback": "no_phone_client"`.
- `POST /debug/lights {step: 1|2|3|"clear"}`: only the action (dim levels[0] / levels[1],
  crt_off, clear_overlay); no speech, and the nightly lights-out count is not touched.

- `POST /hud/toggle {state?}`: summon HUD (#4). With `state` "on" or "off" it sets that state; with no state it flips. It broadcasts `summon {state}` and answers `{"ok": true, "state": ..., "clients": N}`, where N is the number of browsers on `/events`.
- `POST /debug/motion {name}`: name is dismiss, lean, perch or stop. It broadcasts `motion {name}`; any other name gets 400.

  These six are wired by `amadeus run`; a bare hub answers `404 {"error": "not wired"}`.

Security: bound to 127.0.0.1, non-loopback clients get 403, and requests carrying an
`Origin` header are only accepted from `http://localhost:12393` or `http://127.0.0.1:12393`.
Requests without an `Origin` (curl, the CLI, Hammerspoon) are allowed.

## Hands (127.0.0.1:12396)

`POST /action` with one action -> `200 {"ok": true}`; `GET /ping` -> `{"ok": true, "version": 1}`.
Timeout 1 s. If Hammerspoon is not running, the action is audited as `hands_unavailable`
and Amadeus carries on.

## Lights out (feature #11, `core/lights_out.py`)

Between `lights_out.start` and `end` (local time, `timezone`; may cross midnight), while
The user is active, Amadeus nudges at most 3 times per night, at least `interval_min` apart:

| nudge | speech                                   | action                    |
|-------|------------------------------------------|---------------------------|
| 1     | short "go to bed" line from the LLM      | dim `levels[0]` after it  |
| 2     | same, a bit sharper                      | dim `levels[1]` after it  |
| 3     | none (no LLM call)                       | crt_off                   |

- **Night key** = local date of the evening (`(local time - 12 h).date()`), so 23:50 and
  00:30 are the same night. Windows must not contain noon.
- **Active** = the idle source is not "away" (`sources.idle.threshold_s` without input).
  That is the simplest reliable signal; the front-app source only reports changes after a
  dwell. Without an idle source (not macOS, or disabled) the user counts as active.
- The dim follows the batch whether she spoke or the model chose silence; it is skipped
  (audited `dropped`) when the Gatekeeper blocked the batch.
- **Gatekeeper** owns the count (`data/state/lights_out.json`, survives a restart).
  Nudges bypass quiet hours, the minimum interval, the daily cap and Focus mode; manual
  DND blocks them (and does not use up the count). After nudge 3 the Gatekeeper is
  "quiet for the night": every proactive batch is blocked with reason `quiet_for_night`
  until `end`; user speech is still answered.
- Once `end` has passed for a night that had nudges: one clear_overlay.
- The LLM sees a hint in "Events to judge now": nudge N of 3, be brief, tsundere but caring.

## Phone call (feature #8, `core/phone.py`)

Calendar reminder batches still go through the Gatekeeper and the LLM. When the line is
validated and a browser is connected to `/events`, it is held and the browser rings:

1. `phone_ring {call_id, title, timeout_s}`; the speech log records `ringing` (not counted)
   and the pipeline outcome is `ringing`. LLM actions in that reply are not run.
2. Answer (`POST /phone/answer`): the line is spoken through the normal sink (in a worker
   thread), then `phone_end`; the speech log records `spoke` (the only counted record).
3. No answer within `phone.ring_timeout_s` (checked every tick): `phone_missed {call_id,
   title, at}`, speech log `missed_call` with the message kept, audit entry.
4. No browser on `/events` (or the hub is off): spoken at once as before; audit status
   `no_phone_client`.

## Summon HUD (feature #4, `core/hud.py`)

Demo and trigger only. No timer, pipeline hook or LLM ever sends `summon` or `motion`.

- **Hotkey**: `integrations/hammerspoon/amadeus_summon.lua`, ctrl+alt+cmd+A (falls back to K).
  Each press calls `POST /hud/toggle`. On "on" it opens `http://localhost:12393/` when
  `clients == 0` and otherwise brings the default browser forward. On "off" the page plays
  the power-off. It needs no macOS permission (see the Hammerspoon README).
- **Page** (`amadeus-ui/jarvis/amadeus-hud.js`): `summon on` plays a reverse-CRT power-on and
  shows an "AMADEUS // ONLINE" label for 2 s. `summon off` collapses the picture to a line,
  then a dot, then black, and leaves the page black at 0.96 until the next `summon on`. Click
  and Esc do not clear it. This layer sits below the lights-out overlay. The demo is
  `?jarvis-demo=summon`.
- **State**: the hub keeps `hud`. A browser that connects while it is "off" gets
  `summon {"state": "off", "replay": true}` and goes straight to black with no animation. When
  `hud` is "on", nothing is replayed, because that is the page's normal look.
- `motion` is relayed only (no state). The page module `amadeus-motions.js` plays it.

## Window actions (`window_self`, `dismiss_window`, `window_restore`)

| type | params (clamped) | consumers | llm? |
|------|------------------|-----------|------|
| `window_self` | `op` grow\|shrink\|set\|reset; `scale` 0.5–2 (grow 1.25, shrink 0.8); `w`/`h` 0.3–1 (set); `anchor` center\|left\|right | hands, browser | yes |
| `dismiss_window` | none | hands, browser | yes (gatekept) |
| `window_restore` | none | hands | no (policy/trigger only) |

The context prompt allows `window_self` only when the user asks for a bigger or smaller window, and
`dismiss_window` only when the user explicitly asks to get rid of the current window. Hands does
the moving (see the Hammerspoon README; it needs Accessibility). The page module
`amadeus-ui/jarvis/amadeus-window.js` plays a gesture: JarvisDismiss for dismiss, Happy or
TapBody for grow, and Huff or Shy for shrink. Its demos are `winself` and `dismisswin`. The page
only loads it once a `<script>` tag is added; `index.html` isn't edited here.

Test route: `POST /debug/window {op: grow|shrink|reset|restore|dismiss}`. From the CLI:
`amadeus trigger window grow|shrink|reset|restore` and `amadeus trigger dismiss`.

## Speech intents (`integrations/olv/intent.py`)

The user talks to OLV's own agent, so the OLV bridge also checks each user utterance (typed text
and ASR results both pass through OLV's `process_user_input`, which the bridge wraps) with a
deterministic keyword matcher, with no extra LLM call. A match is sent in a background thread
(1 s timeouts) to `POST /intent/action` on the hub; if the hub is down, it goes straight to
hands `POST /action`. The reply from the character is not changed.

| say this (EN / ZH / JA) | action |
|---|---|
| "bigger", "make it bigger" / da yi dian, fang da / ookiku | `window_self grow` |
| "smaller" / xiao yi dian, suo xiao / chiisaku | `window_self shrink` |
| "reset your size" / huifu daxiao | `window_self reset` |
| "push this window away", "dismiss this window" / tui kai, hui zou | `dismiss_window` |
| "bring it back" / na hui lai, na hui | `window_restore` |
| "turn the lights back on", "undim" / liang hui lai, liang yi dian, tiao liang / akaruku | `clear_overlay` + `POST /lights/snooze {minutes: 60}` |

(ZH/JA shown in pinyin/romaji; the matcher uses the characters, see `intent.py`.)
Generic words ("bigger", "push", da yi dian) only count in short utterances (6 words / 8
characters) or with a window/screen word; anything about volume or font, and negations
("don't ...", bu yao, bie), never match.

- `POST /intent/action {type, ...}`: only `window_self`, `dismiss_window`, `window_restore`,
  `clear_overlay`; validated like any action and audited with source `speech` (others: 403).
- `POST /lights/snooze {minutes}` (1-720, default 60): clears the overlay and suppresses
  lights-out nudges until then; stored as `snooze_until` in `data/state/lights_out.json`.

## Config

    paths:
      actions_audit_file: data/audit/actions.jsonl
      state_dir: data/state                      # lights_out.json
    hub:   {enabled: true, port: 12394, heartbeat_s: 15}
    hands: {enabled: true, url: http://127.0.0.1:12396, timeout_s: 1}
    lights_out:
      enabled: true
      start: "01:00"
      end: "07:00"
      interval_min: 20
      levels: [0.3, 0.55]
      require_active: true
    phone: {enabled: true, ring_timeout_s: 45}  # 10..120

## Try it

    uv run amadeus run --console          # prints "Hub listening on http://127.0.0.1:12394"
    curl -N http://127.0.0.1:12394/events # second terminal: watch the stream (counts as a browser)
    curl http://127.0.0.1:12394/state
    uv run amadeus trigger ring --title "Physics lecture"
    curl -X POST http://127.0.0.1:12394/phone/answer -d '{"call_id": "<call_id from the ring>"}'
    uv run amadeus trigger lights --step 1    # also --step 2, --step 3, --step clear
    curl -X POST http://127.0.0.1:12394/overlay/clear
    curl -X POST http://127.0.0.1:12394/phone/seen
    uv run amadeus trigger summon             # flip; or --state on / --state off
    uv run amadeus trigger motion lean        # dismiss | lean | perch | stop
    tail -f data/audit/actions.jsonl data/logs/$(date +%F).jsonl

`amadeus trigger` prints the hub's reply; it exits 1 if the hub is not running.
Let a test ring time out (45 s) to see `phone_missed` and a `missed_call` log line.

**A real calendar reminder.** Point `calendar.stub_file` at a JSON list and add an entry
that starts 11 minutes from now (with the default `lead_times_min: [10]` it rings about a
minute after `amadeus run` starts, once the debounce window has passed):

    # config/amadeus.yaml
    calendar:
      stub_file: data/calendar.json

    # data/calendar.json (times in your local offset)
    [{"id": "phys-1", "title": "Physics lecture",
      "start": "2026-12-03T14:11:00+00:00", "end": "2026-12-03T15:00:00+00:00"}]

**Lights out without waiting for 01:00.** Set `lights_out.start` to a minute from now and
`end` a few hours later (and `interval_min: 1`) in a copy kept in `config/` (relative
paths resolve from the config file's parent directory), e.g. `config/night-test.yaml`,
then run `uv run amadeus --config config/night-test.yaml run --console`; `data/state/lights_out.json` shows the count.
Delete that file to reset the night.
