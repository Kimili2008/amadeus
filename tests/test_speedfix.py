"""SPEEDFIX: plug-and-play app discovery, the zero-token fast path on the raw words, unanchored request matching,
replace-on-new-task, the short honest reply wait, AX targeting, intent replay keys (verified runs only), dialogue
token logging, and the lock / confirm invariants. Nothing here runs a real command: every shell is a fake."""

from __future__ import annotations

import importlib.util
import json
import plistlib
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from core.clock import FakeClock
from core.config import ScreenConfig
from core.screen import (LINE_LOCK_REFUSED, LINE_SCREEN_DONE, LINE_SCREEN_FAILED, LINE_SCREEN_UNVERIFIED, RUNNING_NOTE, SCREEN_BUSY_NOTE,
                         SCREEN_PENDING_NOTE, SCREEN_REPLACE_NOTE, ScreenController, ScreenPrefs, is_nudge,
                         match_screen_request)  # fmt: skip
from core.screen_fast import (AppIndex, AppInfo, ReplayCache, StepRunner, command_candidates, default_handler,
                              intent_key, plan_free)  # fmt: skip
from tests.test_screen import BLOCKLIST, T0, Audit, FakeLock
from tests.test_screen_saving import Shell, Sup

CHROME = AppInfo("com.google.Chrome", "/Applications/Google Chrome.app", "Google Chrome", ("google chrome", "chrome"))
OUTLOOK = AppInfo("com.microsoft.Outlook", "/Applications/Microsoft Outlook.app", "Microsoft Outlook",
                  ("microsoft outlook",))  # fmt: skip
APPS = [
    AppInfo("com.apple.Notes", "/System/Applications/Notes.app", "Notes", ("notes",)),
    AppInfo("com.apple.Safari", "/Applications/Safari.app", "Safari", ("safari",)),
    AppInfo("com.apple.mail", "/System/Applications/Mail.app", "Mail", ("mail",)),
    AppInfo("com.valvesoftware.steam", "/Applications/Steam.app", "Steam", ("steam",)),
    AppInfo("com.microsoft.VSCode", "/Applications/Visual Studio Code.app", "Visual Studio Code",
            ("visual studio code", "code")),
    CHROME, OUTLOOK,
]  # fmt: skip
HANDLERS = {"https": "com.google.chrome", "mailto": "com.microsoft.outlook"}
BROWSER_ZH = "\u6d4f\u89c8\u5668"
MAILBOX_ZH = "\u90ae\u7bb1"
OPEN_ZH = "\u6253\u5f00"

# the 01:15-01:19 live turns (SPEED-DIAG-REPORT T1, T2, T3, T5)
T1 = "Alright, just a few minutes, and we will end this. First, can you open the browser to find tomorrow's weather"
T1_SHORT = "Alright, just a few minutes… can you open the browser to find tomorrow's weather"
T2 = "Okay, please open the browser."
T3 = "Please search tomorrow's weather in London."
T5 = "All right, can you open the browser and search the weather?"


def index(handlers: dict[str, str] | None = None) -> AppIndex:
    h = HANDLERS if handlers is None else handlers
    return AppIndex(scan=lambda: list(APPS), handler=lambda s: h.get(s))


@pytest.fixture
def blockfile(tmp_path: Path) -> Path:
    p = tmp_path / "blocklist.yaml"
    p.write_text(BLOCKLIST, encoding="utf-8")
    return p


def make(blockfile: Path, tmp_path: Path, *, phase: str = "idle", policy: str = "risky", wait: float = 0.3,
         front: tuple[str | None, str | None] = (None, None), front_bundle: str | None = "com.apple.Notes",
         **cfg_kw: Any) -> tuple[ScreenController, Audit, list, Shell]:  # fmt: skip
    cfg = ScreenConfig(confirm_policy=policy, reply_wait_s=wait, watchdog_s=0.2, blocklist_file=str(blockfile),
                       **{"enabled": True, **cfg_kw})  # fmt: skip
    said: list[str] = []
    audit = Audit()
    sh = Shell()
    idx = index()
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / "ffc").write_text("")
    ctl = ScreenController(cfg, audit=audit, clock=FakeClock(T0), lock=FakeLock(phase), publish=lambda n, p: None,
                           speak=said.append, prefs=ScreenPrefs(None, policy), supervisor=Sup(), base_dir=tmp_path,
                           front=lambda: front, front_bundle=lambda: front_bundle, index=idx,
                           runner=StepRunner(tmp_path / "ffc", idx, sh=sh))  # fmt: skip
    ctl._say = said.append  # type: ignore[method-assign]
    return ctl, audit, said, sh


