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

from core.actions import HUD_STATES, MOTIONS, Action, ActionDispatcher, ActionTarget
from core.agenda import calendar_from_config, register_agenda
from core.app import FROM_CONFIG, Runtime, build_dispatcher, build_pipeline
from core.hands import HandsClient
from core.hub import Hub, post_to_hub
from core.clock import Clock, FakeClock, SystemClock
from core.config import DEFAULT_CONFIG_PATH, AmadeusConfig, load_config
from core.corelog import core_log
from core.debounce import Debouncer
from core.events import CalendarPoller, CalendarSource, Event, StubCalendar, TimerSource, UserSpeechSource
from core.llm.base import ChatMessage, LLMClient
from core.llm.factory import ConfigError, build_llm, is_placeholder, load_llm_config
from core.llm.fake import FakeLLM
from core.tts_switch import TTSSwitchError, switch_tts
from core.persona import load_persona, render_olv_prompt, write_olv_prompt
from core.mac_sources import FrontAppSource, IdleSource
from core.olv_sink import OLVSink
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
            "persona_dir": str(cfg.resolve(cfg.paths.persona_dir)),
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
    fa, idle = cfg.sources.front_app, cfg.sources.idle
    if platform == "win32":
        from core.win_sources import build_win_front_app_source, build_win_idle_source

        if fa.enabled:
            sources.append(
                build_win_front_app_source(
                    clock, interval_s=fa.poll_interval_s, dwell_s=fa.dwell_s,
                    include_window_titles=fa.include_window_titles,
                    emit_on_title_change=fa.emit_on_title_change, ignore_apps=fa.ignore_apps,
                )
            )
        if idle.enabled:
            sources.append(build_win_idle_source(clock, interval_s=idle.poll_interval_s, threshold_s=idle.threshold_s))
        return sources
    if platform != "darwin":
        print("warning: OS activity sources are disabled on this platform", file=sys.stderr)
        return sources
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


def cmd_run(
    args: argparse.Namespace,
    *,
    sleep: Any = time.sleep,
    clock: Clock | None = None,
    sources: list[Any] | None = None,
    sink: OutputSink | None = None,
    llm: LLMClient | None = None,
) -> int:
    """Live loop: real clock, macOS activity sources, output to OLV (or the console)."""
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
                llm = build_llm(load_llm_config(cfg.resolve(cfg.llm.config_file)))
            except ConfigError as exc:
                print(f"error: {exc}", file=sys.stderr)
                return 2
    if sink is None:
        if args.console:
            sink = ConsoleSink()
        else:
            olv = OLVSink(cfg.olv.url, timeout_s=cfg.olv.timeout_s, busy_wait_s=cfg.olv.busy_wait_s)
            st = olv.status()
            if not st.reachable:
                print(f"warning: OLV bridge not reachable at {cfg.olv.url} ({st.error}); lines will be logged as sink_error")
            elif st.clients == 0:
                print("warning: no browser connected to OLV yet; open the web UI")
            else:
                print(f"OLV bridge OK ({st.clients} client(s))")
            sink = olv
    hub, hands = start_action_targets(cfg)
    targets: list[ActionTarget] = [t for t in (hub, hands) if t is not None]
    dispatcher = build_dispatcher(cfg, clock, targets)
    if hub is not None and hands is not None:
        _clear_hands_on_dismiss(hub, build_dispatcher(cfg, clock, [hands]))
    try:
        calendar = calendar_from_config(cfg)  # one instance: reminders, proactive context, /context/today
        pipeline = build_pipeline(cfg, llm, clock, sink, dispatcher=dispatcher, calendar=calendar)
        if args.dnd:
            pipeline.gatekeeper.state.manual_dnd = True
        if sources is None:
            sources = build_live_sources(cfg, clock, calendar=calendar)
        if hub is not None:
            register_agenda(hub, cfg, calendar, clock)  # AMA-20: GET /context/today, POST /task/done
        phone, lights = wire_features(cfg, clock, pipeline, dispatcher, hub, sources)
        if hub is not None:
            HudController(hub, dispatcher).register(hub)  # #4 summon HUD + test motions (trigger only)
            wire_study_and_search(cfg, clock, pipeline, dispatcher, hub, sink)  # AMA-22 M1
            if cfg.memory.enabled:  # MEM phase A: long-term memory (data/memory, gitignored)
                wire_memory(cfg, clock, llm, dispatcher, hub)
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
        if hub is not None:
            hub.stop()
    return 0


