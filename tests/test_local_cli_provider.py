"""Local CLI teaching backend: the provider (with small stand-in scripts, never the real CLIs), the fallback chain, the
Settings route and the one-line config edit. No network."""

from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

from core.config import DEFAULT_CONFIG_PATH, AmadeusConfig, load_config, save_value
from core.dialogue import teaching
from core.dialogue.service import DialogueService, TeachingChoice
from core.llm.base import ChatMessage
from core.llm.fake import FakeLLM
from core.llm.providers import local_cli
from core.llm.providers.local_cli import LocalCliError, LocalCliProvider, parse_spec
from tests.test_dialogue_core import Env
from tests.test_select_ask import box, png  # noqa: F401 - box is a fixture
from tests.test_teaching_beats import LESSON

pytestmark = pytest.mark.usefixtures("beats_on")   # Teaching Beats; Markdown, the default: test_markdown_teaching.py

MSGS = [ChatMessage("system", "RULES"), ChatMessage("user", "one"), ChatMessage("assistant", "two"), ChatMessage("user", "three")]


def script(tmp_path: Path, body: str, name: str = "claude") -> str:
    p = tmp_path / name
    p.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    p.chmod(0o755)
    return str(p)


def claude(tmp_path: Path, body: str, **kw: Any) -> LocalCliProvider:
    return LocalCliProvider("local-cli:claude", executable=script(tmp_path, body), **kw)


def result(text: str = "hi", **kw: Any) -> str:
    return json.dumps({"type": "result", "is_error": False, "result": text,
                       "usage": {"input_tokens": 3, "cache_read_input_tokens": 4, "output_tokens": 5}, **kw})  # fmt: skip


def test_specs() -> None:
    assert parse_spec("local-cli:claude") == ("claude", "sonnet") and parse_spec("local-cli:codex") == ("codex", "")
    assert parse_spec("local-cli:claude/haiku") == ("claude", "haiku")
    for bad in ("claude", "local-cli:", "local-cli:gemini", "local-cli:claude/--add-dir", "local-cli:claude/a b"):
        with pytest.raises(ValueError):
            parse_spec(bad)