def wait_for(cond: Any, timeout: float = 3.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.02)
    return cond()


# --- A. plug-and-play app discovery ----------------------------------------------------------------------------


def test_generic_names_follow_the_default_handlers() -> None:
    idx = index()
    for name in ("browser", "the browser", "the web browser", "my browser", "default browser", BROWSER_ZH,
                 "browser app"):  # fmt: skip
        assert idx.resolve(name) == CHROME, name
    for name in ("mail", "email", "my email", "the mail app", MAILBOX_ZH):
        assert idx.resolve(name) == OUTLOOK, name
    other = index({"https": "com.apple.safari", "mailto": "com.apple.mail"})  # another Mac, other defaults
    assert other.resolve("the browser").name == "Safari" and other.resolve("email").name == "Mail"


def test_default_handler_falls_back_when_unknown_or_broken() -> None:
    def boom(_s: str) -> str:
        raise OSError("no LaunchServices")

    idx = AppIndex(scan=lambda: list(APPS), handler=boom)
    assert idx.resolve("browser").name == "Safari" and idx.resolve("email").name == "Mail"
    gone = index({"https": "org.example.notinstalled"})
    assert gone.resolve("browser").name == "Safari"  # the default app is not in the scan: Safari


def test_default_handler_reads_launchservices(tmp_path: Path) -> None:
    calls: list[list[str]] = []

    def sh(argv: list[str]) -> tuple[int, str]:
        calls.append(argv)
        return 0, "com.Google.Chrome\n"

    assert default_handler("https", sh=sh) == "com.google.chrome"
    assert calls[0][:3] == ["osascript", "-l", "JavaScript"] and "https://example.com" in calls[0][-1]
    plist = tmp_path / "ls.plist"
    plist.write_bytes(plistlib.dumps({"LSHandlers": [{"LSHandlerURLScheme": "mailto",
                                                      "LSHandlerRoleAll": "com.microsoft.Outlook"}]}))  # fmt: skip
    assert default_handler("mailto", sh=lambda a: (1, "error"), plist=plist) == "com.microsoft.outlook"
    assert default_handler("https", sh=lambda a: (1, ""), plist=plist) is None


def test_installed_apps_match_fuzzily_without_a_table() -> None:
    idx = index()
    assert idx.resolve("outlook") == OUTLOOK  # a word of "Microsoft Outlook"
    assert idx.resolve("chrom") == CHROME  # a prefix
    assert idx.resolve("visual studio code").name == "Visual Studio Code"
    assert idx.resolve("the steam app").name == "Steam"
    assert idx.resolve("door") is None and idx.resolve("a new tab") is None and idx.resolve("xy") is None


def test_app_scan_reads_display_names(tmp_path: Path) -> None:
    app = tmp_path / "Foo Writer.app" / "Contents"
    app.mkdir(parents=True)
    (app / "Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": "org.example.foowriter",
                                                     "CFBundleDisplayName": "Foo Writer Pro"}))  # fmt: skip
    idx = AppIndex([tmp_path], handler=lambda s: None)
    assert idx.resolve("foo writer pro").bundle == "org.example.foowriter"
    assert idx.resolve("open foo writer".removeprefix("open ")).bundle == "org.example.foowriter"


# --- B. zero-token fast path on the raw words --------------------------------------------------------------


def _urls(steps: Any) -> list[tuple[str, str]]:
    return [(s.target, s.app) for s in steps or []]


def test_raw_live_turns_plan_without_the_model() -> None:
    idx = index()
    for text in (T1, T1_SHORT):
        steps = plan_free(text, idx)
        assert steps and steps[0].kind == "url" and steps[0].app == CHROME.path, text
        assert "tomorrow%27s+weather" in steps[0].target
    assert plan_free(T2, idx)[0].target == CHROME.path  # open the default browser
    london = plan_free(T3, idx)
    assert london and "tomorrow%27s+weather+in+london" in london[0].target and london[0].app == ""
    t5 = plan_free(T5, idx)
    assert t5 and t5[0].app == CHROME.path and "q=the+weather" in t5[0].target


