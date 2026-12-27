"""The teaching model and its effort: kept across restarts, given to the CLIs, switched while the core runs, and the answer
streams. Stand-in scripts only, never the real CLIs."""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from core.config import DEFAULT_CONFIG_PATH, AmadeusConfig, load_config
from core.dialogue import teaching
from core.dialogue.service import DialogueService, TeachingChoice
from core.hub import Hub
from core.llm.base import ChatMessage
from core.llm.providers import local_cli, local_worker
from core.llm.providers.local_cli import LocalCliProvider
from core.llm.providers.local_worker import Session
from tests.test_stream_beats import FAKE_CODEX, Cli, gone, wait

ROOT = Path(__file__).resolve().parents[1]
MSGS = [ChatMessage("system", "PERSONA"), ChatMessage("system", "RULES"), ChatMessage("user", "teach me")]
SONNET, OPUS, CODEX = "local-cli:claude/sonnet", "local-cli:claude/opus", "local-cli:codex/gpt-6.2-astra"

# thinks first, then writes three pieces with a pause between them; its arguments go to the log
SLOW_CLAUDE = """#!PY
import json, os, sys, time
log = open(LOG, "a")
print("args", os.getpid(), json.dumps(sys.argv[1:]), file=log, flush=True)
def event(**delta): print(json.dumps({"type": "stream_event", "event": {"type": "content_block_delta", "delta": delta}}), flush=True)
for line in sys.stdin:
    event(type="thinking_delta", thinking="hidden")
    for piece in ("# One ", "two <spo", "ken>Say it.</spoken>"):
        event(type="text_delta", text=piece); time.sleep(0.15)
    whole = "# One two <spoken>Say it.</spoken>"
    print(json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": whole}]}}), flush=True)
    print(json.dumps({"type": "result", "is_error": False, "result": whole, "usage": {"input_tokens": 1, "output_tokens": 2}}), flush=True)
"""


@pytest.fixture(autouse=True)
def _no_workers_left() -> Any:
    yield
    local_worker.shutdown_all()


def option(args: list[str], name: str) -> str:
    return args[args.index(name) + 1]


# --- the effort reaches the CLIs ----------------------------------------------------------------------------------------

@pytest.mark.parametrize("effort", ["low", "medium", "high"])
def test_effort_is_an_argument_of_both_clis(effort: str, tmp_path: Path) -> None:
    assert option(local_cli.claude_args("sonnet", tmp_path, effort), "--effort") == effort
    assert local_cli.codex_config(effort)[0] == f'model_reasoning_effort="{effort}"'
    c = Cli(tmp_path, "claude", SLOW_CLAUDE, effort=effort)
    c.ask("lesson")
    assert option(json.loads(c.lines("args")[0][2]), "--effort") == effort
    assert "medium" == option(local_cli.claude_args("sonnet", tmp_path), "--effort") == LocalCliProvider(CODEX).effort


def test_codex_server_uses_the_effort(tmp_path: Path) -> None:
    c = Cli(tmp_path, "codex", FAKE_CODEX.replace("BROKEN", "False"), effort="high")
    assert c.ask("lesson") == "Fine then."
    assert json.loads(c.lines("thread")[0][2])["model_reasoning_effort"] == "high" and c.lines("effort")[0][1] == "high"


def test_single_runs_use_the_effort(tmp_path: Path) -> None:
    msgs = [ChatMessage("system", "R"), ChatMessage("user", "x")]
    for kind, want in (("claude", ["--effort", "high"]), ("codex", ["-c", 'model_reasoning_effort="high"'])):
        p = LocalCliProvider(f"local-cli:{kind}", effort="high")
        args = getattr(p, f"_{kind}")(msgs, tmp_path).args
        assert args[args.index(want[1]) - 1 :][:2] == want
    with pytest.raises(ValueError):
        LocalCliProvider(SONNET, effort="huge")


