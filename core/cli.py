"""Command line: `amadeus run | simulate | trigger | check-config | render-persona` (or `python -m core`)."""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import threading
import time
from collections.abc import Sequence
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from core.actions import HUD_STATES, MOTIONS, Action, ActionDispatcher, ActionTarget
from core.agenda import calendar_from_config, register_agenda
from core.app import FROM_CONFIG, Runtime, build_dispatcher, build_pipeline
from core.hub import Hub, post_to_hub
from core.clock import Clock, FakeClock, SystemClock
from core.config import DEFAULT_CONFIG_PATH, AmadeusConfig, load_config
from core.corelog import core_log
from core.debounce import Debouncer
from core.dialogue.service import build_dialogue_service, plugin_manager
from core.hub_auth import HubAuth, read_token
from core.keys import ensure_key
from core.onboarding import Onboarding
from core.plugins.api import PluginApi
from core.plugins.loader import default_pipeline_persona
from core.voice.service import build_voice_service
from core.voice_bridge import VoiceBridge
from core.events import CalendarPoller, CalendarSource, Event, StubCalendar, TimerSource, UserSpeechSource
from core.llm.base import ChatMessage, LLMClient, LLMError, LLMResponse
from core.llm.factory import ConfigError, MissingAPIKeyError, build_llm, is_placeholder, load_llm_config
from core.llm.fake import FakeLLM
from core.persona import load_persona, render_prompt, write_prompt
from core.mac_sources import FrontAppSource, IdleSource
from core.hud import HudController
from core.lights_out import LightsOutPolicy, speech_action_route
from core.phone import PhoneCallCoordinator
from core.pipeline import ConsoleSink, Outcome, OutputSink, Pipeline
from core.search import SearchService
from core.shortcuts import ShortcutRunner
from core.lock import LockFlow
from core.memory import MemoryFlow, MemoryStore, memory_dir
from core.study import StudyMode
from core.debounce import EventBatch
from core.validation import OutputValidator

DEFAULT_FAKE_REPLY = '{"should_speak": true, "message": "[neutral] Noted. I will keep an eye on it."}'


class _ScriptedSpeech:
    """Pushes scripted utterances into a UserSpeechSource when their time comes."""

    def __init__(self, source: UserSpeechSource, items: list[dict[str, Any]]) -> None:
        self.source = source
        self.items = sorted(items, key=lambda i: i["at"])

    def tick(self) -> list[Event]:
        now = self.source.clock.now()
        while self.items and datetime.fromisoformat(self.items[0]["at"]) <= now:
            self.source.push(self.items.pop(0)["text"])
        return self.source.tick()


def _simulation_config(cfg: AmadeusConfig, data_dir: Path) -> AmadeusConfig:
    paths = cfg.paths.model_copy(
        update={
            "data_dir": str(data_dir),
            "today_file": str(data_dir / "today.json"),
            "log_dir": str(data_dir / "logs"),
            "audit_file": str(data_dir / "audit" / "llm_usage.jsonl"),
            "actions_audit_file": str(data_dir / "audit" / "actions.jsonl"),
            "state_dir": str(data_dir / "state"),
            "persona_dir": str(cfg.resolve(cfg.paths.persona_dir)) if cfg.paths.persona_dir else None,
        }
    )
    return cfg.model_copy(update={"paths": paths})


def _fake_llm(scenario: dict[str, Any]) -> FakeLLM:
    def default(_: list[ChatMessage]) -> str:
        return DEFAULT_FAKE_REPLY

    return FakeLLM(script=list(scenario.get("fake_responses", [])), default=default)