def test_generic_mail_multiword_apps_and_cjk() -> None:
    idx = index()
    assert plan_free("could you open my email please", idx)[0].target == OUTLOOK.path
    assert plan_free("open visual studio code", idx)[0].line == 'open "Visual Studio Code"'
    assert plan_free(OPEN_ZH + BROWSER_ZH, idx)[0].target == CHROME.path
    assert plan_free("search for cats in the web browser", idx)[0].app == CHROME.path
    assert "q=cats" in plan_free("look up cats online", idx)[0].target


def test_only_the_last_sentence_and_no_partial_jobs() -> None:
    idx = index()
    assert plan_free("open safari. then log into my bank", idx) is None  # more was asked: the model does it
    assert plan_free("open notes and find my shopping list", idx) is None  # an in-app search
    assert plan_free("open the door", idx) is None
    assert plan_free("Open Safari. Thanks!", idx)[0].line == 'open "Safari"'
    assert command_candidates(T1_SHORT)[-1] == "open the browser to find tomorrow's weather"


def test_direct_path_runs_the_raw_turn_in_under_a_second_with_no_tokens(blockfile: Path, tmp_path: Path) -> None:
    ctl, audit, said, sh = make(blockfile, tmp_path)
    assert ctl.direct_ok(T1)
    t0 = time.monotonic()
    out = ctl.run_and_report(T1)
    assert time.monotonic() - t0 < 1.0
    assert out["ok"] and out["via"] == "free" and said == [LINE_SCREEN_DONE]
    assert sh.calls[0][:3] == ["open", "-a", CHROME.path] and "google.com/search" in sh.calls[0][3]
    assert ctl.supervisor.started == 0 and ctl.meter.used_today() == 0  # no sidecar, no model tokens
    assert ctl.direct_ok("why didn't it open the browser?") is False


# --- B. unanchored matching ---------------------------------------------------------------------------------


def test_chatter_before_the_ask_still_matches() -> None:
    for text in (T1, T1_SHORT, T2, T3, T5, "Hmm, it's late. Could you open Notes",
                 "Sorry, I was thinking about dinner. Please search for pasta recipes"):  # fmt: skip
        assert match_screen_request(text), text
    screen = SimpleNamespace(cfg=SimpleNamespace(enabled=True), busy=lambda: False, recent=lambda: False)
    from core.dialogue.service import screen_turn_notes

    assert screen_turn_notes(screen, T1, {}) == [SCREEN_PENDING_NOTE]


def test_exclusions_still_hold() -> None:
    for text in ("don't open the browser", "I'll try to send it later", "I had to open the door yesterday",
                 "why didn't it open?", "open the window", "turn off the lights", "start study mode",
                 "Long day. Can you explain recursion", "x" * 300):  # fmt: skip
        assert not match_screen_request(text), text


# --- B. replace on a new task --------------------------------------------------------------------------------


def _start_model(ctl: ScreenController, text: str) -> dict:
    ctl.supervisor.task_state = "active"
    return ctl.run_task(text)


def test_new_request_replaces_the_running_task(blockfile: Path, tmp_path: Path) -> None:
    ctl, audit, said, sh = make(blockfile, tmp_path, wait=0.1)
    first = _start_model(ctl, "reply to Olivia's email saying yes")
    assert first["state"] == "running" and ctl.busy()
    old = ctl._task
    ctl.note_utterance("cancel that, open the browser and search the weather")  # NATIVE1: explicit replace
    out = ctl.run_task("open the browser and search the weather")
    assert "error" not in out and out["ok"] and out["via"] == "free"
    assert old.done.is_set() and old.stop_reason == "replaced" and old.summary.startswith("stopped (replaced")
    assert ("freefall_stop", {}) in ctl.supervisor.calls and ctl.supervisor.killed == 0  # warm sidecar stays
    time.sleep(0.3)
    assert LINE_SCREEN_FAILED not in said  # the replaced task says nothing