def test_defaults_and_the_config_reach_the_client(tmp_path: Path) -> None:
    d = load_config(DEFAULT_CONFIG_PATH).dialogue
    assert (d.teaching_model, d.teaching_effort) == (SONNET, "medium")
    cfg = AmadeusConfig(base_dir=tmp_path, dialogue={"teaching_model": OPUS, "teaching_effort": "low"})
    client = teaching.teaching_client(cfg, {}, None, log=lambda _m: None)
    assert (client.model, client.effort) == ("claude/opus", "low")


# --- streaming --------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("persistent", [True, False])
def test_claude_text_arrives_while_it_is_written(persistent: bool, tmp_path: Path) -> None:
    from core.dialogue.markdown import MarkdownStream

    c = Cli(tmp_path, "claude", SLOW_CLAUDE)
    p = c.p if persistent else LocalCliProvider(SONNET, executable=str(tmp_path / "claude"), log=lambda _m: None)
    seen: list[tuple[float, str]] = []
    out = p.stream(MSGS, lambda s: seen.append((time.monotonic(), s)), session=Session("teach me"))
    end = time.monotonic()
    assert [s for _, s in seen] == ["", "# One ", "two <spo", "ken>Say it.</spoken>"]      # "" = it is thinking; nothing twice
    assert end - seen[1][0] > 0.25 and out.text == "# One two <spoken>Say it.</spoken>"
    parts = MarkdownStream("||EN||", head=True)
    page = "".join(parts.feed(s) for _, s in seen) + parts.finish()
    assert page.strip() == "# One two" and parts.spoken == "Say it."
    if not persistent:
        assert wait(lambda: gone(c.lines("args")[0][1]))      # one process, for this turn only


# --- the switch ---------------------------------------------------------------------------------------------------------------

class Client:
    def __init__(self, cfg: Any) -> None:
        self.at, self.closed, self.warmed = (cfg.dialogue.teaching_model, cfg.dialogue.teaching_effort), False, 0

    def end_topic(self, _topic: Any = None) -> bool:
        return False

    def close(self) -> None:
        self.closed = True

    def warm(self, _system: str) -> None:
        self.warmed += 1


def core(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, codex: str = local_cli.READY) -> tuple[Hub, Any, Path]:
    states = {"claude": local_cli.READY, "codex": codex}
    monkeypatch.setattr(local_cli, "cli_status", lambda k, _path="": states[k])
    monkeypatch.setattr(local_cli, "known_status", lambda k, _path="": states[k])
    cfg = AmadeusConfig(base_dir=tmp_path, dialogue={"teaching_model": "local-cli:claude"})
    TeachingChoice.restore(cfg)
    builder = SimpleNamespace(teaching_head=lambda: MSGS[:2])
    loop = SimpleNamespace(teach_llm=Client(cfg), teach_fallback=None, builder=builder)
    svc, hub = DialogueService("core"), Hub(0)
    svc.teaching = TeachingChoice(cfg, loop, lambda: (Client(cfg), "behind"), log=lambda _m: None)
    svc.register(hub)
    return hub, loop, tmp_path / "data" / "state" / "teaching_model.json"