def wire_features(
    cfg: AmadeusConfig, clock: Clock, pipeline: Pipeline, dispatcher: ActionDispatcher,
    hub: Hub | None, sources: list[Any],
) -> tuple[PhoneCallCoordinator, LightsOutPolicy]:  # fmt: skip
    """Phone calls (#8) wrap the pipeline's sink; lights out (#11) reads the IdleSource's away flag."""
    phone = PhoneCallCoordinator(
        pipeline.sink, hub, dispatcher, pipeline.log, clock, cfg.tz,
        timeout_s=cfg.phone.ring_timeout_s, enabled=cfg.phone.enabled,
    )  # fmt: skip
    pipeline.sink = phone
    idle = next((s for s in sources if isinstance(s, IdleSource)), None)
    lights = LightsOutPolicy(
        cfg.lights_out, pipeline.gatekeeper, dispatcher, clock, cfg.tz,
        is_active=(lambda: not idle.away) if idle is not None else None,
    )  # fmt: skip
    if hub is not None:
        phone.register(hub)
        lights.register(hub)
        hub.on("intent/action", speech_action_route(dispatcher))  # spoken requests via the OLV bridge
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
    LockFlow(study, dispatcher.audit, clock, cfg.tz, broadcast=hub.broadcast, speak=speak).register(hub)
    if study.mode != "off":
        print(f"Study state restored: {study.mode} (proactive speech blocked by Focus)")
    if cfg.search.enabled:
        SearchService(timeout_s=cfg.search.timeout_s, max_results=cfg.search.max_results,
                      cache_ttl_s=cfg.search.cache_ttl_s).register(hub)  # fmt: skip
    return study


def wire_memory(cfg: AmadeusConfig, clock: Clock, llm: LLMClient, dispatcher: ActionDispatcher, hub: Hub) -> MemoryFlow:
    store = MemoryStore(memory_dir(cfg), max_bytes=cfg.memory.max_file_bytes, log=print)
    store.ensure()
    flow = MemoryFlow(store, dispatcher.audit, clock, cfg.tz, llm=llm, quiet_s=cfg.memory.quiet_seconds,
                      summary_hour=cfg.memory.summary_hour, log=print).register(hub)  # fmt: skip
    flow.start()
    print(f"Memory: {store.root} (quiet {int(cfg.memory.quiet_seconds)} s, daily summary after {cfg.memory.summary_hour:02d}:00)")
    return flow


def start_action_targets(cfg: AmadeusConfig) -> tuple[Hub | None, HandsClient | None]:
    """Start the hub (if enabled and the port is free) and build the hands client (if enabled)."""
    hub: Hub | None = None
    if cfg.hub.enabled:
        try:
            hub = Hub(cfg.hub.port, heartbeat_s=cfg.hub.heartbeat_s).start()
            print(f"Hub listening on {hub.url} (SSE /events, state /state)")
        except OSError as exc:
            print(f"warning: hub disabled, cannot bind 127.0.0.1:{cfg.hub.port} ({type(exc).__name__}: {exc})")
    hands: HandsClient | None = None
    if cfg.hands.enabled:
        hands = HandsClient(cfg.hands.url, timeout_s=cfg.hands.timeout_s)
        info = hands.ping()
        if info:
            print(f"Hands OK ({cfg.hands.url}, version {info.get('version')})")
        else:
            print(f"warning: hands not reachable at {cfg.hands.url}; actions for it will be logged as hands_unavailable")
    return hub, hands