def test_a_nudge_or_the_same_request_does_not_restart(blockfile: Path, tmp_path: Path) -> None:
    ctl, _a, _s, _sh = make(blockfile, tmp_path, wait=0.1)
    _start_model(ctl, "reply to Olivia's email saying yes")
    old = ctl._task
    ctl.note_utterance("did you open it? please open it")
    out = ctl.run_task("open the email")
    assert out["state"] == "running" and ctl._task is old and not old.done.is_set()
    out = ctl.run_task("Reply to Olivia's email saying yes.")
    assert out["state"] == "running" and ctl._task is old
    assert is_nudge("\u55ef\uff0c\u4f60\u6253\u5f00\u4e86\u5417\uff1f\u8bf7\u4f60\u6253\u5f00\u3002")


def test_busy_turn_notes_replace_or_wait() -> None:
    from core.dialogue.service import screen_turn_notes

    busy = SimpleNamespace(cfg=SimpleNamespace(enabled=True), busy=lambda: True, recent=lambda: True)
    assert screen_turn_notes(busy, T3, {}) == [SCREEN_REPLACE_NOTE]
    assert screen_turn_notes(busy, "did you open the browser yet? open it", {}) == [SCREEN_BUSY_NOTE]
    assert "Never refuse" in SCREEN_REPLACE_NOTE and "screen_task" in SCREEN_REPLACE_NOTE


# --- B. ~2 s honest reply + completion announcement --------------------------------------------------------


def test_reply_wait_default_is_two_seconds() -> None:
    assert ScreenConfig().reply_wait_s == 2.0


def test_running_reply_is_honest_and_the_result_is_announced(blockfile: Path, tmp_path: Path) -> None:
    ctl, _a, said, _sh = make(blockfile, tmp_path, wait=0.2)
    t0 = time.monotonic()
    out = _start_model(ctl, "reply to Olivia's email saying yes")
    assert time.monotonic() - t0 < 1.5
    assert out["state"] == "running" and out["finished"] is False and out["note"] == RUNNING_NOTE
    assert "NOT FINISHED" in RUNNING_NOTE and "Never say it is done" in RUNNING_NOTE
    assert said == []
    ctl.supervisor.task_state = "done"
    # AMA-63: THIN-FREEFALL A16 - a done with no screen check behind it is "couldn't confirm", never "Done."
    assert wait_for(lambda: said == [LINE_SCREEN_UNVERIFIED]) and LINE_SCREEN_DONE not in said


def test_a_failed_running_task_announces_failure(blockfile: Path, tmp_path: Path) -> None:
    ctl, _a, said, _sh = make(blockfile, tmp_path, wait=0.1)
    _start_model(ctl, "reply to Olivia's email saying yes")
    ctl.supervisor.task_state = "stopped"
    assert wait_for(lambda: said == [LINE_SCREEN_FAILED])


# --- C. AX targeting -----------------------------------------------------------------------------------------


def test_generic_and_frontmost_targets(blockfile: Path, tmp_path: Path) -> None:
    ctl, _a, _s, sh = make(blockfile, tmp_path, front_bundle="com.google.Chrome")
    assert ctl._target_for("in the browser click the first result") == "com.google.Chrome"
    assert ctl._target_for("scroll down the page and read the headline") == "com.google.Chrome"  # front browser
    assert ctl._target_for("write a reply in my email") == "com.microsoft.Outlook"
    notes, _a, _s, _sh = make(blockfile, tmp_path / "n", front_bundle="com.apple.Notes")
    assert notes._target_for("scroll down the page") is None  # Notes in front: whole display
    # AMA-63: THIN-FREEFALL A10 - the target is only brought to the front now, so ax_first no longer turns it off


def test_model_task_brings_the_target_up_first(blockfile: Path, tmp_path: Path) -> None:
    ctl, audit, _s, sh = make(blockfile, tmp_path, wait=0.1)
    _start_model(ctl, "in the browser click the first result")
    assert ["open", "-b", "com.google.Chrome"] in sh.calls
    row = next(r for r in audit.rows if r["type"] == "screen_task" and r["params"].get("via") == "model")
    assert row["params"]["target"] == "com.google.Chrome"


# AMA-63: the `verify` URL shortcut, url_shows_task and the post-submit load wait were removed on purpose
# (THIN-FREEFALL A14), so their tests are gone.


# --- C. replay key and verified-only cache; dialogue tokens ---------------------------------------------------