def test_routes_switch_at_once_and_survive_a_restart(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    hub, loop, path = core(tmp_path, monkeypatch)
    code, got = hub._get("api/teaching-model")
    assert code == 200 and (got["model"], got["effort"], got["efforts"]) == (SONNET, "medium", ["low", "medium", "high"])
    assert [m["name"] for m in got["models"]] == ["Claude Sonnet", "Claude Opus", "Claude Haiku", "Codex 6.2 Astra"] and not path.exists()
    old = loop.teach_llm
    code, got = hub._post("api/teaching-model", {"model": OPUS, "effort": "high"})
    assert code == 200 and got["changed"] is True and (got["model"], got["effort"]) == (OPUS, "high")
    assert loop.teach_llm.at == (OPUS, "high") and loop.teach_llm.warmed == 1 and old.closed and loop.teach_fallback == "behind"
    assert json.loads(path.read_text(encoding="utf-8")) == {"model": OPUS, "effort": "high"}
    now = loop.teach_llm
    assert hub._post("api/teaching-model", {"model": OPUS})[1]["changed"] is False and loop.teach_llm is now and not now.closed
    assert hub._post("api/teaching-model", {"effort": "low"})[0] == 200 and loop.teach_llm.at == (OPUS, "low") and now.closed
    hub, loop, _ = core(tmp_path, monkeypatch)                         # a new core
    assert loop.teach_llm.at == (OPUS, "low") and hub._get("api/teaching-model")[1]["model"] == OPUS
    assert hub._post("settings/teaching", {"model": "claude"})[1]["changed"] is False     # Settings keeps the model of the same CLI
    assert hub._post("settings/teaching", {"model": "codex"})[0] == 200 and loop.teach_llm.at == (CODEX, "low")


def test_bad_or_unusable_choices_change_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    hub, loop, path = core(tmp_path, monkeypatch, codex=local_cli.SIGNED_OUT)
    old = loop.teach_llm
    for bad in ({}, {"model": "gpt"}, {"model": "local-cli:claude/x"}, {"model": ["x"]}, {"effort": "huge"}, {"effort": 1}):
        assert hub._post("api/teaching-model", bad)[0] == 400, bad
    assert hub._post("api/teaching-model", {"model": CODEX}) == (409, {"ok": False, "error": "not signed in"})
    assert hub._get("api/teaching-model")[1]["models"][-1]["status"] == "not signed in"
    monkeypatch.setattr(TeachingChoice, "_save", lambda _s: (_ for _ in ()).throw(OSError()))
    assert hub._post("api/teaching-model", {"effort": "high"})[0] == 500
    assert loop.teach_llm is old and not old.closed and not path.exists()
    assert hub._get("api/teaching-model")[1]["effort"] == "medium"
    assert DialogueService("core").set_teaching_model({"effort": "low"})[0] == 409


@pytest.mark.parametrize("text", ["", "[]", '{"model": "local-cli:nope", "effort": "huge"}', '{"model": 3, "effort": []}'])
def test_a_broken_state_file_leaves_the_config(text: str, tmp_path: Path) -> None:
    path = tmp_path / "data" / "state" / "teaching_model.json"
    path.parent.mkdir(parents=True)
    path.write_text(text, encoding="utf-8")
    cfg = AmadeusConfig(base_dir=tmp_path, dialogue={"teaching_model": SONNET})
    TeachingChoice.restore(cfg)
    assert (cfg.dialogue.teaching_model, cfg.dialogue.teaching_effort) == (SONNET, "medium")


def test_the_list_never_waits_for_a_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    exe = tmp_path / "claude"
    exe.write_text("#!/bin/sh\nsleep 1\nexit 0\n", encoding="utf-8")
    exe.chmod(0o755)
    monkeypatch.setattr(local_cli, "find_cli", lambda kind, _path="": str(exe) if kind == "claude" else None)
    monkeypatch.setattr(local_cli, "_status", {})
    choice = TeachingChoice(AmadeusConfig(base_dir=tmp_path), SimpleNamespace(teach_llm=None), lambda: (None, None))
    t0 = time.monotonic()
    first = [m["status"] for m in choice.switcher()["models"]]
    assert time.monotonic() - t0 < 0.5 and first == ["", "", "", "not installed"]
    assert wait(lambda: choice.switcher()["models"][0]["status"] == "ready")


# --- the page -------------------------------------------------------------------------------------------------------------------

def test_the_switcher_stands_left_of_the_mic() -> None:
    html = (ROOT / "ui" / "index.html").read_text(encoding="utf-8")
    line = html[html.index('<div class="line">') : html.index("</section>", html.index('<div class="line">'))]
    assert line.index('id="mdl"') < line.index('id="wmic"') and re.search(r'id="mdlPop"[^>]*hidden', line)