def test_claude_run_is_isolated_and_the_prompt_is_not_an_argument(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for k in ("ANTHROPIC_API_KEY", "OPENROUTER_API_KEY", "CLAUDECODE"):
        monkeypatch.setenv(k, "secret-value")
    log = tmp_path / "log"
    p = claude(tmp_path, f"""{{ printf '%s\\n' "$@"; echo "PWD=$PWD"; ls -A; echo ENV; env; echo STDIN; cat; }} > '{log}'
while [ $# -gt 0 ]; do [ "$1" = --system-prompt-file ] && cat "$2" >> '{log}'; shift; done
printf '%s' '{result()}'""")
    out = p.complete(MSGS)
    assert (out.text, out.provider, out.model, out.usage.input_tokens, out.usage.output_tokens) == ("hi", "local-cli", "claude/sonnet", 7, 5)
    seen = log.read_text(encoding="utf-8")
    args, rest = seen.split("PWD=", 1)
    assert "three" not in args and "RULES" not in args and "secret-value" not in seen
    assert {"--print", "--tools", "--safe-mode", "--restricted", "--strict-mcp-config", "--no-session-persistence"} <= set(args.split())
    cwd, after = rest.split("\n", 1)
    assert "amadeus-cli-" in cwd and after.startswith("ENV") and not Path(cwd).exists()   # new, empty, gone afterwards
    assert "User: one\n\nYou: two" in seen and "three" in seen and seen.endswith("RULES")


def test_claude_takes_a_picture(tmp_path: Path) -> None:
    log = tmp_path / "log"
    msgs = [ChatMessage("system", "R"), ChatMessage("user", "what is it?", images=("QUJD",))]
    p = claude(tmp_path, f"cat > '{log}'\necho '{{\"type\":\"system\"}}'\necho '{result('a cat')}'")
    assert p.complete(msgs).text == "a cat"
    blocks = json.loads(log.read_text(encoding="utf-8"))["message"]["content"]
    assert blocks[0]["source"] == {"type": "base64", "media_type": "image/jpeg", "data": "QUJD"} and blocks[1]["text"] == "what is it?"


def test_codex_takes_a_picture_and_names_its_model(tmp_path: Path) -> None:
    log = tmp_path / "log"
    exe = script(tmp_path, f"""printf '%s\\n' "$@" > '{log}'
while [ $# -gt 0 ]; do
  [ "$1" = --image ] && cat "$2" >> '{log}'
  [ "$1" = --output-last-message ] && echo 'a cat' > "$2"
  shift
done
printf 'Codex\\n--------\\nmodel: gpt-x.1\\nsandbox: read-only\\n' >&2""", "codex")
    msgs = [ChatMessage("system", "R"), ChatMessage("user", "what is it?", images=("QUJD",))]
    out = LocalCliProvider("local-cli:codex", executable=exe).complete(msgs)
    assert (out.text, out.model) == ("a cat", "codex/gpt-x.1")
    args = log.read_text(encoding="utf-8").splitlines()
    assert args[-1] == "ABC" and args[-2] == "-" and "what is it?" not in args
    assert args[args.index("--image") + 2] == "--output-last-message"   # else --image would take the "-" too
    assert args[args.index("--sandbox") + 1] == "read-only" and {"--ephemeral", "features.shell_tool=false"} <= set(args)


def test_codex_answer_comes_from_its_file(tmp_path: Path) -> None:
    exe = script(tmp_path, 'while [ $# -gt 0 ]; do [ "$1" = --output-last-message ] && out="$2"; shift; done\ncat > "$out"\necho noise', "codex")
    out = LocalCliProvider("local-cli:codex/m1", executable=exe).complete(MSGS)
    assert "RULES" in out.text and out.text.endswith("three") and out.model == "codex/m1" and "noise" not in out.text


@pytest.mark.parametrize(("body", "why"), [
    ("echo private >&2; exit 3", "exit code 3"), ("echo private", "no result"), (f"echo '{result('')}'", "empty answer"),
    (f"echo '{result('private', is_error=True, api_error_status=429)}'; exit 1", r"exit code 1, the CLI reported an error \(HTTP 429\)")])  # fmt: skip
def test_failures_say_why_without_quoting_the_output(tmp_path: Path, body: str, why: str) -> None:
    with pytest.raises(LocalCliError, match=why) as e:
        claude(tmp_path, body).complete(MSGS)
    assert "private" not in str(e.value)


def test_a_timeout_ends_the_process_and_its_children(tmp_path: Path) -> None:
    mark = tmp_path / "late"
    t0 = time.monotonic()
    with pytest.raises(LocalCliError, match="no answer in 0.3 s"):
        claude(tmp_path, f"(sleep 1.2; touch '{mark}') &\nsleep 30", timeout_s=0.3).complete(MSGS)
    assert time.monotonic() - t0 < 5
    time.sleep(1.3)
    assert not mark.exists()


def test_detection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", "/usr/bin:/bin")      # as under launchd
    monkeypatch.setattr(local_cli, "BIN_DIRS", (str(tmp_path),))
    monkeypatch.setattr(local_cli, "APP_DIRS", (str(tmp_path / "apps"),))
    monkeypatch.setattr(local_cli, "_status", {})
    assert local_cli.find_cli("codex") is None and local_cli.cli_status("codex") == local_cli.MISSING
    with pytest.raises(LocalCliError, match="not installed"):
        LocalCliProvider("local-cli:codex").complete(MSGS)
    exe = script(tmp_path, "exit 1")
    assert local_cli.find_cli("claude") == exe and local_cli.cli_status("claude") == local_cli.SIGNED_OUT
    script(tmp_path, "exit 0", "codex")
    assert local_cli.cli_status("codex") == local_cli.READY


@pytest.mark.parametrize("sub", ["codex-cli/bin", "codex-cli/CodexCLI.app/Contents/MacOS"])
def test_codex_inside_the_desktop_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sub: str) -> None:
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    monkeypatch.setattr(local_cli, "BIN_DIRS", ())
    monkeypatch.setattr(local_cli, "APP_DIRS", (str(tmp_path / "none"), str(tmp_path)))
    monkeypatch.setattr(local_cli, "_status", {})
    folder = tmp_path / "ChatGPT.app" / "Contents" / "Resources" / sub
    folder.mkdir(parents=True)
    exe = script(folder, "exit 0", "codex")
    assert local_cli.find_cli("codex") == exe and local_cli.cli_status("codex") == local_cli.READY
    assert local_cli.find_cli("claude") is None
    mine = script(tmp_path, "exit 1", "my-codex")     # the path from the config wins; a wrong one is skipped
    assert local_cli.find_cli("codex", mine) == mine and local_cli.cli_status("codex", mine) == local_cli.SIGNED_OUT
    assert local_cli.find_cli("codex", str(tmp_path / "gone")) == exe


# --- the fallback chain ------------------------------------------------------------------------------------------------

def _lesson_turn(tmp_path: Path, body: str) -> tuple[Any, FakeLLM, FakeLLM, list[Any]]:
    env, api, chat = Env(tmp_path), FakeLLM(default=LESSON), FakeLLM(default="no")
    loop = env.loop(chat, state_reader=dict)
    loop.teach_llm, loop.teach_fallback = claude(tmp_path, body), api
    notes: list[Any] = []
    loop.gate.record = lambda *a: notes.append(a)
    return loop.run_turn("Derive it", meta={"teach": True}), api, chat, notes


@pytest.mark.parametrize(("body", "why"), [("exit 3", "claude CLI: the worker ended (exit code 3)"),(f"echo '{result('Sure thing.')}'", "no beats in the answer")])
def test_a_failing_cli_falls_back_to_the_api_teacher(tmp_path: Path, capsys: Any, body: str, why: str) -> None:
    res, api, chat, notes = _lesson_turn(tmp_path, body)
    assert res.status == "done" and "derivative" in res.reply and len(api.calls) == 1 and chat.calls == []
    assert notes[0][0] == "model_error" and notes[0][3] == why and f"teaching fallback: {why}" in capsys.readouterr().out