def test_intent_key_ignores_wrappers_and_paraphrase() -> None:
    k = intent_key("open the browser")
    assert intent_key("Okay, can you please open the web browser for me?") == k == intent_key("Open my browser.")
    assert intent_key("reply to my email from Olivia") == "reply to mail from olivia"


# AMA-63: the replay cache left the pipeline on purpose (THIN-FREEFALL A15): its key test is gone.


def test_unverified_done_is_not_logged_as_done_nor_cached(blockfile: Path, tmp_path: Path) -> None:
    ctl, audit, said, _sh = make(blockfile, tmp_path, wait=3.0)
    sup = ctl.supervisor
    sup.task_state = "active"
    import threading

    def brain() -> None:
        time.sleep(0.3)
        for line in ('open "TextEdit"', "press cmd+q"):
            verb = line.split()[0]
            ctl.hook({"kind": "check", "verb": verb, "line": line, "mutating": True})
            ctl.hook({"kind": "result", "verb": verb, "line": line, "ok": True})
        ctl.hook({"kind": "acting", "verb": "done", "line": 'done "quit TextEdit"'})
        sup.task_state = "stopped"

    threading.Thread(target=brain, daemon=True).start()
    out = ctl.run_task("quit textedit")
    assert out["state"] == "done" and out.get("verified") is False
    rows = [r for r in audit.rows if r["type"] == "screen_task"]
    assert rows[-1]["status"] == "unverified"
    assert not hasattr(ctl, "cache")  # AMA-63: no replay cache at all any more (THIN-FREEFALL A15)


def test_dialogue_model_tokens_are_logged(tmp_path: Path) -> None:
    from core.dialogue.loop import DialogueLoop
    from core.dialogue.service import dialogue_usage_sink
    from core.llm.base import LLMResponse, Usage

    path = tmp_path / "llm_usage.jsonl"

    class Client:
        provider, model = "openrouter", "test/model"

        def complete(self, msgs: Any, **kw: Any) -> LLMResponse:
            return LLMResponse("hello", "openrouter", "test/model", Usage(1200, 40, 1240))

    loop = DialogueLoop(Client(), None, None, FakeClock(T0))  # type: ignore[arg-type]
    loop.usage_sink = dialogue_usage_sink(path, FakeClock(T0))
    text, _calls = loop._call(Client(), [], [], False)
    assert text == "hello"
    row = json.loads(path.read_text(encoding="utf-8").splitlines()[-1])
    assert row["batch_id"] == "dialogue" and row["input_tokens"] == 1200 and row["output_tokens"] == 40 and row["ok"]


# --- invariants: study lock, risky confirm card --------------------------------------------------------------


def test_study_lock_still_refuses_on_the_fast_path(blockfile: Path, tmp_path: Path) -> None:
    ctl, audit, said, sh = make(blockfile, tmp_path, phase="locked")
    out = ctl.run_task("open steam")
    assert out["ok"] is False and out.get("refused") and LINE_LOCK_REFUSED in said
    out = ctl.run_task("open youtube.com")  # a blocked site (video) on the fast path
    assert out["ok"] is False and out.get("refused")
    assert not any(c[0] == "open" for c in sh.calls)
    # a Google search is a search_engines block, which this blocklist puts in sleep mode only
    ctl.gate.lock.kind = "sleep"
    out = ctl.run_and_report(T5)
    assert out["ok"] is False and out.get("refused")
    assert not any(c[0] == "open" for c in sh.calls)


def test_risky_shortcut_still_asks_with_the_card(blockfile: Path, tmp_path: Path) -> None:
    ctl, audit, said, sh = make(blockfile, tmp_path)
    asked: list[dict] = []
    ctl.confirm_fn = lambda a: (asked.append(a), "cancel")[1]
    out = ctl.run_task("press cmd+shift+d")
    assert out["ok"] is False and asked and asked[0]["policy"] == "risky"
    assert said, "the confirm question is spoken"
    assert not any("act" in c for c in sh.calls)
    # AMA-63: since CONFIRM-FIX a "no" stops the task, so every later step is refused outright (stricter than a card)
    assert ctl.hook({"kind": "check", "verb": "press", "line": "press cmd+shift+d", "mutating": True})["allow"] is False
    fresh, *_ = make(blockfile, tmp_path / "fresh")
    assert fresh.hook({"kind": "check", "verb": "press", "line": "press cmd+shift+d", "mutating": True})["confirm"]
