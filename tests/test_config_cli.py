from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from core.cli import main
from core.config import REPO_ROOT, AmadeusConfig, DebounceConfig, load_config
from core.speech_log import RecordKind, SpeechLog, SpeechRecord

from tests.conftest import LONDON


def test_repo_config_loads_with_expected_defaults():
    cfg = load_config()
    assert cfg.tz_setting == "system" and cfg.context.reply_language == "en"
    assert cfg.paths.persona_dir is None and not cfg.dialogue.lines and cfg.dialogue.plugin is None
    assert cfg.voice.tts.provider == "off" and not cfg.screen.enabled and cfg.plugins.catalog_url is None
    assert not any(cfg.plugins.modules.model_dump().values())
    assert cfg.debounce.window_s == 45 and cfg.calendar.poll_interval_s == 60
    assert cfg.gatekeeper.quiet_hours.start == "23:30" and cfg.gatekeeper.quiet_hours.end == "07:30"
    assert cfg.gatekeeper.user_speech_bypasses_rules and not cfg.gatekeeper.user_speech_counts_toward_cap
    assert cfg.llm.temperature is None
    assert cfg.resolve("data/logs") == REPO_ROOT / "data" / "logs"
    assert cfg.resolve("/abs/x") == Path("/abs/x")


def test_config_validation_errors(tmp_path):
    with pytest.raises(ValueError):
        AmadeusConfig(timezone="Mars/Olympus")
    with pytest.raises(ValueError):
        DebounceConfig(window_s=60, max_wait_s=10)
    with pytest.raises(ValueError):
        AmadeusConfig.model_validate({"unknown_key": 1})
    bad = tmp_path / "config" / "a.yaml"
    bad.parent.mkdir()
    bad.write_text("- a list\n")
    with pytest.raises(ValueError):
        load_config(bad)
    ok = tmp_path / "config" / "b.yaml"
    ok.write_text("timezone: UTC\n")
    assert load_config(ok).base_dir == tmp_path


def test_today_example_matches_schema():
    from core.context import load_today

    plan, problem = load_today(REPO_ROOT / "config" / "today.example.json")
    assert problem is None and plan.schedule and plan.open_tasks


def test_speech_log_is_append_only_and_tolerates_corruption(tmp_path):
    from datetime import datetime

    log = SpeechLog(tmp_path, LONDON)
    ts = datetime(2026, 12, 1, 9, 0, tzinfo=LONDON)
    log.append(SpeechRecord(ts=ts, kind=RecordKind.SPOKE, message="[joy] a"))
    path = log.path_for(ts.date())
    with path.open("a") as fh:
        fh.write("{broken\n\n")
    log.append(SpeechRecord(ts=ts, kind=RecordKind.USER_SAID, message="b"))
    lines = path.read_text().splitlines()
    assert json.loads(lines[0])["message"] == "[joy] a" and lines[1] == "{broken"
    assert [r.message for r in log.today(ts)] == ["[joy] a", "b"]
    assert [r.message for r in log.tail(ts, 1)] == ["b"] and log.tail(ts, 0) == []
    with pytest.raises(ValueError):
        SpeechRecord(ts=datetime(2026, 1, 1), kind=RecordKind.SPOKE)


def test_cli_check_config(capsys, monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    assert main(["check-config"]) == 0
    out = capsys.readouterr().out
    assert "persona OK (default" in out and "active=openrouter" in out and "OPENROUTER_API_KEY is not set" in out
    assert "placeholder" not in out


def test_cli_check_config_reports_broken_files(tmp_path, capsys):
    cfg_dir = tmp_path / "config"
    cfg_dir.mkdir()
    (cfg_dir / "amadeus.yaml").write_text("paths: {persona_dir: missing}\nllm: {config_file: config/none.yaml}\n")
    assert main(["--config", str(cfg_dir / "amadeus.yaml"), "check-config"]) == 1
    out = capsys.readouterr().out
    assert "error: persona" in out and "error: llm.yaml" in out
    (cfg_dir / "amadeus.yaml").write_text("timezone: Nowhere/Here\n")
    assert main(["--config", str(cfg_dir / "amadeus.yaml"), "check-config"]) == 1


def test_cli_render_persona(tmp_path, capsys):
    out, folder = tmp_path / "prompt.txt", tmp_path / "persona"
    folder.mkdir()
    (folder / "persona.yaml").write_text("name: test\nemotion_tags: [neutral]\n")
    (folder / "system_prompt.md").write_text("You are a test. Reply in {reply_language}.")
    (folder / "few_shots.yaml").write_text(
        "examples:\n  - {id: a, topic: t, situation: s, input: hi, reply: {should_speak: true, message: '[neutral] Hello.'}}\n")
    assert main(["render-persona"]) == 2 and "no persona folder" in capsys.readouterr().err
    assert main(["render-persona", "--persona-dir", str(folder), "--out", str(out)]) == 0
    assert "Assistant: [neutral] Hello." in out.read_text()
    assert main(["render-persona", "--persona-dir", str(folder), "--stdout", "--language", "en-GB"]) == 0
    assert "Reply in en-GB" in capsys.readouterr().out


def test_cli_simulate_demo(tmp_path, capsys):
    data = tmp_path / "sim"
    assert main(["simulate", "--events", str(REPO_ROOT / "examples" / "events-demo.json"), "--data-dir", str(data)]) == 0
    out = capsys.readouterr().out
    assert out.count("Amadeus> ") == 2
    assert "blocked" in out and "focus_mode" in out
    assert "Done: 3 batches, 2 spoken." in out
    kinds = [json.loads(line)["kind"] for f in sorted((data / "logs").glob("*.jsonl")) for line in f.read_text().splitlines()]
    assert kinds == ["spoke", "user_said", "spoke", "blocked"]
    assert (data / "today.json").exists() and (data / "audit" / "llm_usage.jsonl").exists()


def test_cli_simulate_configured_provider_without_key_fails_cleanly(tmp_path, capsys, monkeypatch):
    for key in ("GEMINI_API_KEY", "OPENROUTER_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(key, raising=False)  # whichever provider is active, no real call is made
    rc = main(["simulate", "--events", str(REPO_ROOT / "examples" / "events-demo.json"),
               "--llm", "configured", "--data-dir", str(tmp_path)])  # fmt: skip
    assert rc == 2 and "error:" in capsys.readouterr().err


def test_cli_simulate_flushes_pending_and_uses_default_reply(tmp_path, capsys):
    scenario = {
        "start": "2026-12-01T12:00:00+00:00",
        "end": "2026-12-01T12:00:30+00:00",
        "timers": [{"at": "2026-12-01T12:00:00+00:00", "label": "tea"}],
    }
    path = tmp_path / "s.json"
    path.write_text(json.dumps(scenario))
    assert main(["simulate", "--events", str(path), "--data-dir", str(tmp_path / "d")]) == 0
    out = capsys.readouterr().out
    assert "(flush)" in out and "Noted." in out


def test_python_dash_m_entry(tmp_path):
    import subprocess
    import sys

    res = subprocess.run([sys.executable, "-m", "core", "--help"], cwd=REPO_ROOT, capture_output=True, text=True)
    assert res.returncode == 0 and "simulate" in res.stdout
