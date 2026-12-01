"""Command line: `amadeus run | simulate | check-config | render-persona` (or `python -m core`)."""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
from collections.abc import Sequence
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from core.app import Runtime, build_pipeline
from core.clock import Clock, FakeClock, SystemClock
from core.config import DEFAULT_CONFIG_PATH, AmadeusConfig, load_config
from core.debounce import Debouncer
from core.events import CalendarPoller, Event, StubCalendar, TimerSource, UserSpeechSource
from core.llm.base import ChatMessage, LLMClient
from core.llm.factory import ConfigError, build_llm, is_placeholder, load_llm_config
from core.llm.fake import FakeLLM
from core.tts_switch import TTSSwitchError, switch_tts
from core.persona import load_persona, render_olv_prompt, write_olv_prompt
from core.mac_sources import FrontAppSource, IdleSource
from core.olv_sink import OLVSink
from core.pipeline import ConsoleSink, Outcome, OutputSink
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

    pipeline = build_pipeline(cfg, llm, clock, ConsoleSink(prefix="    Amadeus> "))
    poller = CalendarPoller(
        StubCalendar.from_dicts(scenario.get("calendar", [])),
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


def build_live_sources(cfg: AmadeusConfig, clock: Clock, *, platform: str = sys.platform) -> list[Any]:
    """Real event sources for `amadeus run`: calendar stub (if configured) + macOS activity."""
    sources: list[Any] = []
    if cfg.calendar.stub_file:
        sources.append(
            CalendarPoller(
                StubCalendar.from_json(cfg.resolve(cfg.calendar.stub_file)), clock,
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
    pipeline = build_pipeline(cfg, llm, clock, sink)
    if args.dnd:
        pipeline.gatekeeper.state.manual_dnd = True
    if sources is None:
        sources = build_live_sources(cfg, clock)
    debouncer = Debouncer(clock, window_s=cfg.debounce.window_s, max_wait_s=cfg.debounce.max_wait_s)
    runtime = Runtime(sources, debouncer, pipeline)
    names = ", ".join(type(s).__name__ for s in sources) or "none"
    print(f"Amadeus running (llm={llm.provider}/{llm.model}, sources={names}). Ctrl+C to stop.")
    ticks = 0
    try:
        while args.max_ticks is None or ticks < args.max_ticks:
            for result in runtime.tick():
                detail = result.message if result.outcome is Outcome.SPOKE else (result.error or "")
                print(f"[{_local(clock.now(), cfg)}] {result.outcome.value:<17} {result.decision.reason_text:<24} {detail}")
            ticks += 1
            sleep(cfg.run.tick_s)
    except KeyboardInterrupt:
        print("stopped")
    return 0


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
        print("note: the local TTS server must be running (e.g. ~/Developer/kurisu-tts/start.sh)")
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