def _clear_hands_on_dismiss(hub: Hub, hands_only: ActionDispatcher) -> None:
    """When the browser dismisses the overlay, clear the Hammerspoon overlay too (in the background,
    so the hub reply never waits on Hammerspoon). Requests from hands itself carry source=hands."""

    def on_clear(body: dict[str, Any]) -> dict[str, Any]:
        if body.get("source") != "hands":
            action = Action("clear_overlay", source="policy", note="overlay dismissed via hub")
            threading.Thread(target=hands_only.dispatch, args=(action,), daemon=True).start()
        return {}

    hub.on("overlay/clear", on_clear)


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
    try:
        code, payload = post_to_hub(base, route, body)
    except OSError as exc:
        print(f"error: hub not reachable at {base} ({type(exc).__name__}); is `amadeus run` running?", file=sys.stderr)
        return 1
    print(f"HTTP {code} {json.dumps(payload, ensure_ascii=False)}")
    return 0 if 200 <= code < 300 else 1


def cmd_tts_use(args: argparse.Namespace) -> int:
    """Rewrite only the tts_config block of OLV's conf.yaml (and the Kurisu character file if it has one)."""
    cfg = load_config(args.config)
    backend = args.backend or cfg.tts.backend
    olv_dir = Path(args.olv_dir or cfg.tts.olv_dir).expanduser()
    targets = [olv_dir / "conf.yaml"]
    char_file = olv_dir / "characters" / "amadeus_kurisu.yaml"
    if char_file.exists() and "tts_config:" in char_file.read_text(encoding="utf-8"):
        targets.append(char_file)  # a character-level tts_config would override conf.yaml
    if not targets[0].exists():
        print(f"error: {targets[0]} not found (set tts.olv_dir or pass --olv-dir)", file=sys.stderr)
        return 2
    try:
        for path in targets:
            r = switch_tts(path, cfg.tts, backend)
            print(f"{path}: tts_model={r.engine} {r.changed} (backup: {r.backup.name})")
    except TTSSwitchError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if backend == "api" and not os.environ.get(cfg.tts.api.api_key_env):
        print(f"warning: environment variable {cfg.tts.api.api_key_env} is not set in this shell")
    if backend == "local":
        print("note: the local TTS server must be running (kurisu-tts/start-all.sh starts it when tts_model is local)")
    print("Restart OLV to apply.")
    return 0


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
        persona = load_persona(cfg.resolve(cfg.paths.persona_dir))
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
        if getattr(args, "olv", False):
            st = OLVSink(cfg.olv.url, timeout_s=5).status()
            if st.reachable:
                print(f"olv bridge OK ({cfg.olv.url}, clients={st.clients}, busy={st.busy})")
            else:
                warnings.append(f"olv bridge not reachable at {cfg.olv.url}: {st.error}")
    except (OSError, ConfigError) as exc:
        problems.append(f"llm.yaml: {exc}")
    for w in warnings:
        print(f"warning: {w}")
    for p in problems:
        print(f"error: {p}")
    return 1 if problems else 0


def cmd_render_persona(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    persona = load_persona(cfg.resolve(cfg.paths.persona_dir))
    if args.stdout:
        sys.stdout.write(render_olv_prompt(persona, args.language))
        return 0
    path = write_olv_prompt(persona, args.out, args.language)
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
    chk.add_argument("--olv", action="store_true", help="also check the OLV bridge is reachable")
    chk.set_defaults(func=cmd_check_config)

    run = sub.add_parser("run", help="live loop: macOS activity -> pipeline -> Kurisu in OLV")
    run.add_argument("--llm", choices=["fake", "configured"], default="configured")
    run.add_argument("--console", action="store_true", help="print lines instead of sending them to OLV")
    run.add_argument("--dnd", action="store_true", help="start with manual do-not-disturb on")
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

    tts = sub.add_parser("tts", help="choose OLV's TTS backend")
    tts_sub = tts.add_subparsers(dest="tts_command", required=True)
    use = tts_sub.add_parser("use", help="switch OLV to local | api | edge (rewrites only tts_config, with a backup)")
    use.add_argument("backend", nargs="?", choices=["local", "api", "edge"], help="default: tts.backend in amadeus.yaml")
    use.add_argument("--olv-dir", help="Open-LLM-VTuber directory (default: tts.olv_dir)")
    use.set_defaults(func=cmd_tts_use)

    ren = sub.add_parser("render-persona", help="regenerate persona/<name>/olv_persona_prompt.txt")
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
