"""BRIEF-B: read the screen locally as text, at 0 image tokens (escalation tier 3, plus two local tools).

- `ScreenReader.front`   accessibility tree of the front window: app, title, selection, focused element, visible text;
- `ScreenReader.front_ocr`  macOS Vision OCR of the front window, for when the tree is empty or sparse (scan, canvas);
- `ScreenReader.cursor`  the element under the mouse (role, title, value, file / link), else a small OCR crop there.

The native part is one read-only Swift helper (core/native/screenread.swift), built once with swiftc into the data
folder and run as a short process per call. A hung app or a crash costs that one call: every call has a hard timeout.
No accessibility permission = no tree (never a prompt). Each reader has its own switch in `screen.guards`.

Privacy: nothing is read while the study / sleep lock blocks the app, or while macOS secure input is on. Password
fields are never read, key-like strings are redacted, and captures live in a temp folder for the length of one call.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from core.escalation import FrontText
from core.look_only import blocked, secure_input_on

SOURCE = Path(__file__).resolve().parent / "native" / "screenread.swift"
NATIVE = True             # tests/conftest.py turns this off: no test builds or runs the helper unless it asks to
AX_TIMEOUT_S = 2.0        # hard process limit (the helper stops itself at AX_BUDGET_MS)
AX_BUDGET_MS = 1200
OCR_TIMEOUT_S = 6.0
OPAQUE_SHARE = 0.4        # a text-free element this large (picture, canvas, video): the tree does not tell the story
PICTURE_SHARE = 0.08      # from this size on, the text says that a picture is missing from it
OCR_LANGS = "zh-Hans,zh-Hant,en-US"  # Chinese first: with English first Vision drops the Chinese lines (measured)
OCR_SURE = 0.45           # Vision scores correct Chinese lines and the whole fast level 0.5; noise is at 0.3
CROP = (520.0, 180.0)     # points around the cursor

Runner = Callable[..., Any]


def _redact(text: Any) -> str:
    from core.tools.local import redact_secrets

    return str(redact_secrets(str(text or "")))


class Helper:
    """The compiled Swift helper: built in the background on first use, then one short process per call."""

    def __init__(self, bin_dir: str | Path, *, source: Path = SOURCE, runner: Runner = subprocess.run,
                 log: Callable[[str], Any] = lambda _m: None) -> None:  # fmt: skip
        self.bin_dir, self.source, self.runner, self.log = Path(bin_dir), source, runner, log
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self.failed: str | None = None

    def target(self) -> Path:
        digest = hashlib.sha256(self.source.read_bytes()).hexdigest()[:12]
        return self.bin_dir / f"amadeus-screenread-{digest}"

    def ready(self) -> Path | None:
        """The binary, or None (a build then starts in the background; the caller uses the next tier)."""
        if not NATIVE or sys.platform != "darwin":
            return None
        try:
            exe = self.target()
        except OSError:
            return None
        shipped = self.source.parent / "bin" / exe.name   # the packaged app brings it built: a user's Mac has no swiftc
        if shipped.is_file():
            return shipped
        if exe.is_file():
            return exe
        self.warm()
        return None

    def warm(self) -> threading.Thread | None:
        if not NATIVE or sys.platform != "darwin" or self.failed:
            return None
        with self._lock:
            if self._thread is None:
                self._thread = threading.Thread(target=self.build, name="amadeus-screenread-build", daemon=True)
                self._thread.start()
            return self._thread

    def build(self) -> bool:
        exe = self.target()
        if exe.is_file():
            return True
        tmp = exe.with_name(f"{exe.name}.{os.getpid()}.tmp")
        try:
            # without developer tools /usr/bin/swiftc opens an install dialog: ask xcode-select first
            if self.runner(["/usr/bin/xcode-select", "-p"], capture_output=True, timeout=5).returncode != 0:
                raise RuntimeError("no developer tools")
            self.bin_dir.mkdir(parents=True, exist_ok=True)
            r = self.runner(["/usr/bin/swiftc", "-O", "-o", str(tmp), str(self.source)], capture_output=True,
                            text=True, timeout=300)  # fmt: skip
            if r.returncode != 0:
                raise RuntimeError("swiftc failed")
            os.replace(tmp, exe)
            return True
        except (OSError, subprocess.SubprocessError, RuntimeError) as exc:
            self.failed = f"{type(exc).__name__}: {exc}"[:200]
            self.log(f"screen read: helper not built ({self.failed}); questions use a screenshot instead")
            return False

    def call(self, args: list[str], timeout_s: float) -> dict[str, Any] | None:
        exe = self.ready()
        if exe is None:
            return None
        try:
            r = self.runner([str(exe), *args], capture_output=True, text=True, timeout=timeout_s)
            out = json.loads(r.stdout)
        except (OSError, subprocess.SubprocessError, ValueError):
            return None
        return out if isinstance(out, dict) and out.get("ok") else None


def content_chars(snap: dict[str, Any]) -> int:
    """Characters of real content (visible text, selection), without control labels and titles."""
    return len(str(snap.get("text") or "").strip()) + len(str(snap.get("selected") or "").strip())


def is_sparse(snap: dict[str, Any], min_chars: int) -> bool:
    """The tree says too little: hardly any text, or most of the window is one element without text."""
    if str(snap.get("selected") or "").strip():
        return False
    return content_chars(snap) < min_chars or float(snap.get("opaque") or 0.0) >= OPAQUE_SHARE


def render(snap: dict[str, Any], max_chars: int) -> str:
    rows = [("App", snap.get("app")), ("Window", snap.get("title")), ("Selected text", snap.get("selected"))]
    f = snap.get("focused") if isinstance(snap.get("focused"), dict) else {}
    focus = " ".join(str(f.get(k) or "") for k in ("role", "title")).strip()
    text = str(snap.get("text") or "").strip()
    value = str(f.get("value") or "").strip()
    if focus:
        rows.append(("Focused element", focus + (f": {value}" if value and value not in text else "")))
    out = [f"{k}: {str(v).strip()}" for k, v in rows if str(v or "").strip()]
    if text:
        out.append("Text:\n" + text + ("\n[...more text not read]" if snap.get("truncated") else ""))
    share = float(snap.get("opaque") or 0.0)
    if share >= PICTURE_SHARE:
        out.insert(0, f"[Not in this text: a picture or drawing that fills {share:.0%} of the window]")
    controls = [str(c) for c in snap.get("controls") or []]
    if controls:
        out.append("Controls: " + ", ".join(controls))
    return _redact("\n".join(out))[:max_chars]


class ScreenReader:
    def __init__(self, helper: Helper, guards: Any, *, screen: Any = None, lock_gate: Any = None,
                 runner: Runner = subprocess.run, secure_check: Callable[[], bool] = secure_input_on) -> None:  # fmt: skip
        self.helper, self.guards, self.screen = helper, guards, screen
        self.lock_gate = lock_gate if lock_gate is not None else getattr(screen, "gate", None)
        self.runner, self.secure_check = runner, secure_check
        self.last_block = ""

    # --- gates -------------------------------------------------------------------------------------------------
    def _allowed(self, front: bool = True) -> bool:
        self.last_block = blocked(self.screen, self.lock_gate, secure_check=self.secure_check, front=front)
        return not self.last_block

    def _app_allowed(self, snap: dict[str, Any]) -> bool:
        """During a lock the app actually read is checked too: it can differ from the front app."""
        gate = self.lock_gate
        try:
            if gate is None or gate.mode() is None:
                return True
            why = gate.check_front(snap.get("bundle") or None, snap.get("url") or None)
        except Exception:  # noqa: BLE001 - fail closed on a broken lock reader
            why = "lock could not be checked"
        if why:
            self.last_block = f"lock: {why}"
        return not why

    @staticmethod
    def _exclude() -> list[str]:
        from core.screen_confirm import OWN_BUNDLES

        return ["--exclude", ",".join(sorted(OWN_BUNDLES))]

    # --- part 1: accessibility tree ------------------------------------------------------------------------------
    def front(self, max_chars: int = 4000, timeout_s: float = AX_TIMEOUT_S) -> dict[str, Any] | None:
        if not self.guards.ax_tree_enabled or not self._allowed():
            return None
        budget = int(min(AX_BUDGET_MS, timeout_s * 600))
        snap = self.helper.call(["front", *self._exclude(), "--max-chars", str(max_chars), "--budget-ms", str(budget)],
                                timeout_s)  # fmt: skip
        if snap is None or not snap.get("trusted") or not self._app_allowed(snap):
            return None
        return snap

    # --- part 2: Vision OCR ----------------------------------------------------------------------------------------
    def _ocr(self, shot: list[str], max_chars: int, timeout_s: float) -> dict[str, Any] | None:
        with tempfile.TemporaryDirectory(prefix="amadeus-ocr-") as d:
            png = os.path.join(d, "s.png")
            try:
                self.runner(["/usr/sbin/screencapture", "-x", "-o", *shot, "-t", "png", png], capture_output=True,
                            timeout=min(4.0, timeout_s))  # fmt: skip
            except (OSError, subprocess.SubprocessError):
                return None
            if not os.path.isfile(png):  # no screen recording permission, or the window is gone
                return None
            return self.helper.call(["ocr", png, "--level", self.guards.ocr_level, "--langs", OCR_LANGS,
                                     "--max-chars", str(max_chars)], timeout_s)  # fmt: skip

    def front_ocr(self, max_chars: int = 4000, timeout_s: float = OCR_TIMEOUT_S) -> FrontText | None:
        if not self.guards.local_ocr_enabled or not self._allowed():
            return None
        win = self.helper.call(["front", "--no-ax", *self._exclude()], AX_TIMEOUT_S)
        if win is None or not win.get("window_id") or not self._app_allowed(win):
            return None
        got = self._ocr(["-l", str(win["window_id"])], max_chars, timeout_s)
        text = "\n".join(str(x.get("text") or "") for x in (got or {}).get("lines") or []).strip()
        if got is None or not text:
            return None
        good = float(got.get("confidence") or 0.0) >= OCR_SURE and len(text) >= self.guards.ax_min_chars
        body = render({"app": win.get("app"), "text": text, "truncated": got.get("truncated")}, max_chars)
        return FrontText(body, "ocr", win.get("bundle") or None, 0.8 if good else 0.3)

    # --- part 3: element under the cursor -------------------------------------------------------------------------
    def cursor_line(self) -> str:
        """One short line for a look-only turn (accessibility only, no capture); "" when there is nothing to say."""
        got = self.cursor(200, ocr=False)
        if not got.get("ok"):
            return ""
        keys = ("app", "role", "title", "description", "value", "filename", "url")
        return "; ".join(f"{k}: {got[k]}" for k in keys if got.get(k))[:300]

    def cursor(self, max_chars: int = 600, *, ocr: bool = True) -> dict[str, Any]:
        """What the mouse is over. {"ok": False, "error"} when it cannot be read."""
        if not self.guards.cursor_element_enabled:
            return {"ok": False, "error": "reading under the cursor is switched off"}
        if not self._allowed(front=False):
            return {"ok": False, "refused": True, "error": self.last_block}
        snap = self.helper.call(["cursor", *self._exclude(), "--max-chars", str(max_chars),
                                 *([] if self.guards.ax_tree_enabled else ["--no-ax"])], AX_TIMEOUT_S)  # fmt: skip
        if snap is None:
            return {"ok": False, "error": "the cursor reader is not available"}
        if not self._app_allowed(snap):
            return {"ok": False, "refused": True, "error": self.last_block}
        out = {k: _redact(snap[k]) for k in ("app", "window", "role", "title", "description", "value", "filename",
                                             "path", "url", "nearby") if str(snap.get(k) or "").strip()}  # fmt: skip
        self._find_path(snap, out)
        out["source"] = "ax"
        if snap.get("secure"):
            return {"ok": True, "app": out.get("app", ""), "role": out.get("role", ""), "value": "(password field)",
                    "source": "ax"}  # fmt: skip
        if not any(out.get(k) for k in ("title", "description", "value", "filename", "path", "url", "nearby")):
            text = self._cursor_ocr(snap) if ocr else {}
            if not text:
                return {"ok": False, **out, "error": "nothing readable under the cursor"}
            out.update(text, source="ocr")
        return {"ok": True, **out}

    @staticmethod
    def _find_path(snap: dict[str, Any], out: dict[str, Any]) -> None:
        """An item that only gives its name, in a window that stands for a folder: name + folder, if it exists."""
        name, doc = str(snap.get("filename") or ""), str(snap.get("document") or "")
        if out.get("path") or not name or "/" in name or not doc.startswith("file://"):
            return
        from urllib.parse import unquote, urlsplit

        p = Path(unquote(urlsplit(doc).path)) / name
        if p.exists():
            out["path"] = str(p)

    def _cursor_ocr(self, snap: dict[str, Any]) -> dict[str, str]:
        if not self.guards.local_ocr_enabled:
            return {}
        x, y = float(snap.get("x") or 0), float(snap.get("y") or 0)
        x0, y0, x1, y1 = x - CROP[0] / 2, y - CROP[1] / 2, x + CROP[0] / 2, y + CROP[1] / 2
        b = snap.get("bounds")
        if not isinstance(b, list) or len(b) != 4:  # no window there (the desktop): nothing to read
            return {}
        x0, y0, x1, y1 = max(x0, b[0]), max(y0, b[1]), min(x1, b[0] + b[2]), min(y1, b[1] + b[3])
        w, h = x1 - x0, y1 - y0
        if w < 8 or h < 8:
            return {}
        got = self._ocr(["-R", f"{x0:.0f},{y0:.0f},{w:.0f},{h:.0f}"], 1000, OCR_TIMEOUT_S)
        lines = [ln for ln in (got or {}).get("lines") or [] if str(ln.get("text") or "").strip()]
        if not lines:
            return {}
        cx, cy = (x - x0) / w, (y - y0) / h

        def gap(ln: dict[str, Any]) -> float:
            bx, by, bw, bh = ln["box"]
            dx = max(bx - cx, 0.0, cx - bx - bw) * w
            dy = max(by - cy, 0.0, cy - by - bh) * h
            return dx * dx + dy * dy

        best = min(lines, key=gap)
        return {"value": _redact(best["text"]), "nearby": _redact(" | ".join(str(ln["text"]) for ln in lines))[:500]}


class AxProvider:
    """Tier 3, first: the accessibility tree. A sparse tree counts as unsure, so the OCR provider is asked next."""

    name = "ax"
    timeout_s = AX_TIMEOUT_S

    def __init__(self, reader: ScreenReader) -> None:
        self.reader = reader

    def read_front(self, *, max_chars: int = 4000, timeout_s: float = AX_TIMEOUT_S) -> FrontText | None:
        snap = self.reader.front(max_chars, timeout_s)
        if snap is None:
            return None
        sure = 0.3 if is_sparse(snap, self.reader.guards.ax_min_chars) else 0.95
        return FrontText(render(snap, max_chars), "ax", snap.get("bundle") or None, sure)


class OcrProvider:
    """Tier 3, second: local Vision OCR of the same window."""

    name = "ocr"
    timeout_s = OCR_TIMEOUT_S

    def __init__(self, reader: ScreenReader) -> None:
        self.reader = reader

    def read_front(self, *, max_chars: int = 4000, timeout_s: float = OCR_TIMEOUT_S) -> FrontText | None:
        return self.reader.front_ocr(max_chars, timeout_s)


def front_window_tool(_args: dict[str, Any]) -> dict[str, Any]:
    from core.escalation import read_front_text

    got = read_front_text()
    if got is None:
        return {"ok": False, "error": "the front window has no text that can be read locally"}
    return {"ok": True, "source": got.source, "text": got.text}


def register_reader_tools(reg: Any, reader: ScreenReader) -> None:
    """The local tools (read-only): one cheap call instead of screenshots."""
    from core.tools.registry import Tier

    none = {"type": "object", "properties": {}, "additionalProperties": False}
    if reader.guards.cursor_element_enabled:
        reg.register("element_under_cursor", tier=Tier.READ_ONLY, schema=none, handler=lambda _a: reader.cursor(),
                     description="Read the item the mouse pointer is over: app, role, text, file path or link. "
                                 "Call it first when the user means the thing under the mouse.")  # fmt: skip
    if reader.guards.ax_tree_enabled or reader.guards.local_ocr_enabled:
        reg.register("read_front_window", tier=Tier.READ_ONLY, schema=none, handler=front_window_tool,
                     description="Read the front window as text: app, title, selected text, visible text.")  # fmt: skip


def install(reg: Any, cfg: Any, screen: Any, lock_gate: Any = None, *,
            log: Callable[[str], Any] = print) -> ScreenReader | None:  # fmt: skip
    """Wire the readers: tier 3 providers (in cost order) and the tools. None when all three are switched off."""
    from core.escalation import register_front_text_provider, unregister_front_text_provider

    guards = cfg.screen.guards
    for name in (AxProvider.name, OcrProvider.name):
        unregister_front_text_provider(name)
    if not (guards.ax_tree_enabled or guards.local_ocr_enabled or guards.cursor_element_enabled):
        return None
    helper = Helper(cfg.resolve(cfg.paths.data_dir) / "bin", log=log)
    reader = ScreenReader(helper, guards, screen=screen, lock_gate=lock_gate)
    if guards.ax_tree_enabled:
        register_front_text_provider(AxProvider(reader))
    if guards.local_ocr_enabled:
        register_front_text_provider(OcrProvider(reader))
    register_reader_tools(reg, reader)
    helper.warm()
    return reader
