"""`amadeus run` live loop, sink failures, and live source wiring (offline)."""

from __future__ import annotations

import argparse

from core.app import build_pipeline
from core.cli import build_live_sources, build_parser, cmd_run
from core.events import Event, EventKind
from core.llm.fake import FakeLLM
from core.mac_sources import FrontAppSource, IdleSource
from core.olv_sink import SinkBusy
from core.pipeline import ListSink, Outcome
from core.speech_log import RecordKind
from tests.conftest import make_batch, make_config, make_event

REPLY = '{"should_speak": true, "message": "[smirk] Three hours of video. Impressive, in a way."}'


class OneShot:
    def __init__(self, clock):
        self.clock, self.done = clock, False

    def tick(self):
        if self.done:
            return []
        self.done = True
        return [Event(kind=EventKind.ACTIVITY, source="front_app", created_at=self.clock.now(), payload={"app": "Safari"})]


class AdvancingSleep:
    def __init__(self, clock):
        self.clock = clock

    def __call__(self, s):
        self.clock.advance(s)


def _args(tmp_path, config, **kw):
    cfg_file = tmp_path / "amadeus.yaml"
    import yaml

    data = config.model_dump(mode="json", exclude={"base_dir"})
    cfg_file.write_text(yaml.safe_dump(data))
    base = {"config": str(cfg_file), "llm": "fake", "console": True, "dnd": False, "max_ticks": 40}
    base.update(kw)
    return argparse.Namespace(**base)


def test_run_speaks_after_debounce(tmp_path, config, clock, capsys):
    sink = ListSink()
    llm = FakeLLM(default=REPLY)
    rc = cmd_run(_args(tmp_path, config), sleep=AdvancingSleep(clock), clock=clock, sources=[OneShot(clock)], sink=sink, llm=llm)
    assert rc == 0
    assert sink.messages == ["[smirk] Three hours of video. Impressive, in a way."]
    out = capsys.readouterr().out
    assert "Amadeus running" in out and "spoke" in out


def test_run_dnd_blocks(tmp_path, config, clock, capsys):
    sink = ListSink()
    cmd_run(_args(tmp_path, config, dnd=True), sleep=AdvancingSleep(clock), clock=clock, sources=[OneShot(clock)], sink=sink, llm=FakeLLM(default=REPLY))
    assert sink.messages == [] and "manual_dnd" in capsys.readouterr().out


def test_run_stops_on_ctrl_c(tmp_path, config, clock, capsys):
    def sleep(_):
        raise KeyboardInterrupt

    assert cmd_run(_args(tmp_path, config, max_ticks=None), sleep=sleep, clock=clock, sources=[], sink=ListSink(), llm=FakeLLM(default=REPLY)) == 0
    assert "stopped" in capsys.readouterr().out


def test_run_builds_fake_llm_and_olv_sink(tmp_path, config, clock, capsys):
    cfg = config.model_copy(update={"olv": config.olv.model_copy(update={"url": "http://127.0.0.1:9", "timeout_s": 1})})
    args = _args(tmp_path, cfg, console=False, max_ticks=1)
    assert cmd_run(args, sleep=lambda s: None, clock=clock, sources=[]) == 0
    assert "OLV bridge not reachable" in capsys.readouterr().out


def test_run_configured_llm_without_key(tmp_path, config, clock, monkeypatch, capsys):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    from core.config import REPO_ROOT

    cfg = config.model_copy(update={"llm": config.llm.model_copy(update={"config_file": str(REPO_ROOT / "config" / "llm.yaml")})})
    assert cmd_run(_args(tmp_path, cfg, llm="configured"), clock=clock, sources=[]) == 2
    assert "OPENROUTER_API_KEY" in capsys.readouterr().err


def test_parser_has_run():
    args = build_parser().parse_args(["run", "--console", "--dnd"])
    assert args.func is cmd_run and args.console and args.dnd and args.llm == "configured"


def test_live_sources_by_platform(tmp_path, clock, capsys):
    cfg = make_config(tmp_path)
    assert build_live_sources(cfg, clock, platform="linux") == []
    assert "disabled" in capsys.readouterr().err
    kinds = [type(s) for s in build_live_sources(cfg, clock, platform="darwin")]
    assert kinds == [FrontAppSource, IdleSource]
    stub = tmp_path / "cal.json"
    stub.write_text("[]")
    cfg2 = cfg.model_copy(update={"calendar": cfg.calendar.model_copy(update={"stub_file": str(stub)})})
    sources = build_live_sources(cfg2, clock, platform="linux")
    assert len(sources) == 1


class BusySink:
    def emit(self, message, *, batch):
        raise SinkBusy("OLV busy (conversation in progress)")


def test_sink_failure_is_logged_not_counted(config, clock, persona, log):
    pipeline = build_pipeline(config, FakeLLM(default=REPLY), clock, BusySink(), persona)
    result = pipeline.handle(make_batch(make_event(EventKind.ACTIVITY, clock.now(), app="Safari")))
    assert result.outcome is Outcome.SINK_ERROR and "busy" in result.error
    records = log.today(clock.now())
    assert [r.kind for r in records] == [RecordKind.SINK_ERROR]
    assert pipeline.gatekeeper.counted_today() == []
