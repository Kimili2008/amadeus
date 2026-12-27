"""AMA-63: AMA-62 scratch checks promoted to tests (compiled-binary card rules in core/tools/local.py, the
Cmd+Shift+D classifier with fake menus) and the close-window / quit-app rule: no card, honest audit note (AMA-64)."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import pytest

from core import language, screen_confirm
from core.screen import _Task
from core.tools.local import LocalTools
from tests.test_screen_saving import BLOCKLIST, make

CLEAN = '#include <cstdio>\nint main(){int a=0,b=1;for(int i=0;i<10;i++){printf("%d\\n",a);int t=a+b;a=b;b=t;}}\n'
RISKY = '#include <cstdlib>\nint main(){return system("echo hi");}\n'
GPP = shutil.which("g++")
needs_gpp = pytest.mark.skipif(GPP is None, reason="g++ is not installed on this machine")


@pytest.fixture(autouse=True)
def _langs() -> Any:
    language.reset_for_tests(voice="en", subtitle="en")
    yield
    language.reset_for_tests()


# --- AMA-62: compiled-binary card rules ----------------------------------------------------------------------


def _tools(tmp_path: Path) -> tuple[LocalTools, list[dict[str, Any]]]:
    asked: list[dict[str, Any]] = []
    return LocalTools(confirm=lambda a: asked.append(a) or "cancel", speak=lambda s: None, default_cwd=tmp_path), asked


@needs_gpp
def test_own_source_and_plain_build_runs_with_no_card(tmp_path: Path) -> None:
    t, asked = _tools(tmp_path)
    assert t.write_file({"path": str(tmp_path / "fib.cpp"), "content": CLEAN})["ok"]
    out = t.run_shell({"command": "g++ fib.cpp -o fib && ./fib"})
    assert out.get("ok") and asked == [] and "34" in str(out)
    assert t.run_shell({"command": "./fib"}).get("ok") and asked == []  # a later run of the same binary


@needs_gpp
def test_heredoc_source_then_build_runs_with_no_card(tmp_path: Path) -> None:
    t, asked = _tools(tmp_path)
    out = t.run_shell({"command": f"cat > h.cpp <<'EOF'\n{CLEAN}EOF\ng++ h.cpp -o h && ./h"})
    assert out.get("ok") and asked == []


@needs_gpp
def test_system_call_in_the_source_asks(tmp_path: Path) -> None:
    t, asked = _tools(tmp_path)
    t.write_file({"path": str(tmp_path / "r.cpp"), "content": RISKY})
    out = t.run_shell({"command": "g++ r.cpp -o r && ./r"})
    assert asked and out.get("cancelled")


@needs_gpp
def test_user_written_source_asks(tmp_path: Path) -> None:
    t, asked = _tools(tmp_path)
    (tmp_path / "u.cpp").write_text(CLEAN, encoding="utf-8")  # not written by this session's tools
    out = t.run_shell({"command": "g++ u.cpp -o u && ./u"})
    assert asked and out.get("cancelled")


@needs_gpp
def test_changed_binary_asks(tmp_path: Path) -> None:
    t, asked = _tools(tmp_path)
    t.write_file({"path": str(tmp_path / "fib.cpp"), "content": CLEAN})
    assert t.run_shell({"command": "g++ fib.cpp -o fib"}).get("ok") and asked == []
    with open(tmp_path / "fib", "ab") as f:
        f.write(b"\0changed")
    out = t.run_shell({"command": "./fib"})
    assert asked and out.get("cancelled")


@needs_gpp
def test_define_flag_asks(tmp_path: Path) -> None:
    t, asked = _tools(tmp_path)
    t.write_file({"path": str(tmp_path / "fib.cpp"), "content": CLEAN})
    out = t.run_shell({"command": "g++ -DX=1 fib.cpp -o fib && ./fib"})
    assert asked and out.get("cancelled")


@pytest.mark.parametrize("cmd", ["rm notes.txt", "curl -X POST -d a=1 https://example.com/x"])
def test_rm_and_curl_post_ask(tmp_path: Path, cmd: str) -> None:
    (tmp_path / "notes.txt").write_text("keep", encoding="utf-8")
    t, asked = _tools(tmp_path)
    out = t.run_shell({"command": cmd})
    assert asked and out.get("cancelled") and (tmp_path / "notes.txt").exists()


# --- AMA-62: Cmd+Shift+D classifier with fake menus ----------------------------------------------------------


@pytest.mark.parametrize("title,want", [
    ("Desktop", None), ("Send", "send"), (chr(0x53D1) + chr(0x9001), "send"), (None, "send"), ("ERR", "send"),
])
def test_cmd_shift_d_reads_the_front_menu(title: Any, want: Any) -> None:
    def lookup(keys: frozenset[str]) -> str | None:
        if title == "ERR":
            raise RuntimeError("no access")
        return title

    assert screen_confirm.shortcut_kind("press cmd+shift+d", lookup=lookup) == want


def test_always_send_and_delete_shortcuts_ignore_the_menu() -> None:
    desk = lambda keys: "Desktop"  # noqa: E731
    assert screen_confirm.shortcut_kind("press cmd+return", lookup=desk) == "send"
    assert screen_confirm.shortcut_kind("press ctrl+return", lookup=desk) == "send"
    assert screen_confirm.shortcut_kind("press cmd+delete", lookup=desk) == "delete"


def test_conftest_never_reads_the_real_menu_bar() -> None:
    assert screen_confirm.front_menu_item(frozenset({"cmd", "shift", "d"})) is None


# --- AMA-63: close a window / quit an app --------------------------------------------------------------------


@pytest.fixture
def blockfile(tmp_path: Path) -> Path:
    p = tmp_path / "blocklist.yaml"
    p.write_text(BLOCKLIST, encoding="utf-8")
    return p


def _ctl(blockfile: Path, tmp_path: Path, front: str | None, policy: str = "risky") -> tuple[Any, Any, list]:
    ctl, audit, *_ = make(blockfile, tmp_path, policy=policy)
    ctl.prefs.policy = policy
    ctl._front_bundle = lambda: front  # type: ignore[method-assign]
    ctl._task = _Task(1, "close this window, then quit your own app", 0.0)
    asked: list[dict[str, Any]] = []
    ctl.confirm_fn = lambda a: asked.append(a) or "confirm"
    return ctl, audit, asked


def _confirm(ctl: Any, line: str, verb: str = "press", summary: str = "") -> dict[str, Any]:
    return ctl.hook({"kind": "confirm", "line": line, "verb": verb, "summary": summary or line,
                     "reason": "risk 1.00 >= 0.6"})  # fmt: skip


def _check(ctl: Any, line: str, verb: str = "press") -> dict[str, Any]:
    return ctl.hook({"kind": "check", "line": line, "verb": verb, "mutating": True})


def _note(audit: Any) -> str:
    return [r for r in audit.rows if r["type"] == "screen_confirm"][-1]["note"]


@pytest.mark.parametrize("front", ["com.apple.TextEdit", "com.apple.finder", None])
@pytest.mark.parametrize("line,kind", [("press cmd+q", "quit"), ("press cmd+option+w", "close_all"),
                                       ("press cmd+w", "close")])
def test_close_and_quit_never_ask(blockfile: Path, tmp_path: Path, front: Any, line: str, kind: str) -> None:
    """AMA-64: closing a window or quitting an app runs with no card, in any app; the audit names why."""
    ctl, audit, asked = _ctl(blockfile, tmp_path, front)
    assert _check(ctl, line)["confirm"] is False
    assert _confirm(ctl, line) == {"approved": True} and asked == []
    assert _note(audit) == f"{kind}: no card by design"


@pytest.mark.parametrize("line", ["press cmd+q", "press cmd+w", "press cmd+option+w"])
def test_amadeus_closing_itself_never_asks(blockfile: Path, tmp_path: Path, line: str) -> None:
    ctl, audit, asked = _ctl(blockfile, tmp_path, "com.kimi.amadeus")
    assert _check(ctl, line)["confirm"] is False
    assert _confirm(ctl, line) == {"approved": True} and asked == []
    assert _note(audit) == "own app"


@pytest.mark.parametrize("summary", ["click the red close button of the TextEdit window", "click Quit TextEdit"])
def test_clicking_a_close_or_quit_control_never_asks(blockfile: Path, tmp_path: Path, summary: str) -> None:
    ctl, audit, asked = _ctl(blockfile, tmp_path, "com.apple.TextEdit")
    _confirm(ctl, "click 14 12", verb="click", summary=summary)
    assert asked == [] and _note(audit).endswith("no card by design")


def test_vendor_flag_alone_is_named_honestly(blockfile: Path, tmp_path: Path) -> None:
    ctl, audit, asked = _ctl(blockfile, tmp_path, "com.apple.TextEdit")
    _confirm(ctl, "click 300 200", verb="click", summary="click the Bold button")
    assert asked == [] and _note(audit) == "vendor flag only: no amadeus risky kind"


def test_policy_off_still_means_off_and_every_unchanged(blockfile: Path, tmp_path: Path) -> None:
    off, audit, asked = _ctl(blockfile, tmp_path, "com.apple.TextEdit", policy="off")
    assert _confirm(off, "press cmd+q") == {"approved": True} and asked == []
    assert _note(audit) == "policy off"
    every, _a, asked_every = _ctl(blockfile, tmp_path / "e", "com.kimi.amadeus", policy="every")
    _confirm(every, "press cmd+q")
    assert len(asked_every) == 1


def test_typing_the_words_close_or_quit_is_not_a_close(blockfile: Path, tmp_path: Path) -> None:
    assert screen_confirm.close_kind('type "quit smoking"', 'type "quit smoking"', "type") is None
    assert screen_confirm.close_kind("press cmd+n") is None and screen_confirm.close_kind("press q") is None