def cmd_simulate(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    scenario = json.loads(Path(args.events).read_text(encoding="utf-8"))
    data_dir = Path(args.data_dir) if args.data_dir else Path(tempfile.mkdtemp(prefix="amadeus-sim-"))
    cfg = _simulation_config(cfg, data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)
    if "today" in scenario:
        (data_dir / "today.json").write_text(json.dumps(scenario["today"], indent=2), encoding="utf-8")

    llm: LLMClient
    if args.llm == "fake":
        llm = _fake_llm(scenario)
    else:
        try:
            llm = build_llm(load_llm_config(cfg.resolve(cfg.llm.config_file)))
        except ConfigError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2

    clock = FakeClock(datetime.fromisoformat(scenario["start"]))
    end = datetime.fromisoformat(scenario["end"])
    step = timedelta(seconds=float(scenario.get("tick_s", 15)))

    stub = StubCalendar.from_dicts(scenario.get("calendar", []))
    pipeline = build_pipeline(cfg, llm, clock, ConsoleSink(prefix="    Amadeus> "), calendar=stub)
    poller = CalendarPoller(
        stub,
        clock,
        lead_times_min=cfg.calendar.lead_times_min,
        interval_s=cfg.calendar.poll_interval_s,
    )
    timers = TimerSource(clock)
    for t in scenario.get("timers", []):
        timers.once(datetime.fromisoformat(t["at"]), t["label"])
    speech = _ScriptedSpeech(UserSpeechSource(clock), scenario.get("speech", []))
    debouncer = Debouncer(clock, window_s=cfg.debounce.window_s, max_wait_s=cfg.debounce.max_wait_s)
    runtime = Runtime([poller, timers, speech], debouncer, pipeline)
    state_changes = sorted(scenario.get("state", []), key=lambda s: s["at"])

    print(f"Simulating {scenario['start']} -> {scenario['end']} (llm={llm.provider}, data={data_dir})")
    while clock.now() <= end:
        while state_changes and datetime.fromisoformat(state_changes[0]["at"]) <= clock.now():
            change = state_changes.pop(0)
            for key in ("manual_dnd", "focus_mode"):
                if key in change:
                    setattr(pipeline.gatekeeper.state, key, bool(change[key]))
                    print(f"[{_local(clock.now(), cfg)}] state: {key}={change[key]}")
        for result in runtime.tick():
            detail = "" if result.outcome in (Outcome.SPOKE, Outcome.BLOCKED) else (result.error or "")
            print(f"[{_local(clock.now(), cfg)}] {result.outcome.value:<17} {result.decision.reason_text:<24} {detail}")
        clock.advance(step.total_seconds())
    for batch in debouncer.flush():
        result = pipeline.handle(batch)
        print(f"[{_local(clock.now(), cfg)}] {result.outcome.value} (flush) {result.error or result.message}")
    spoke = sum(1 for r in runtime.results if r.outcome is Outcome.SPOKE)
    print(f"Done: {len(runtime.results)} batches, {spoke} spoken. Logs in {data_dir / 'logs'}")
    return 0


def build_live_sources(
    cfg: AmadeusConfig, clock: Clock, *, platform: str = sys.platform, calendar: CalendarSource | None | object = FROM_CONFIG,
) -> list[Any]:  # fmt: skip
    """Real event sources for `amadeus run`: calendar (stub or Amadeus.app snapshot, if configured) + macOS activity."""
    sources: list[Any] = []
    if calendar is FROM_CONFIG:
        calendar = calendar_from_config(cfg)
    if calendar is not None:
        sources.append(
            CalendarPoller(
                calendar, clock,  # type: ignore[arg-type]
                lead_times_min=cfg.calendar.lead_times_min, interval_s=cfg.calendar.poll_interval_s,
            )
        )  # fmt: skip
    if platform != "darwin":
        print("warning: macOS activity sources are disabled on this platform", file=sys.stderr)
        return sources
    fa, idle = cfg.sources.front_app, cfg.sources.idle
    if fa.enabled:
        sources.append(
            FrontAppSource(
                clock, interval_s=fa.poll_interval_s, dwell_s=fa.dwell_s,
                include_window_titles=fa.include_window_titles,
                emit_on_title_change=fa.emit_on_title_change, ignore_apps=fa.ignore_apps,
            )
        )  # fmt: skip
    if idle.enabled:
        sources.append(IdleSource(clock, interval_s=idle.poll_interval_s, threshold_s=idle.threshold_s))
    return sources


class NoKeyLLM:
    """Stands in for the model until there is an API key (`run --allow-missing-key`): every call fails, and a failed call
    means silence. The hub, the board and the settings work, so a first launch without a key is not a crash."""

    provider, model = "none", "no-api-key"

    def __init__(self, why: str) -> None:
        self.why = why

    def complete(self, messages: list[ChatMessage], *, json_mode: bool = True, max_tokens: int = 400,
                 temperature: float | None = None) -> LLMResponse:  # fmt: skip
        raise LLMError(self.why)


def _configured_llm(cfg: AmadeusConfig, *, allow_missing_key: bool) -> LLMClient:
    llm_cfg = load_llm_config(cfg.resolve(cfg.llm.config_file))
    if not allow_missing_key:
        return build_llm(llm_cfg)
    ensure_key(llm_cfg.providers[llm_cfg.active].key_env)
    try:
        return build_llm(llm_cfg)
    except MissingAPIKeyError as exc:
        print(f"warning: {exc}; running without a model until it is set")
        return NoKeyLLM(str(exc))


def cmd_run(
    args: argparse.Namespace,
    *,
    sleep: Any = time.sleep,
    clock: Clock | None = None,
    sources: list[Any] | None = None,
    sink: OutputSink | None = None,
    llm: LLMClient | None = None,
) -> int:
    """Live loop: real clock, macOS activity sources, output to core voice (or the console)."""
    cfg = load_config(args.config)
    # COREHEALTH: output also to data/logs/core.log (rotating); `kill -USR1 <pid>` dumps all stacks there.
    with core_log(cfg.resolve(cfg.paths.log_dir)):
        return _run(cfg, args, sleep=sleep, clock=clock, sources=sources, sink=sink, llm=llm)


def _run(
    cfg: AmadeusConfig, args: argparse.Namespace, *, sleep: Any, clock: Clock | None,
    sources: list[Any] | None, sink: OutputSink | None, llm: LLMClient | None,
) -> int:  # fmt: skip
    clock = clock or SystemClock()
    if llm is None:
        if args.llm == "fake":
            llm = FakeLLM(default=DEFAULT_FAKE_REPLY)
        else:
            try:
                llm = _configured_llm(cfg, allow_missing_key=getattr(args, "allow_missing_key", False))
            except ConfigError as exc:
                print(f"error: {exc}", file=sys.stderr)
                return 2
    if sink is None:
        sink = ConsoleSink()
    from core import language, tone

    tone.configure(cfg.resolve(cfg.paths.state_dir) / "tone.json")
    # LANG: voice / subtitle language (the app pushes its setting; the last value is kept here across restarts)
    prefs = language.configure(cfg.resolve(cfg.paths.state_dir) / "language.json")
    print(f"lang: voice {prefs.voice}, subtitle {prefs.subtitle}")
    voice_sink = None
    if not args.console:
        from core.voice.say import VoiceSink

        sink = voice_sink = VoiceSink(sink)
    hub = start_hub(cfg)
    screen = None
    targets: list[ActionTarget] = [hub] if hub is not None else []
    if sys.platform == "darwin":
        from core.desktop_actions import DesktopActions

        targets.append(DesktopActions())
    dispatcher = build_dispatcher(cfg, clock, targets)
    try:
        calendar = calendar_from_config(cfg)  # one instance: reminders, proactive context, /context/today
        plugins = plugin_manager(cfg, lambda: True, print)  # the dialogue service sets when a switch may happen
        pipeline = build_pipeline(cfg, llm, clock, sink, dispatcher=dispatcher, calendar=calendar, plugins=plugins)
        if args.dnd:
            pipeline.gatekeeper.state.manual_dnd = True
        if sources is None:
            sources = build_live_sources(cfg, clock, calendar=calendar)
        if hub is not None:
            Onboarding.from_config(cfg).register(hub)  # /settings/onboarding; looks for earlier use before the rest writes files
            register_agenda(hub, cfg, calendar, clock)  # AMA-20: GET /context/today, POST /task/done
        phone, lights = wire_features(cfg, clock, pipeline, dispatcher, hub, sources, plugins)
        if hub is not None:
            HudController(hub, dispatcher).register(hub)  # #4 summon HUD + test motions (trigger only)
            study = wire_study_and_search(cfg, clock, pipeline, dispatcher, hub, sink)  # AMA-22 M1
            wire_briefing(cfg, clock, calendar, getattr(study, "lock_flow", None))  # BRIEF13 daily briefing call
            flow = None
            if cfg.memory.enabled:  # MEM phase A: long-term memory (data/memory, gitignored)
                flow = wire_memory(cfg, clock, llm, dispatcher, hub)
            # CORE83S3: start_study_lock -> LockFlow; fixed lines (memory outcome) through the raw sink.
            screen = wire_screen(cfg, clock, dispatcher, hub, study)  # SCREEN: Freefall sidecar (started on first task)
            dialogue = build_dialogue_service(cfg, clock, hub, dispatcher, memory=flow,
                                              lock=getattr(study, "lock_flow", None),
                                              speak=getattr(study, "raw_speak", None), screen=screen,
                                              plugins=plugins).register(hub)  # fmt: skip
            PluginApi.from_config(cfg, plugins).register(hub)  # /plugins/*, /plugin-assets/*
            ask = wire_select_ask(cfg, clock, hub, dialogue, screen)  # SELECT-ASK: /api/select-ask/*, /api/stuck-points
            wire_review_cards(cfg, clock, hub, study, dialogue, ask)  # REVIEW CARDS: /api/review/*
            bridge = VoiceBridge().register(hub)  # UI84S2: /voice/state, /voice/asr, /voice/mic, /formula -> SSE
            vsvc = build_voice_service(cfg, hub, relay=bridge, dialogue=dialogue, warm=True,
                                       sink=voice_sink)  # V85S1: bind the sink to the core voice
            if ask is not None:  # SELECT-ASK V2: an answer asked for by voice is spoken by the core voice
                ask.bind_voice(getattr(vsvc, "streamer", None), getattr(dialogue, "loop", None))
            wire_speculative(screen, bridge, vsvc)  # NATIVE2: partial transcripts -> screen precheck(partial)
        debouncer = Debouncer(clock, window_s=cfg.debounce.window_s, max_wait_s=cfg.debounce.max_wait_s)
        runtime = Runtime([*sources, lights, phone], debouncer, pipeline, after_batch=[lights.after_batch])
        names = ", ".join(type(s).__name__ for s in sources) or "none"
        print(f"Amadeus running (llm={llm.provider}/{llm.model}, sources={names}). Ctrl+C to stop.")
        ticks = 0
        try:
            while args.max_ticks is None or ticks < args.max_ticks:
                for result in runtime.tick():
                    shown = (Outcome.SPOKE, Outcome.RINGING)
                    detail = result.message if result.outcome in shown else (result.error or "")
                    print(f"[{_local(clock.now(), cfg)}] {result.outcome.value:<17} {result.decision.reason_text:<24} {detail}")
                ticks += 1
                sleep(cfg.run.tick_s)
        except KeyboardInterrupt:
            print("stopped")
    finally:
        if screen is not None:
            screen.shutdown()  # SCREEN: kill the sidecar process group with the core
        from core.llm.providers.local_worker import shutdown_all

        shutdown_all()  # the teaching CLIs (also at exit; their guard ends them when the core is killed)
        if hub is not None:
            hub.stop()
    return 0


def wire_speculative(screen: Any, bridge: Any, voice: Any) -> Any:
    """NATIVE2: partial ASR transcripts (the /voice/asr relay) feed the screen Decider's pre-check, debounced.
    Safe when screen control is off (the feed checks on every partial) or there is no screen at all."""
    if screen is None or not hasattr(screen, "speculative_feed"):
        return None
    feed = screen.speculative_feed()
    if bridge is not None and hasattr(bridge, "add_transcript_sink"):
        bridge.add_transcript_sink(feed.feed)
    if voice is not None and hasattr(voice, "on_transcript"):
        voice.on_transcript = feed.feed
    return feed


def wire_select_ask(cfg: AmadeusConfig, clock: Clock, hub: Hub, dialogue: Any, screen: Any) -> Any:
    """SELECT-ASK: drag a box on the screen and ask about it (core/select_ask.py)."""
    from core.select_ask import install

    try:
        return install(cfg, clock, hub, dialogue, screen)
    except Exception as exc:  # noqa: BLE001 - never stops the core
        print(f"select ask: not set up ({type(exc).__name__})")
        return None


def wire_review_cards(cfg: AmadeusConfig, clock: Clock, hub: Hub, study: Any, dialogue: Any, ask: Any = None) -> Any:
    """REVIEW CARDS: spaced repetition of stuck points, problems, board steps and Anki cards (core/review_cards.py), and the curriculum topic
    of each of them, of the saved questions (`ask`) and of the study sessions (core/topic_links.py)."""
    from core.anki_routes import AnkiImportRoutes, AnkiRoutes
    from core.review_cards import ReviewCards
    from core.stuck_points import StuckPointStore

    points = StuckPointStore(cfg.resolve(cfg.select_ask.stuck_points_path))
    state_dir = cfg.resolve(cfg.paths.state_dir)
    anki = AnkiRoutes(state_dir).register(hub)
    room, curriculum = getattr(study, "room", None), getattr(dialogue, "curriculum", None)
    cards = ReviewCards(state_dir, points, clock, on_save=anki.request_auto_sync, room=room, curriculum=curriculum,
                        boards=getattr(getattr(dialogue, "board", None), "store", None))  # fmt: skip
    AnkiImportRoutes(cards, state_dir).register(hub)
    if curriculum is not None:
        links = wire_topic_links(state_dir / "topic_links.json", hub, cards, room, dialogue)
        for part in (cards, room, ask):
            if part is not None:
                part.links = links
        links.start()
    return cards.register(hub)


def wire_topic_links(path: Path, hub: Hub, cards: Any, room: Any, dialogue: Any) -> Any:
    """TOPIC LINKS: the chat model finds the topic of a record in the background, while no dialogue turn runs."""
    from core.topic_links import TopicLinks, of_card, of_point, of_session

    def records() -> list[dict[str, Any]]:
        sessions = room.sessions.list() if room is not None else []
        return [*(of_point(p) for p in cards.points.list() if p.get("id")), *(of_card(c) for c in cards.store.list() if c.get("ref")),
                *(of_session(s) for s in sessions if s.get("id"))]  # fmt: skip

    def loop() -> Any:
        return getattr(dialogue, "loop", None)

    def usage(*call: Any) -> None:
        if sink := getattr(loop(), "usage_sink", None):
            sink(*call)

    def active() -> str | None:
        now = room.active() if room is not None else None
        return ((now or {}).get("topic") or {}).get("curriculum_id")

    return TopicLinks(path, cards.curriculum.store, records, llm=lambda: getattr(loop(), "llm", None), idle=dialogue.is_idle, usage=usage,
                      active=active, publish=hub.publish)  # fmt: skip


def wire_screen(cfg: AmadeusConfig, clock: Clock, dispatcher: ActionDispatcher, hub: Hub, study: Any) -> Any:
    """SCREEN: screen control (core/screen.py). Nothing is started until the first screen task."""
    from core.screen import build_screen

    try:
        return build_screen(cfg, audit=dispatcher.audit, clock=clock, lock=getattr(study, "lock_flow", None), hub=hub,
                            speak=getattr(study, "raw_speak", None), state_dir=cfg.resolve(cfg.paths.state_dir),
                            base_dir=cfg.base_dir, log_dir=cfg.resolve(cfg.paths.log_dir))  # fmt: skip
    except Exception as exc:  # noqa: BLE001 - screen control never stops the core
        print(f"screen: not set up ({type(exc).__name__})")
        return None


def wire_features(
    cfg: AmadeusConfig, clock: Clock, pipeline: Pipeline, dispatcher: ActionDispatcher,
    hub: Hub | None, sources: list[Any], plugins: Any = None,
) -> tuple[PhoneCallCoordinator, LightsOutPolicy]:  # fmt: skip
    """Phone calls (#8) wrap the pipeline's sink; lights out (#11) reads the IdleSource's away flag. Both need an active
    plugin that may do so (`plugins`; None = no limit): without one nobody rings, nudges or turns the screen off."""

    def may(capability: str) -> bool:
        return plugins is None or plugins.allowed(capability)

    phone = PhoneCallCoordinator(
        pipeline.sink, hub, dispatcher, pipeline.log, clock, cfg.tz,
        timeout_s=cfg.phone.ring_timeout_s, enabled=cfg.phone.enabled, allowed=lambda: may("calls"),
    )  # fmt: skip
    pipeline.sink = phone
    idle = next((s for s in sources if isinstance(s, IdleSource)), None)
    lights = LightsOutPolicy(
        cfg.lights_out, pipeline.gatekeeper, dispatcher, clock, cfg.tz,
        is_active=(lambda: not idle.away) if idle is not None else None, allowed=lambda: may("idle_opener"),
    )  # fmt: skip
    if hub is not None:
        phone.register(hub)
        lights.register(hub)
        hub.on("intent/action", speech_action_route(dispatcher))  # spoken window actions
    return phone, lights


def wire_study_and_search(
    cfg: AmadeusConfig, clock: Clock, pipeline: Pipeline, dispatcher: ActionDispatcher, hub: Hub, sink: OutputSink,
) -> StudyMode:  # fmt: skip
    """AMA-22 M1: POST /study/{enter,exit,sleep}, GET /study/status, GET /search?q=.

    The window shrink goes to the hub only (Amadeus.app resizes its companion window); a
    failed shortcut is said through the raw sink (not the Gatekeeper: it answers the user)."""
    st = cfg.study
    names = tuple(n for n in (st.shortcuts.bundled, st.shortcuts.study, st.shortcuts.exit, st.shortcuts.sleep) if n)
    runner = ShortcutRunner(names, timeout_s=st.timeout_s, kill_grace_s=st.kill_grace_s, shortcuts_bin=st.shortcuts_bin)
    hub_only = ActionDispatcher([hub], dispatcher.audit, clock)

    def speak(text: str) -> None:
        now = clock.now()
        sink.emit(text, batch=EventBatch((), now, now))

    def broadcast(action: dict) -> None:
        # "study" is a hint for Amadeus.app (re-offer the import); it is not a hands action.
        if isinstance(action, dict) and action.get("type") == "study":
            hub.broadcast(action)
            return
        hub_only.submit([action], "policy")

    study = StudyMode(
        st, pipeline.gatekeeper, cfg.resolve(cfg.paths.state_dir) / "study.json", runner=runner,
        audit=dispatcher.audit, clock=clock, speak=speak, broadcast=broadcast,
    )  # fmt: skip
    study.register(hub)
    # LOCK1: the study lock card (Amadeus.app + root helper); fixed lines go through the raw sink like
    # the study failure lines, the SSE hints (lock_card, lock_voice_confirm, ...) straight to the hub.
    from core.lock import LockHelperClient
    from core.stuck_points import StuckPointStore
    from core.study_room import StudyRoom

    lock = LockFlow(study, dispatcher.audit, clock, cfg.tz, broadcast=hub.broadcast, speak=speak, helper=LockHelperClient(),
                    blocklist_paths=[Path(cfg.screen.blocklist_file).expanduser(),
                                     Path.home() / "Developer" / "amadeus-app" / "blocklist.yaml"])  # fmt: skip
    lock.register(hub)
    StudyRoom(study, lock, cfg.resolve(cfg.paths.state_dir), StuckPointStore(cfg.resolve(cfg.select_ask.stuck_points_path)),
              publish=hub.publish).register(hub)  # fmt: skip
    # CORE83S3: the core dialogue's start_study_lock tool and fixed lines use this flow and sink.
    study.lock_flow, study.raw_speak = lock, speak  # type: ignore[attr-defined]
    if study.mode != "off":
        print(f"Study state restored: {study.mode} (proactive speech blocked by Focus)")
    if cfg.search.enabled:
        SearchService(timeout_s=cfg.search.timeout_s, max_results=cfg.search.max_results,
                      cache_ttl_s=cfg.search.cache_ttl_s).register(hub)  # fmt: skip
    return study


def wire_briefing(cfg: AmadeusConfig, clock: Clock, calendar: CalendarSource | None, lock: Any) -> None:
    """BRIEF13: the daily briefing call's note (calendar, today.json, memory plans) is built at answer time."""
    if lock is None:
        return
    from core.briefing import Briefing

    lock.briefing = Briefing(clock=clock, tz=cfg.tz, calendar=calendar,
                             today_file=cfg.resolve(cfg.paths.today_file), memory_root=memory_dir(cfg))  # fmt: skip


def wire_memory(cfg: AmadeusConfig, clock: Clock, llm: LLMClient, dispatcher: ActionDispatcher, hub: Hub) -> MemoryFlow:
    store = MemoryStore(memory_dir(cfg), max_bytes=cfg.memory.max_file_bytes, log=print)
    store.ensure()
    flow = MemoryFlow(store, dispatcher.audit, clock, cfg.tz, llm=llm, quiet_s=cfg.memory.quiet_seconds,
                      summary_hour=cfg.memory.summary_hour, log=print).register(hub)  # fmt: skip
    flow.start()
    print(f"Memory: {store.root} (quiet {int(cfg.memory.quiet_seconds)} s, daily summary after {cfg.memory.summary_hour:02d}:00)")
    return flow


def hub_token_file(cfg: AmadeusConfig) -> Path:
    return Path(cfg.hub.token_file).expanduser() if cfg.hub.token_file else cfg.resolve(cfg.paths.state_dir) / "hub-token"


def start_hub(cfg: AmadeusConfig) -> Hub | None:
    hub: Hub | None = None
    if cfg.hub.enabled:
        try:
            auth = HubAuth(mode=cfg.hub.client_auth)
            hub = Hub(cfg.hub.port, heartbeat_s=cfg.hub.heartbeat_s, auth=auth).start()
            # after the bind: a second core that does not get the port must not replace the secret of the first
            try:
                auth.write(hub_token_file(cfg))
            except OSError as exc:
                print(f"warning: hub token not written ({type(exc).__name__}); only /ui pages can call the hub")
            print(f"Hub listening on {hub.url} (SSE /events, state /state)")
            if cfg.ui.renderer == "app":  # UI84S1 gate: serve the bundled app
                # a packaged app keeps its pages in the app and its config elsewhere; it says where they are at each start
                hub.serve_ui(cfg.resolve(os.environ.get("AMADEUS_UI_DIR") or cfg.ui.bundle_dir))
                print(f"UI: app-native bundle at {hub.url}/ui/")
        except OSError as exc:
            print(f"warning: hub disabled, cannot bind 127.0.0.1:{cfg.hub.port} ({type(exc).__name__}: {exc})")
    return hub


def cmd_trigger(args: argparse.Namespace) -> int:
    """POST a local test (no LLM) to the running hub's /debug routes and print the reply."""
    cfg = load_config(args.config)
    base = args.hub_url or f"http://127.0.0.1:{cfg.hub.port}"
    if args.trigger_command == "ring":
        route, body = "debug/ring", {"title": args.title, **({"text": args.text} if args.text else {})}
    elif args.trigger_command == "summon":
        route, body = "hud/toggle", ({"state": args.state} if args.state else {})
    elif args.trigger_command == "motion":
        route, body = "debug/motion", {"name": args.name}
    elif args.trigger_command == "window":
        route, body = "debug/window", {"op": args.op}
    elif args.trigger_command == "dismiss":
        route, body = "debug/window", {"op": "dismiss"}
    else:
        route, body = "debug/lights", {"step": args.step if args.step == "clear" else int(args.step)}
    # the secret goes to this Mac only, whatever --hub-url says
    token = read_token(hub_token_file(cfg)) if urlsplit(base).hostname in ("127.0.0.1", "localhost") else None
    try:
        code, payload = post_to_hub(base, route, body, token=token)
    except OSError as exc:
        print(f"error: hub not reachable at {base} ({type(exc).__name__}); is `amadeus run` running?", file=sys.stderr)
        return 1
    print(f"HTTP {code} {json.dumps(payload, ensure_ascii=False)}")
    return 0 if 200 <= code < 300 else 1


def _local(dt: datetime, cfg: AmadeusConfig) -> str:
    return dt.astimezone(cfg.tz).strftime("%H:%M:%S")


def cmd_check_config(args: argparse.Namespace) -> int:
    problems: list[str] = []
    warnings: list[str] = []
    try:
        cfg = load_config(args.config)
        print(f"amadeus.yaml OK (timezone={cfg.timezone}, reply_language={cfg.context.reply_language})")
    except (OSError, ValueError) as exc:
        print(f"amadeus.yaml INVALID: {exc}")
        return 1
    try:
        folder = cfg.paths.persona_dir
        persona = load_persona(cfg.resolve(folder)) if folder else default_pipeline_persona(cfg)
        validator = OutputValidator(persona.meta.emotion_tags, max_sentences=cfg.validation.max_sentences)
        bad = [s.id for s in persona.few_shots if not validator.validate(s.assistant_turn()).ok]
        if bad:
            problems.append(f"few-shots failing validation: {', '.join(bad)}")
        print(f"persona OK ({persona.meta.name}, {len(persona.few_shots)} few-shots)")
    except (OSError, ValueError) as exc:
        problems.append(f"persona: {exc}")
    try:
        llm_cfg = load_llm_config(cfg.resolve(cfg.llm.config_file))
        active = llm_cfg.providers[llm_cfg.active]
        print(f"llm.yaml OK (active={llm_cfg.active}, model={active.model}, key_env={active.key_env})")
        if is_placeholder(active.model):
            warnings.append(f"model id for '{llm_cfg.active}' is a placeholder; pin it before real use")
        if not os.environ.get(active.key_env):
            warnings.append(f"environment variable {active.key_env} is not set")
    except (OSError, ConfigError) as exc:
        problems.append(f"llm.yaml: {exc}")
    for w in warnings:
        print(f"warning: {w}")
    for p in problems:
        print(f"error: {p}")
    return 1 if problems else 0


def cmd_render_persona(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    folder = args.persona_dir or (cfg.resolve(cfg.paths.persona_dir) if cfg.paths.persona_dir else None)
    if folder is None:
        print("error: no persona folder (pass --persona-dir, or set paths.persona_dir)", file=sys.stderr)
        return 2
    persona = load_persona(folder)
    if args.stdout:
        sys.stdout.write(render_prompt(persona, args.language))
        return 0
    path = write_prompt(persona, args.out, args.language)
    print(f"wrote {path}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="amadeus", description="Amadeus core tools")
    parser.add_argument("--config", default=str(DEFAULT_CONFIG_PATH), help="path to amadeus.yaml")
    sub = parser.add_subparsers(dest="command", required=True)

    sim = sub.add_parser("simulate", help="dry-run a scenario of events through the pipeline")
    sim.add_argument("--events", required=True, help="scenario JSON (see examples/events-demo.json)")
    sim.add_argument("--llm", choices=["fake", "configured"], default="fake")
    sim.add_argument("--data-dir", help="where to write logs (default: a fresh temp dir)")
    sim.set_defaults(func=cmd_simulate)

    chk = sub.add_parser("check-config", help="validate config, persona and LLM settings")
    chk.set_defaults(func=cmd_check_config)

    run = sub.add_parser("run", help="live loop: macOS activity -> pipeline -> voice and page")
    run.add_argument("--llm", choices=["fake", "configured"], default="configured")
    run.add_argument("--console", action="store_true", help="print lines instead of speaking them")
    run.add_argument("--dnd", action="store_true", help="start with manual do-not-disturb on")
    run.add_argument("--allow-missing-key", action="store_true", help="start without a model when its API key is not set")
    run.add_argument("--max-ticks", type=int, default=None, help=argparse.SUPPRESS)
    run.set_defaults(func=cmd_run)

    trig = sub.add_parser("trigger", help="ask the running hub for a local test (no LLM)")
    trig.add_argument("--hub-url", help="default: http://127.0.0.1:<hub.port>")
    trig_sub = trig.add_subparsers(dest="trigger_command", required=True)
    ring = trig_sub.add_parser("ring", help="test phone call")
    ring.add_argument("--title", required=True)
    ring.add_argument("--text", help="line spoken on answer (default: a short Japanese 'it is time for <title>' line)")
    lights = trig_sub.add_parser("lights", help="test a lights-out step")
    lights.add_argument("--step", required=True, choices=["1", "2", "3", "clear"])
    summon = trig_sub.add_parser("summon", help="toggle the summon HUD (power-on / power-off in the browser)")
    summon.add_argument("--state", choices=list(HUD_STATES), help="set instead of flip")
    motion = trig_sub.add_parser("motion", help="play a Live2D test motion in the browser")
    motion.add_argument("name", choices=list(MOTIONS))
    window = trig_sub.add_parser("window", help="resize the Amadeus window, or restore the dismissed window")
    window.add_argument("op", choices=["grow", "shrink", "reset", "restore"])
    trig_sub.add_parser("dismiss", help="slide the frontmost other window off to the left")
    trig.set_defaults(func=cmd_trigger)

    ren = sub.add_parser("render-persona", help="regenerate persona/<name>/persona_prompt.txt")
    ren.add_argument("--persona-dir", help="persona folder (default: paths.persona_dir in amadeus.yaml)")
    ren.add_argument("--out", help="output path (default: inside the persona dir)")
    ren.add_argument("--language", help="override reply_language (default: persona.yaml)")
    ren.add_argument("--stdout", action="store_true")
    ren.set_defaults(func=cmd_render_persona)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