def test_a_working_cli_is_the_only_call(tmp_path: Path) -> None:
    (tmp_path / "answer").write_text(result(LESSON), encoding="utf-8")
    res, api, chat, notes = _lesson_turn(tmp_path, f"cat '{tmp_path / 'answer'}'")
    assert res.status == "done" and res.model_calls == 1 and "derivative" in res.reply
    assert api.calls == chat.calls == notes == []


def test_a_screenshot_falls_back_too(box, tmp_path: Path) -> None:  # noqa: F811
    b, api = box(), FakeLLM(default=LESSON)
    b.svc.teacher, b.svc.teacher_fallback = (lambda: LocalCliProvider("local-cli:codex", executable="/nonexistent")), (lambda: api)
    _, cap = b.post("trigger", {"image": str(png(tmp_path / "a.png"))})
    code, _ = b.post("ask", {"image_path": cap["image_path"], "question": "Why?"})
    assert code == 200 and len(api.calls) == 1 and b.llm.calls == []


def test_clients_from_config(tmp_path: Path) -> None:
    pytest.importorskip("openai")
    y = tmp_path / "llm.yaml"
    y.write_text("active: openrouter\nproviders:\n  openrouter:\n    api: openai\n    base_url: https://example.invalid/v1\n"
                 "    key_env: OR_KEY\n    model: m/x\n")  # fmt: skip
    primary = object()

    def clients(spec: str) -> tuple[Any, Any]:
        cfg = AmadeusConfig(base_dir=tmp_path, dialogue={"teaching_model": spec, "teaching_cli_timeout_s": 7,
                            "teaching_cli_paths": {"codex": "/x/codex"}}, llm={"config_file": str(y)})
        return teaching.teaching_clients(cfg, {"OR_KEY": "x"}, primary, log=lambda _m: None)

    a, b = clients("local-cli:claude")
    assert a.model == "claude/sonnet" and a.timeout_s == 7 and b.model == "openai/gpt-6.1-terra"
    assert a.path == "" and clients("local-cli:codex")[0].path == "/x/codex"
    a, b = clients("openrouter:openai/gpt-6.1-terra")
    assert a.provider == "openrouter" and b is None
    assert clients("local-cli:nope")[0].model == "openai/gpt-6.1-terra"


# --- Settings ----------------------------------------------------------------------------------------------------------

def test_the_setting_is_saved_and_applied_at_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "amadeus.yaml"
    before = DEFAULT_CONFIG_PATH.read_text(encoding="utf-8")
    path.write_text(before, encoding="utf-8")
    save_value(path, "dialogue", "teaching_model", "openrouter:some/model")
    cfg = load_config(path, base_dir=tmp_path)
    monkeypatch.setattr(local_cli, "cli_status", lambda k, _path="": local_cli.READY if k == "claude" else local_cli.MISSING)
    loop = SimpleNamespace(teach_llm=None, teach_fallback=None)
    svc = DialogueService("core")
    assert svc.set_teaching({"model": "claude"})[0] == 409
    svc.teaching = TeachingChoice(cfg, loop, lambda: (cfg.dialogue.teaching_model, "behind"), log=lambda _m: None)
    code, out = svc.set_teaching({"model": "claude"})
    kept = lambda: json.loads((tmp_path / "data" / "state" / "teaching_model.json").read_text(encoding="utf-8"))["model"]  # noqa: E731
    assert code == 200 and out["model"] == "claude" and (loop.teach_llm, loop.teach_fallback) == ("local-cli:claude/sonnet", "behind")
    assert kept() == "local-cli:claude/sonnet" and load_config(path).dialogue.teaching_model == "openrouter:some/model"
    assert [(o["id"], o["status"]) for o in out["options"]] == [("openrouter", "ready"), ("claude", "ready"), ("codex", "not installed")]
    assert svc.set_teaching({"model": "codex"}) == (409, {"ok": False, "error": "not installed"})
    assert svc.set_teaching({"model": "local-cli:claude"})[0] == 400
    assert svc.set_teaching({"model": "openrouter"})[0] == 200    # back to the model that was there before
    assert loop.teach_llm == "openrouter:some/model" == kept()


def test_only_one_line_of_the_config_changes(tmp_path: Path) -> None:
    path = tmp_path / "c.yaml"
    path.write_text("a: 1\ndialogue:   # d\n  x: 2\n  teaching_model: null   # keep me\n  y: 3\nb:\n  teaching_model: other\n")
    save_value(path, "dialogue", "teaching_model", "local-cli:claude")
    assert path.read_text().splitlines()[3] == '  teaching_model: "local-cli:claude"   # keep me'
    assert yaml.safe_load(path.read_text())["b"] == {"teaching_model": "other"}
    path.write_text("dialogue:\n  y: 3\n")
    save_value(path, "dialogue", "teaching_model", "z")
    assert yaml.safe_load(path.read_text()) == {"dialogue": {"y": 3, "teaching_model": "z"}}
    path.write_text("dialogue: {y: 3}\n")
    with pytest.raises(ValueError):
        save_value(path, "dialogue", "teaching_model", "z")
    assert path.read_text() == "dialogue: {y: 3}\n"
