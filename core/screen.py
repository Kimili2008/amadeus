"""Screen control: the core drives a Freefall sidecar (github.com/walidboulanouar/freefall, MIT) to open,
click and type on the Mac. Backend only (no on-screen UI here).

Processes (own process group, started on the first task, see `ScreenSupervisor`):
    freefall serve            the brain, loopback only (ports from config `screen.ports`)
    freefall-client connect   the headless client (no menu-bar app, no on-screen companion)
    freefall mcp --http       MCP over HTTP with a random bearer token (memory and env only, never logged)

The vendor patch (scripts/freefall-amadeus.patch) makes the brain call this module's hook server for every
command line before it runs ("check"), for every confirmation ("confirm") and after each posted step
("acting", with the click point in screen points). That is where the hard code rules live:

- Study / sleep lock (LockFlow.phase() == "locked"): nothing on the active mode's blocklist may be opened or
  focused. The task text and every `open` target and typed URL are checked before they run, and a watchdog
  stops the task if the frontmost app or browser tab is on the blocklist. Outside a lock: no restriction.
- Confirm policy (config / Settings): off = no cards (Freefall's hard deny rules still apply);
  risky = Freefall's own send / delete / pay / credential verdicts go to the Amadeus confirm card;
  every = a card before every mutating step. The card is the existing PermissionGate card
  (`tool.pending`, tap or spoken confirm, 30 s timeout = deny).

Kill switch: `stop()` (voice "stop", the screen_stop tool) = freefall_stop, then the process group is killed.
`screen.enabled: false` refuses every task. Each task has a time limit (`task_timeout_s`).

SSE: `screen.state` {state: idle|looking|acting|awaiting_confirm|done|error, task_id, x?, y?, action?, summary?}.
Every task, step, refusal and confirm is audited to data/audit/actions.jsonl (source "screen").
"""

from __future__ import annotations

import hmac
import json
import os
import re
import secrets
import signal
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import yaml

from core import lines, screen_confirm, screen_ui
from core.lines import NEUTRAL
from core.screen_native2 import (DRAW_KINDS, MCP_TOOLS, GateError, LiveState, SpeculativeFeed, draw_line,
                                 gate_mcp_call, live_spec)
from core.screen_decider import (CHAT, SCREEN, Decision, EngineSettings, FastDecider, SessionHistory, keyword_route,
                                 redact_text, wants_queue, wants_replace)
from core.screen_fast import (DEFAULT_SEARCH_URL, GENERIC_TARGETS, AppIndex, FreeStep, StepRunner, UsageMeter,
                              _is_browser, intent_key, normalize, plan_free, split_line)  # fmt: skip

AUDIT_SOURCE = "screen"
STATES = ("idle", "looking", "acting", "awaiting_confirm", "done", "error")
POLICIES = ("off", "risky", "every")
DEFAULT_POLICY = "risky"
MODES = ("drive", "background", "dry-run", "guide")  # NATIVE2: dry-run (inject nothing), guide (show, never act)
ACTING_MODES = ("drive", "background")  # the free path, replay and app activation run only in these
DEFAULT_MODE = "drive"   # FIX: drive (real cursor, app brought to the front) is the default; background in Settings
MUTATING_VERBS = frozenset({"click", "double", "drag", "type", "press", "hold", "scroll", "open", "copy"})

# Fixed lines, as the core says them by itself (core/lines.py: `_say` and `shown_part` put in the active plugin's words)
LINE_LOCK_REFUSED = NEUTRAL["screen_lock_refused"]
LINE_LOCK_STOPPED = NEUTRAL["screen_lock_stopped"]
LINE_CONFIRM = NEUTRAL["screen_confirm"]
LINE_TOKEN_CAP = NEUTRAL["screen_token_cap"]
LINE_SCREEN_DONE = NEUTRAL["screen_done"]
LINE_SCREEN_FAILED = NEUTRAL["screen_failed"]
# THIN-FREEFALL: the brain said done but its check could not confirm it on screen: say so, never "Done."
LINE_SCREEN_UNVERIFIED = NEUTRAL["screen_unverified"]
# SKYDIVE-FIX: the honest ack while the action still runs (a reply that claimed it was already done is replaced)
LINE_SCREEN_WORKING = NEUTRAL["screen_working"]
# BRIEF-A: a paused task asks once (loop guard / task budget); a task waiting for the user gives up once
LINE_PAUSED_LOOP = NEUTRAL["screen_paused_loop"]
LINE_PAUSED_BUDGET = NEUTRAL["screen_paused_budget"]
LINE_WAIT_TIMEOUT = NEUTRAL["screen_wait_timeout"]
FIXED_LINES = (LINE_LOCK_REFUSED, LINE_LOCK_STOPPED, LINE_CONFIRM, LINE_TOKEN_CAP, LINE_SCREEN_DONE,
               LINE_SCREEN_FAILED, LINE_SCREEN_UNVERIFIED, LINE_SCREEN_WORKING, LINE_PAUSED_LOOP,
               LINE_PAUSED_BUDGET, LINE_WAIT_TIMEOUT)  # fmt: skip
# FIX: the "risky only" policy asks only for these (send, delete, pay, purchase, submit); ZH / JA as code points
RISKY_RX = re.compile(r"\b(?:send|delete|remove|trash|erase|pay|payment|purchase|buy|checkout|check out|"
                      r"place order|order|submit|transfer|wire)\b", re.IGNORECASE)  # fmt: skip
RISKY_CJK = tuple("".join(chr(int(h, 16)) for h in w.split()) for w in (
    "53d1 9001", "53d1 7ed9", "5220 9664", "5220 6389", "4ed8 6b3e", "652f 4ed8", "8d2d 4e70", "4e0b 5355",
    "63d0 4ea4", "8f6c 8d26", "9001 4fe1", "9001 3063 3066", "524a 9664", "8cfc 5165", "652f 6255", "6ce8 6587",
    "6c7a 6e08", "767c 9001", "522a 9664"))  # fmt: skip
# NATIVE1: typing into a password / secure field always asks (hard invariant: send / delete / pay / password)
PASSWORD_RX = re.compile(r"\b(?:password|passcode|passwd|pin code|secure ?text ?field|AXSecureTextField)\b|"
                         "\u5bc6\u7801|\u30d1\u30b9\u30ef\u30fc\u30c9", re.IGNORECASE)  # fmt: skip
ENTER_RX = re.compile(r"^(?:press\s+(?:[a-z+]*\+)?(?:return|enter)\b|type\b.*(?:\\n|\n))", re.IGNORECASE | re.DOTALL)


def is_risky_text(text: str) -> bool:
    t = text or ""
    return bool(RISKY_RX.search(t)) or any(w in t for w in RISKY_CJK)

STRONG_MODEL_RX = re.compile(r"^[a-z0-9][a-z0-9._-]{0,40}/[a-z0-9][a-z0-9._:-]{0,80}$")
DAILY_CAP_MAX = 10_000_000

BROWSERS = {  # bundle id -> AppleScript for the front tab URL (needs Automation permission for the core)
    "com.apple.Safari": 'tell application id "com.apple.Safari" to get URL of current tab of front window',
    "com.google.Chrome": 'tell application id "com.google.Chrome" to get URL of active tab of front window',
    "com.microsoft.edgemac": 'tell application id "com.microsoft.edgemac" to get URL of active tab of front window',
    "com.brave.Browser": 'tell application id "com.brave.Browser" to get URL of active tab of front window',
    "company.thebrowser.Browser": 'tell application id "company.thebrowser.Browser" to get URL of active tab '
                                  "of front window",
}  # fmt: skip

Emit = Callable[[str, dict[str, Any]], Any]


# --- preferences (the app pushes the Settings row; the core keeps its own copy, like the language) --------


class ScreenPrefs:
    """Settings rows: confirm policy, control mode, fallback (strong) model, daily token cap."""

    def __init__(self, path: str | Path | None = None, default: str = DEFAULT_POLICY, *,
                 strong_model: str = "", daily_cap: int = 0, mode: str = DEFAULT_MODE) -> None:  # fmt: skip
        self.path = Path(path) if path else None
        self.mode = mode if mode in MODES else DEFAULT_MODE
        self.policy = default if default in POLICIES else DEFAULT_POLICY
        self.strong_model = strong_model if _strong_ok(strong_model) else ""
        self.daily_cap = daily_cap if isinstance(daily_cap, int) and 0 <= daily_cap <= DAILY_CAP_MAX else 0
        self._lock = threading.Lock()
        if self.path is not None and self.path.is_file():
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                if raw.get("confirm") in POLICIES:
                    self.policy = raw["confirm"]
                if raw.get("mode") in MODES:
                    self.mode = raw["mode"]
                if "strong_model" in raw and _strong_ok(raw["strong_model"]):
                    self.strong_model = raw["strong_model"]
                cap = raw.get("daily_cap")
                if isinstance(cap, int) and not isinstance(cap, bool) and 0 <= cap <= DAILY_CAP_MAX:
                    self.daily_cap = cap
            except (OSError, ValueError, AttributeError):
                pass

    def get(self) -> dict[str, Any]:
        return {"confirm": self.policy, "strong_model": self.strong_model, "daily_cap": self.daily_cap,
                "mode": self.mode}

    def set(self, policy: Any) -> bool:
        return self.update({"confirm": policy})

    def update(self, body: dict[str, Any]) -> bool:
        """Validate every given field first, then apply them together. ValueError on a bad value."""
        new = self.get()
        if "confirm" in body:
            if body["confirm"] not in POLICIES:
                raise ValueError("confirm must be off, risky or every")
            new["confirm"] = body["confirm"]
        if "strong_model" in body:
            if not _strong_ok(body["strong_model"]):
                raise ValueError("strong_model must be an OpenRouter model id or empty")
            new["strong_model"] = body["strong_model"]
        if "daily_cap" in body:
            cap = body["daily_cap"]
            if not isinstance(cap, int) or isinstance(cap, bool) or not 0 <= cap <= DAILY_CAP_MAX:
                raise ValueError("daily_cap must be a whole number of tokens (0 = no cap)")
            new["daily_cap"] = cap
        if "mode" in body:
            if body["mode"] not in MODES:
                raise ValueError("mode must be " + ", ".join(MODES))
            new["mode"] = body["mode"]
        with self._lock:
            changed = new != self.get()
            self.policy, self.strong_model, self.daily_cap = new["confirm"], new["strong_model"], new["daily_cap"]
            self.mode = new["mode"]
            if self.path is not None:
                try:
                    self.path.parent.mkdir(parents=True, exist_ok=True)
                    self.path.write_text(json.dumps(new), encoding="utf-8")
                except OSError:
                    pass
        return changed


def _strong_ok(v: Any) -> bool:
    return isinstance(v, str) and (v == "" or bool(STRONG_MODEL_RX.match(v)))


# --- blocklist (same file and rules as Amadeus.app's Blocklist / the root lock helper) --------------------


@dataclass
class Blocklist:
    modes: dict[str, list[str]] = field(default_factory=dict)
    sites: dict[str, list[str]] = field(default_factory=dict)
    apps: dict[str, list[str]] = field(default_factory=dict)
    always_sites: list[str] = field(default_factory=list)
    always_apps: list[str] = field(default_factory=list)

    def plan(self, mode: str) -> tuple[list[str], list[str]]:
        """All domains (lowercase) and bundle ids of the mode, deduplicated, in file order."""
        s: list[str] = []
        a: list[str] = []
        for c in self.modes.get(mode, []):
            for d in self.sites.get(c, []):
                if d.lower() not in s:
                    s.append(d.lower())
            for b in self.apps.get(c, []):
                if b.lower() not in [x.lower() for x in a]:
                    a.append(b)
        return s, a


def _strs(v: Any) -> list[str]:
    return [str(x).strip() for x in v if isinstance(x, str | int) and str(x).strip()] if isinstance(v, list) else []


def load_blocklist(paths: list[Path]) -> Blocklist | None:
    """The first file that parses with a non-empty study mode (the Settings copy first, like the app)."""
    for p in paths:
        try:
            data = yaml.safe_load(Path(p).expanduser().read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError):
            continue
        if not isinstance(data, dict):
            continue
        b = Blocklist()
        for k, v in (data.get("modes") or {}).items():
            b.modes[str(k)] = _strs(v)
        for k, v in (data.get("categories") or {}).items():
            if isinstance(v, dict):
                b.sites[str(k)] = _strs(v.get("sites"))
                b.apps[str(k)] = _strs(v.get("apps"))
        aa = data.get("always_allow") or {}
        if isinstance(aa, dict):
            b.always_sites = [d.lower() for d in _strs(aa.get("sites"))]
            b.always_apps = _strs(aa.get("apps"))
        if b.modes.get("study"):
            return b
    return None


def _under(host: str, domain: str) -> bool:
    return host == domain or host.endswith("." + domain)


_URLISH = re.compile(r"(?:[a-z][a-z0-9+.-]*://)?((?:[a-z0-9-]+\.)+[a-z]{2,})(?::\d+)?(?:[/?#]\S*)?", re.I)
_SECOND_LEVEL = {"co", "com", "org", "net", "ac", "gov", "edu"}
# Short or everyday words that are also blocked site names: never matched as bare words, only as domains.
_WORD_STOP = frozenset({"match", "slate", "salon", "reason", "scout", "people", "games", "target", "medium",
                        "time", "chess", "store", "vimeo2"})  # fmt: skip


def hosts_in(text: str) -> list[str]:
    return [m.group(1).lower().rstrip(".") for m in _URLISH.finditer(text or "")]


# SPEEDFIX: a web task that names no app targets the browser in front
WEBBY_TASK = re.compile(r"\b(?:search|google|look up|web ?site|web ?page|page|tab|url|link|website|online|"
                        r"weather|news)\b")  # fmt: skip


def _quiet_end(summary: Any) -> bool:
    """A task end that already said its own line or needs none: a stop / replacement ("stopped (reason)"), a
    declined card. SPEEDFIX: the brain's bare "stopped" state (no note) is a failure and is announced."""
    s = str(summary or "")
    return s.startswith(("stopped (", "not confirmed"))


def _label(domain: str) -> str | None:
    """The brand word of a registrable domain (youtube.com -> youtube, bbc.co.uk -> bbc); None for subdomains
    (news.google.com) so a blocked subdomain never blocks its parent's name."""
    parts = domain.split(".")
    if len(parts) == 2:
        return parts[0]
    if len(parts) == 3 and parts[1] in _SECOND_LEVEL and len(parts[2]) == 2:
        return parts[0]
    return None


class LockGate:
    """Hard code checks while a study or sleep lock is active. Never asks the model."""

    def __init__(self, lock: Any = None, blocklist_paths: list[Path] | None = None, *,
                 app_names: Callable[[str], list[str]] | None = None) -> None:  # fmt: skip
        self.lock = lock
        self.paths = list(blocklist_paths or [])
        self._app_names = app_names or app_names_for
        self._names_cache: dict[str, list[str]] = {}

    def mode(self) -> str | None:
        """'study' or 'sleep' while locked, else None."""
        if self.lock is None:
            return None
        try:
            if self.lock.phase() != "locked":
                return None
            kind = ((self.lock.status() or {}).get("lock") or {}).get("kind")
        except Exception:  # noqa: BLE001 - a broken lock reader fails closed (study rules)
            return "study"
        return "sleep" if kind == "sleep" else "study"

    def rules(self) -> tuple[str, list[str], list[str], Blocklist] | None:
        mode = self.mode()
        if mode is None:
            return None
        b = load_blocklist(self.paths) or Blocklist()
        chosen = self._chosen() if mode == "study" else None
        if chosen:  # STUDY-ROOM: a strict lock blocks the categories picked for it, here as in the helper
            b.modes[mode] = [c for c in b.modes.get(mode, []) if c in chosen]
        sites, apps = b.plan(mode)
        return mode, sites, apps, b

    def _chosen(self) -> list[str] | None:
        try:
            return ((self.lock.status() or {}).get("lock") or {}).get("categories")
        except Exception:  # noqa: BLE001 - unknown: all study categories stay blocked
            return None

    # --- checks: None = allowed, else the reason -------------------------------------------------------

    def _site(self, host: str, sites: list[str], b: Blocklist) -> str | None:
        if any(_under(host, d) for d in b.always_sites):
            return None
        hit = next((d for d in sites if _under(host, d)), None)
        return f"{hit} is blocked during the lock" if hit else None

    def _names(self, apps: list[str], b: Blocklist) -> dict[str, str]:
        """lowercase app name or brand word -> bundle id, for every blocked app."""
        out: dict[str, str] = {}
        allowed = {x.lower() for x in b.always_apps}
        for bid in apps:
            if bid.lower() in allowed:
                continue
            if bid not in self._names_cache:
                try:
                    self._names_cache[bid] = [n.lower() for n in self._app_names(bid) if n]
                except Exception:  # noqa: BLE001
                    self._names_cache[bid] = []
            for n in self._names_cache[bid]:
                out[n] = bid
            last = bid.split(".")[-1].lower()
            if len(last) >= 4:
                out.setdefault(last, bid)
        return out

    def _words(self, text: str, sites: list[str], apps: list[str], b: Blocklist) -> str | None:
        low = (text or "").lower()
        for host in hosts_in(low):
            why = self._site(host, sites, b)
            if why:
                return why
        words = set(re.findall(r"[a-z0-9][a-z0-9.+-]*[a-z0-9]", low))
        for d in sites:
            lab = _label(d)
            if lab and len(lab) >= 5 and lab not in _WORD_STOP and lab in words:
                if not any(_under(d, a) for a in b.always_sites):
                    return f"{d} is blocked during the lock"
        for name, bid in self._names(apps, b).items():
            if name in words or ((" " in name or not name.isascii()) and len(name) >= 2 and name in low):
                return f"{name} ({bid}) is blocked during the lock"
        return None

    def check_task(self, text: str) -> str | None:
        r = self.rules()
        if r is None:
            return None
        _mode, sites, apps, b = r
        return self._words(text, sites, apps, b)

    def check_line(self, verb: str, args: Any) -> str | None:
        r = self.rules()
        if r is None:
            return None
        _mode, sites, apps, b = r
        a = args if isinstance(args, dict) else {}
        if verb == "open":
            target = str(a.get("text") or a.get("target") or a.get("name") or "")
            t = target.strip().strip('"').lower().removesuffix(".app")
            for host in hosts_in(t):
                why = self._site(host, sites, b)
                if why:
                    return why
            names = self._names(apps, b)
            if t in names:
                return f"{target} ({names[t]}) is blocked during the lock"
            return self._words(t, sites, apps, b)
        if verb == "type":
            text = str(a.get("text") or "")
            for host in hosts_in(text):
                why = self._site(host, sites, b)
                if why:
                    return why
            one = text.strip().lower()
            if one and not re.search(r"\s", one):  # a single word typed (an address bar entry): brand words too
                for d in sites:
                    lab = _label(d)
                    if lab and len(lab) >= 4 and lab not in _WORD_STOP and one == lab:
                        return f"{d} is blocked during the lock"
        return None

    def check_front(self, bundle: str | None, url: str | None) -> str | None:
        r = self.rules()
        if r is None:
            return None
        _mode, sites, apps, b = r
        if bundle:
            if bundle.lower() not in {x.lower() for x in b.always_apps} and bundle.lower() in {x.lower() for x in apps}:
                return f"{bundle} is blocked during the lock"
        if url:
            host = (urlsplit(url).hostname or "").lower()
            if host:
                return self._site(host, sites, b)
        return None


def app_names_for(bundle_id: str) -> list[str]:
    """Display names of an installed app by bundle id (Spotlight), e.g. com.valvesoftware.steam -> Steam."""
    if not re.fullmatch(r"[A-Za-z0-9.-]{3,120}", bundle_id):
        return []
    try:
        out = subprocess.run(["mdfind", f"kMDItemCFBundleIdentifier == '{bundle_id}'"], capture_output=True,
                             text=True, timeout=3).stdout  # fmt: skip
    except (OSError, subprocess.SubprocessError):
        return []
    names: list[str] = []
    for line in out.splitlines()[:3]:
        if line.endswith(".app"):
            n = Path(line).stem
            if n not in names:
                names.append(n)
    return names


def app_is_running(bundle_id: str) -> bool:
    if not re.fullmatch(r"[A-Za-z0-9.-]{3,120}", bundle_id or ""):
        return False
    return bool((_run(["lsappinfo", "find", f"bundleid={bundle_id}"]) or "").strip())


def _run(argv: list[str], timeout: float = 2.0) -> str | None:
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout.strip() if r.returncode == 0 else None


def front_app_bundle(run: Callable[[list[str]], str | None] = _run) -> str | None:
    asn = (run(["lsappinfo", "front"]) or "").strip()
    if not asn:
        return None
    m = re.search(r'"CFBundleIdentifier"\s*=\s*"([^"]+)"', run(["lsappinfo", "info", "-only", "bundleid", asn]) or "")
    return m.group(1) if m else None


def front_tab_url(bundle: str | None, run: Callable[[list[str]], str | None] = _run) -> str | None:
    script = BROWSERS.get(bundle or "")
    if not script:
        return None
    out = run(["osascript", "-e", script])
    return out if out and len(out) < 4000 else None


# --- MCP over HTTP (stateless streamable HTTP, JSON-RPC) ---------------------------------------------------


class MCPError(RuntimeError):
    pass


class MCPClient:
    def __init__(self, url: str, token: str, *, timeout_s: float = 15.0) -> None:
        self.url = url
        self._token = token
        self.timeout_s = timeout_s
        self._id = 0

    def call(self, tool: str, args: dict[str, Any] | None = None, *, timeout_s: float | None = None,
             raw: bool = False) -> Any:  # fmt: skip
        """raw (BRIEF-A look-only): return the tool's whole content list (text and image parts)."""
        self._id += 1
        body = json.dumps({"jsonrpc": "2.0", "id": self._id, "method": "tools/call",
                           "params": {"name": tool, "arguments": args or {}}}).encode()  # fmt: skip
        req = urllib.request.Request(self.url, data=body, method="POST", headers={
            "Content-Type": "application/json", "Accept": "application/json, text/event-stream",
            "Authorization": "Bearer " + self._token})  # fmt: skip
        try:
            with urllib.request.urlopen(req, timeout=timeout_s or self.timeout_s) as r:
                reply = r.read().decode("utf-8", "replace")  # BRIEF-C: was `raw`, which switched raw mode always on
        except urllib.error.HTTPError as exc:
            raise MCPError(f"http {exc.code}") from None
        except (OSError, ValueError) as exc:
            raise MCPError(type(exc).__name__) from None
        msg = parse_rpc(reply)
        if "error" in msg:
            raise MCPError(str((msg["error"] or {}).get("message") or "rpc error")[:200])
        res = msg.get("result") or {}
        if res.get("isError"):
            text = " ".join(c.get("text", "") for c in res.get("content") or [] if isinstance(c, dict))
            raise MCPError(text[:300] or "tool error")
        if raw:
            return list(res.get("content") or [])
        if "structuredContent" in res and res["structuredContent"] is not None:
            sc = res["structuredContent"]
            return sc.get("result", sc) if isinstance(sc, dict) and set(sc) == {"result"} else sc
        for c in res.get("content") or []:
            if isinstance(c, dict) and c.get("type") == "text":
                try:
                    return json.loads(c["text"])
                except ValueError:
                    return c["text"]
        return None


def parse_rpc(raw: str) -> dict[str, Any]:
    """A JSON-RPC reply, sent as plain JSON or as one SSE `data:` line."""
    raw = raw.strip()
    if raw.startswith("{"):
        return json.loads(raw)
    for line in raw.splitlines():
        if line.startswith("data:"):
            try:
                msg = json.loads(line[5:].strip())
            except ValueError:
                continue
            if isinstance(msg, dict) and ("result" in msg or "error" in msg):
                return msg
    raise MCPError("no JSON-RPC reply")


# --- sidecar supervisor -------------------------------------------------------------------------------


def _killpg(pgid: int, sig: int) -> None:
    try:
        os.killpg(pgid, sig)
    except (ProcessLookupError, PermissionError):
        pass


def _port_open(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.3):
            return True
    except OSError:
        return False


# Each sidecar runs under this guard (the vendor venv's python): when the core is gone (killed, crashed, or stopped
# by SIGTERM, which skips the core's cleanup), the guard ends its sidecar. It stays in the sidecars' process group,
# so killpg still stops guard and sidecar together.
_GUARD = """
import os, signal, subprocess, sys, time
core = int(sys.argv[1])
p = subprocess.Popen(sys.argv[2:])
def end(*_):
    p.terminate()
    try:
        p.wait(3)
    except subprocess.TimeoutExpired:
        p.kill()
    sys.exit(143)
signal.signal(signal.SIGTERM, end)
while p.poll() is None:
    if os.getppid() != core:
        end()
    time.sleep(0.5)
sys.exit(p.returncode or 0)
"""


def grounder_env(spec: str) -> dict[str, str]:
    """TERRA-GROUNDER: the brain env for Freefall's live-mode grounder. "" keeps Freefall's default (no variable),
    "off" = accessibility table only (FREEFALL_GROUNDER empty), else the provider spec as is."""
    spec = (spec or "").strip()
    if not spec:
        return {}
    return {"FREEFALL_GROUNDER": "" if spec == "off" else spec}


def grounder_status(spec: str) -> dict[str, Any]:
    """TERRA-GROUNDER: the grounder as /screen/engine shows it: spec, on / off and which key it needs."""
    spec = (spec or "").strip()
    name = spec or "default"
    vendor = spec.split(":", 1)[0] if spec and spec != "off" else ""
    key = {"openrouter": "OPENROUTER_API_KEY", "gemini-computer-use": "GEMINI_API_KEY",
           "gemini": "GEMINI_API_KEY", "openai": "OPENAI_API_KEY", "anthropic": "ANTHROPIC_API_KEY"}.get(vendor, "")
    # active None = Freefall's own default (gemini-computer-use, only with GEMINI_API_KEY in the sidecar env)
    return {"spec": name, "active": (spec != "off") if spec else None, "key_env": key}


class ScreenSupervisor:
    """brain + headless client + MCP HTTP in ONE process group (the brain leads it); killpg stops all three."""

    def __init__(self, vendor_dir: Path, *, brain_port: int, mcp_port: int, hook_url: str, hook_token: str,
                 provider: str, decider: str, task_timeout_s: float, log_dir: Path, reasoning: str = "",
                 ax_first: bool = False, grounder: str = "", log: Callable[[str], Any] = print,
                 max_turns: int = 120) -> None:  # fmt: skip
        self.vendor_dir = Path(vendor_dir)
        self.brain_port = brain_port
        self.mcp_port = mcp_port
        self.hook_url = hook_url
        self._hook_token = hook_token
        self.provider = provider
        self.decider = decider
        self.task_timeout_s = task_timeout_s
        self.max_turns = max_turns
        self.reasoning = reasoning
        self.ax_first = ax_first
        self.grounder = grounder  # TERRA-GROUNDER: Freefall live-mode pixel grounder ("" = Freefall default)
        self.log_dir = Path(log_dir)
        self.log = log
        self._procs: list[subprocess.Popen[bytes]] = []
        self._pgid: int | None = None
        self._mcp_token: str | None = None
        self._client_log: Path | None = None
        self._client: subprocess.Popen[bytes] | None = None
        self._base_env: dict[str, str] = {}
        # the client's target app: None = the whole display; a name = only that app's windows (frames cropped to
        # them, and its accessibility element table goes to the brain, so AX-first turns can skip the screenshot)
        self.target: str | None = None
        self.mode = DEFAULT_MODE  # FIX: drive (real cursor) or background (posted events)
        self.fps = 4.0  # NATIVE1: continuous change-gated capture rate (client --fps)
        # NATIVE2: the MCP server can be stopped and started on its own; live mode and the overlay are client flags
        self.mcp_host = "127.0.0.1"
        self.mcp_enabled = True
        self._mcp_proc: subprocess.Popen[bytes] | None = None
        self._mcp_env: dict[str, str] = {}
        self.live: str | None = None   # Freefall live provider spec while live mode is on
        self.live_speak = False
        self.overlay = False
        self.hide_overlay = False  # BRIEF-C: True = never pass --overlay (Amadeus's own UI shows it all)
        self.optimization = ""  # BRIEF-D: FREEFALL_AMADEUS_OPT for the brain ("" = every optimization off)
        self._live_offset = 0
        self._lock = threading.Lock()

    @property
    def python(self) -> Path:
        return self.vendor_dir / ".venv" / "bin" / "python"

    @property
    def client_bin(self) -> Path:
        return self.vendor_dir / "app" / "build" / "freefall-client"

    def installed(self) -> bool:
        return self.python.is_file() and self.client_bin.is_file()

    def running(self) -> bool:
        return bool(self._procs) and all(p.poll() is None for p in self._procs)

    def mcp(self) -> MCPClient:
        if not self._mcp_token:
            raise MCPError("not running")
        return MCPClient(f"http://{self.mcp_host}:{self.mcp_port}/mcp", self._mcp_token)

    # NATIVE2: the MCP server on its own ------------------------------------------------------------------------
    def mcp_running(self) -> bool:
        p = self._mcp_proc
        return p is not None and p.poll() is None and bool(self._mcp_token)

    def mcp_endpoint(self) -> str:
        return f"http://{self.mcp_host}:{self.mcp_port}/mcp"

    def _spawn_mcp_locked(self, wait_s: float) -> str | None:
        if self.mcp_host != "127.0.0.1":
            return "mcp must bind 127.0.0.1"
        if _port_open(self.mcp_port):
            return f"port {self.mcp_port} already in use"
        self._mcp_token = secrets.token_urlsafe(36)
        env = dict(self._base_env, FREEFALL_MCP_TOKEN=self._mcp_token, FREEFALL_PORT=str(self.brain_port))
        self._mcp_proc = self._spawn([str(self.python), "-m", "freefall.cli", "mcp", "--http",
                                      f"{self.mcp_host}:{self.mcp_port}"], env, "mcp")  # fmt: skip
        if not self._wait(lambda: _port_open(self.mcp_port), wait_s):
            self._stop_mcp_locked()
            return "mcp did not start"
        return None

    def _stop_mcp_locked(self) -> None:
        p, self._mcp_proc, self._mcp_token = self._mcp_proc, None, None
        if p is None:
            return
        self._procs = [q for q in self._procs if q is not p]
        try:
            p.terminate()  # the guard ends its child
            p.wait(timeout=5)
        except subprocess.TimeoutExpired:
            p.kill()
        except OSError:
            pass

    def start_mcp(self, wait_s: float = 25.0) -> str | None:
        """Start the MCP server (and the brain + client when they are not up). None = running."""
        self.mcp_enabled = True
        with self._lock:
            if self.running() and self.mcp_running():
                return None
            if not self.running() or self._pgid is None:
                try:
                    return self._start_locked(wait_s)
                except OSError as exc:
                    self._kill_locked()
                    return f"could not start ({type(exc).__name__})"
            try:
                return self._spawn_mcp_locked(wait_s)
            except OSError as exc:
                return f"could not start mcp ({type(exc).__name__})"

    def stop_mcp(self) -> None:
        """Stop only the MCP server; the brain and client keep running (screen tasks need it started again)."""
        self.mcp_enabled = False
        with self._lock:
            self._stop_mcp_locked()

    # NATIVE2: live mode ---------------------------------------------------------------------------------------
    def set_live(self, spec: str | None, wait_s: float = 15.0) -> str | None:
        """Live mode on (a Freefall live provider spec) or off (None): the client restarts with or without
        `--live`. None = done."""
        with self._lock:
            if spec == self.live and self.running():
                return None
            self.live = spec
            if not self.running() or self._client is None:
                if spec is None:
                    return None
                try:
                    return self._start_locked(wait_s)
                except OSError as exc:
                    self._kill_locked()
                    self.live = None
                    return f"could not start ({type(exc).__name__})"
            err = self._restart_client_locked(self.target, wait_s)
            if err:
                self.live = None
            return err

    def live_report(self) -> dict[str, Any]:
        """The client's last `live on|off ...` log line since live mode was asked for."""
        out: dict[str, Any] = {"reported": None, "error": None}
        if self._client_log is None:
            return out
        try:
            with open(self._client_log, "rb") as f:
                f.seek(self._live_offset)
                tail = f.read()[-65536:].decode("utf-8", "replace")
        except OSError:
            return out
        for line in tail.splitlines():
            m = re.search(r"\blive (on|off)\b(.*)$", line)
            if m:
                out["reported"] = m.group(1)
                e = re.search(r"error=(.*)$", m.group(2))
                out["error"] = e.group(1).strip()[:200] if e else None
        return out

    def _spawn(self, argv: list[str], env: dict[str, str], name: str) -> subprocess.Popen[bytes]:
        self.log_dir.mkdir(parents=True, exist_ok=True)
        out = open(self.log_dir / f"screen-{name}.log", "ab")  # noqa: SIM115 - the child owns it
        argv = [str(self.python), "-c", _GUARD, str(os.getpid()), *argv]
        try:
            # one new process group, in the core's session (a group in another session cannot be joined)
            p = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, env=env,
                                 cwd=str(self.vendor_dir), process_group=self._pgid or 0)  # fmt: skip
            if self._pgid is None:
                self._pgid = p.pid
        finally:
            out.close()
        self._procs.append(p)
        return p

    def start(self, wait_s: float = 25.0) -> str | None:
        """Start the three sidecars (idempotent). None when ready, else a short reason."""
        with self._lock:
            try:
                return self._start_locked(wait_s)
            except OSError as exc:
                self._kill_locked()
                return f"could not start ({type(exc).__name__})"

    def _start_locked(self, wait_s: float) -> str | None:
        if self.running():
            if self.mcp_enabled and not self.mcp_running():  # NATIVE2: stopped on its own earlier
                return self._spawn_mcp_locked(wait_s)
            return None
        self._kill_locked()
        if not self.installed():
            return "not installed (run scripts/screen_setup.sh)"
        for port in (self.brain_port, *((self.mcp_port,) if self.mcp_enabled else ())):
            if _port_open(port):
                return f"port {port} already in use"
        base = {k: v for k, v in os.environ.items() if not k.startswith("FREEFALL_")}
        base["FREEFALL_MAX_SECONDS"] = str(int(self.task_timeout_s))
        base["FREEFALL_MAX_TURNS"] = str(int(self.max_turns))  # CONTINUOUS-TASK: upstream's 6 ends ongoing tasks
        if self.reasoning:  # vendor patch: OpenRouter reasoning effort (some models refuse reasoning off)
            base["FREEFALL_OPENROUTER_REASONING"] = self.reasoning
        brain_env = dict(base, FREEFALL_AMADEUS_HOOK=self.hook_url, FREEFALL_AMADEUS_HOOK_TOKEN=self._hook_token)
        if self.ax_first:  # vendor patch: the first turn sends only the accessibility table, no screenshot
            brain_env["FREEFALL_AMADEUS_AX_FIRST"] = "1"
        if self.optimization:  # vendor patch: changed-region pictures, step batches, prompt caching
            brain_env["FREEFALL_AMADEUS_OPT"] = self.optimization
        brain_env.update(grounder_env(self.grounder))
        py = str(self.python)
        self._spawn([py, "-m", "freefall.cli", "serve", "--host", "127.0.0.1", "--port", str(self.brain_port),
                     "--provider", self.provider, "--decider", self.decider], brain_env, "brain")  # fmt: skip
        if not self._wait(lambda: _port_open(self.brain_port), wait_s):
            self._kill_locked()
            return "brain did not start"
        self._client_log = self.log_dir / "screen-client.log"
        self._base_env = base
        start_size = self._client_log.stat().st_size if self._client_log.exists() else 0
        self._live_offset = start_size
        self._client = self._spawn(self._client_argv(self.target), base, "client")
        if not self._wait(lambda: self._client_connected(start_size), wait_s):
            self._kill_locked()
            return "client did not connect (permissions? see data/logs/screen-client.log)"
        if self.mcp_enabled:  # NATIVE2: loopback only (config validator + _spawn_mcp_locked)
            err = self._spawn_mcp_locked(wait_s)
            if err:
                self._kill_locked()
                return err
        self.log(f"screen: sidecars up (brain :{self.brain_port}, mcp :{self.mcp_port}, pgid {self._pgid})")
        return None

    def _client_argv(self, target: str | None) -> list[str]:
        argv = [str(self.client_bin), "connect", "--brain", f"ws://127.0.0.1:{self.brain_port}", "--mode", self.mode,
                "--fps", f"{float(getattr(self, 'fps', 4.0)):g}"]  # NATIVE1: the continuous change-gated stream
        if self.mode == "drive":  # the user chose drive (Settings / config): the client's consent flag for the real pointer
            argv.append("--drive-consent")
        if self.overlay and not self.hide_overlay and (self.mode == "guide" or self.live):  # NATIVE2: drawings and the pointer need it
            argv.append("--overlay")
        if self.live:  # NATIVE2: the realtime voice + screen model
            argv += ["--live", "--live-provider", self.live, *(["--speak"] if self.live_speak else [])]
        if target:
            return [*argv, "--capture", "app", "--target-app", target, "--confirm", "no"]
        return [*argv, "--capture", "screen", "--full-display", "--confirm", "no"]

    def retarget(self, target: str | None, wait_s: float = 15.0, *, mode: str | None = None) -> str | None:
        """Point the client at one app (None = the whole display) and / or switch its mode (drive, background):
        only the client restarts. None = done."""
        with self._lock:
            new_mode = mode if mode in MODES else self.mode
            if target == self.target and new_mode == self.mode:
                return None
            self.mode = new_mode
            if not self.running() or self._client is None:
                self.target = target  # used by the next start
                return None
            return self._restart_client_locked(target, wait_s)

    def _restart_client_locked(self, target: str | None, wait_s: float) -> str | None:
        old = self._client
        try:
            old.terminate()  # the guard ends its child
            old.wait(timeout=5)
        except subprocess.TimeoutExpired:
            old.kill()
        self._procs = [p for p in self._procs if p is not old]
        offset = self._client_log.stat().st_size if self._client_log and self._client_log.exists() else 0
        self._live_offset = offset
        try:
            self._client = self._spawn(self._client_argv(target), self._base_env, "client")
        except OSError as exc:
            self._kill_locked()
            self.target = None
            return f"client restart failed ({type(exc).__name__})"
        if not self._wait(lambda: self._client_connected(offset), wait_s):
            self._kill_locked()
            self.target = None
            return "client did not reconnect"
        self.target = target
        self.log(f"screen: client target {target or 'whole display'}, mode {self.mode}"
                 f"{', live ' + self.live if self.live else ''}")
        return None

    def _client_connected(self, offset: int) -> bool:
        if any(p.poll() is not None for p in self._procs):
            return False
        try:
            with open(self._client_log, "rb") as f:  # type: ignore[arg-type]
                f.seek(offset)
                return b"session.created" in f.read()
        except OSError:
            return False

    def _wait(self, ok: Callable[[], bool], wait_s: float) -> bool:
        end = time.monotonic() + wait_s
        while time.monotonic() < end:
            if ok():
                return True
            if any(p.poll() is not None for p in self._procs):
                return False
            time.sleep(0.2)
        return False

    def kill(self) -> None:
        with self._lock:
            self._kill_locked()

    def _kill_locked(self, grace_s: float = 2.0) -> None:
        pgid, procs = self._pgid, self._procs
        self._pgid, self._procs, self._mcp_token, self._mcp_proc = None, [], None, None
        if pgid is None:
            return
        _killpg(pgid, signal.SIGTERM)
        end = time.monotonic() + grace_s
        while time.monotonic() < end and any(p.poll() is None for p in procs):
            time.sleep(0.05)
        _killpg(pgid, signal.SIGKILL)  # always: children that ignored SIGTERM may outlive the leader
        for p in procs:
            try:
                p.wait(timeout=2)
            except subprocess.TimeoutExpired:
                pass


# --- hook server (the patched brain calls it) ------------------------------------------------------------


class _HookServer(ThreadingHTTPServer):
    daemon_threads = True
    controller: ScreenController


class _HookHandler(BaseHTTPRequestHandler):
    server: _HookServer

    def log_message(self, *_a: Any) -> None:  # quiet
        pass

    def do_POST(self) -> None:  # noqa: N802
        ctl = self.server.controller
        auth = self.headers.get("Authorization", "")
        if not hmac.compare_digest(auth.encode(), ("Bearer " + ctl._hook_token).encode()):
            self._reply(401, {"error": "unauthorized"})
            return
        try:
            n = min(int(self.headers.get("Content-Length") or 0), 256 * 1024)
            body = json.loads(self.rfile.read(n) or b"{}")
        except (ValueError, OSError):
            self._reply(400, {"error": "bad json"})
            return
        try:
            self._reply(200, ctl.hook_reply(body if isinstance(body, dict) else {}))
        except Exception as exc:  # noqa: BLE001 - fail closed
            self._reply(200, {"allow": False, "approved": False, "reason": type(exc).__name__})

    def _reply(self, code: int, data: dict[str, Any]) -> None:
        raw = json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


# --- controller ------------------------------------------------------------------------------------------


@dataclass
class _Task:
    id: int | None
    text: str
    started: float
    state: str = "looking"
    summary: str | None = None
    planner: str = ""  # LIVE-ROUTE: the planner spec the brain ran this task on (audited)
    done: threading.Event = field(default_factory=threading.Event)
    stop_reason: str | None = None
    baseline: tuple[str | None, str | None] | None = None  # front app / tab when the task began (lock only)
    via: str = "model"  # free | model
    steps: int = 0  # mutating steps that ran (audit only; Freefall's own max_turns / max_seconds end a task)
    fails: int = 0  # failed mutating steps
    want: str | None = None  # the monitor acts on it: a stop reason ("token cap", "not confirmed")
    lines: list[str] = field(default_factory=list)  # mutating lines that ran ok
    confirmed: set[str] = field(default_factory=set)  # NATIVE-SKYDIVE: lines put on the confirm card (_confirm adds;
    # without the field every card raised and the hook denied it, so any flagged step ended the task)
    said_done: str | None = None  # LIVEFIX3: the brain's own `done "..."` line (its summary), if it wrote one
    verified: bool = True  # False = not confirmed on screen (audited "unverified", said honestly, never "Done.")
    announce: bool = False  # SPEEDFIX: the tool returned "started": say the result line when it ends
    target: str | None = None  # bundle id of the app the task works in (queue: a separate job names another app)
    opened: str | None = None  # the last app the brain opened by name
    # THIN-FREEFALL: what the brain reported through the hook
    asked: str | None = None  # the brain's last `say` line (already spoken): a question ends the task as "asked"
    outcome: dict[str, Any] | None = None  # the brain's final status: done | asked | unverified | max_turns | ...
    # BRIEF-A: per-task guards (core/task_guard.py); None = that guard is off
    budget: Any = None
    loop: Any = None
    wait: Any = None
    approved_targets: set[tuple[str, str]] = field(default_factory=set)  # (kind, named target) confirmed once
    carded: bool = False  # BRIEF-D: the last "confirm" really asked the user (the brain ends its batch there)


class ScreenController:
    def __init__(self, cfg: Any, *, audit: Any, clock: Any, lock: Any = None, publish: Emit | None = None,
                 speak: Callable[[str], Any] | None = None, prefs: ScreenPrefs | None = None,
                 supervisor: Any = None, gate: LockGate | None = None, base_dir: Path | None = None,
                 front: Callable[[], tuple[str | None, str | None]] | None = None,
                 front_bundle: Callable[[], str | None] | None = None,
                 app_running: Callable[[str], bool] | None = None,
                 index: AppIndex | None = None, runner: StepRunner | None = None, meter: UsageMeter | None = None,
                 log_dir: Path | None = None, log: Callable[[str], Any] = print) -> None:  # fmt: skip
        self.cfg = cfg
        self.audit = audit
        self.clock = clock
        self.publish = publish
        self.speak = speak
        self.log = log
        self.prefs = prefs or ScreenPrefs(default=cfg.confirm_policy, strong_model=getattr(cfg, "strong_model", ""),
                                          daily_cap=getattr(cfg, "daily_token_cap", 0))  # fmt: skip
        base = Path(base_dir) if base_dir else Path.cwd()
        paths = [Path(cfg.blocklist_file).expanduser(),
                 Path.home() / "Developer" / "amadeus-app" / "blocklist.yaml"]  # fmt: skip
        # the free path and the app index only run when wired (build_screen); tests inject fakes
        self.index = index
        self.runner = runner
        self.meter = meter or UsageMeter(None, self._today)
        names = None
        if index is not None:
            names = lambda bid: index.names_for(bid) or app_names_for(bid)  # noqa: E731
        self.gate = gate or LockGate(lock, paths, app_names=names)
        self._hook_token = secrets.token_urlsafe(36)
        self._hook: _HookServer | None = None
        vendor = Path(cfg.vendor_dir).expanduser()
        self.supervisor = supervisor or ScreenSupervisor(
            vendor if vendor.is_absolute() else base / vendor, brain_port=cfg.ports.brain, mcp_port=cfg.ports.mcp,
            hook_url=f"http://127.0.0.1:{cfg.ports.hook}/hook", hook_token=self._hook_token,
            provider=cfg.provider, decider=cfg.decider, task_timeout_s=cfg.task_timeout_s,
            reasoning=getattr(cfg, "reasoning", ""), ax_first=bool(getattr(cfg, "ax_first", False)),
            grounder=str(getattr(cfg, "grounder", "") or ""), max_turns=int(getattr(cfg, "max_turns", 120)),
            log_dir=Path(log_dir) if log_dir else base / "data" / "logs", log=log)  # fmt: skip
        self._front = front or (lambda: (lambda b: (b, front_tab_url(b)))(front_app_bundle()))
        self._front_bundle = front_bundle or (lambda: self._front()[0])
        self._app_running = app_running or app_is_running
        self.confirm_fn: Callable[[dict[str, Any]], str] | None = None  # set by the dialogue wiring
        self._task: _Task | None = None
        self._last_end = 0.0  # LIVEFIX3: monotonic time the last task ended (follow-up requests)
        # BRIEF-A: cost guards (config screen.guards; each switch on by default) and the last paused task
        from core.config import ScreenGuardsConfig

        g = getattr(cfg, "guards", None)
        self.guards = g if isinstance(g, ScreenGuardsConfig) else ScreenGuardsConfig()
        self._paused: Any = None
        self._tlock = threading.Lock()
        self._utterance: tuple[str, float] | None = None  # SPEEDFIX: the user's raw words of this turn
        # NATIVE1: routing Decider (None = keyword routing), task queue, 30-min session history, engine settings
        self.decider: FastDecider | None = None
        self._queue: list[tuple[str, str | None]] = []  # (instruction, the user's raw words)
        self.history = SessionHistory(ttl_s=float(getattr(cfg, "history_ttl_s", 1800.0)))
        priv = getattr(cfg, "privacy", None)
        self.engine = EngineSettings(None, planner=str(getattr(cfg, "provider", "")),
                                     decider=str(getattr(cfg, "decider", "")),
                                     redact=bool(getattr(priv, "redact", False)),
                                     queue=bool(getattr(cfg, "queue", False)),
                                     fps=float(getattr(cfg, "fps", 4.0)))  # fmt: skip
        self.last_route: tuple[str, Decision] | None = None  # NATIVE1: (words, the Decider's route)
        self._routed: tuple[str, float] | None = None  # NATIVE1: words the Decider sent straight to the screen
        # NATIVE2: live mode, MCP exposure, the speculative feed (partial transcripts)
        self.live = LiveState()
        live_cfg = getattr(cfg, "live", None)
        mcp_cfg = getattr(cfg, "mcp", None)
        if hasattr(self.supervisor, "mcp_host") and mcp_cfg is not None:
            self.supervisor.mcp_host = mcp_cfg.host
            self.supervisor.mcp_enabled = bool(mcp_cfg.enabled)
        if hasattr(self.supervisor, "overlay"):
            self.supervisor.overlay = bool(getattr(cfg, "overlay", False))
        # BRIEF-C: Freefall's own windows stay off by default; its texts reach Amadeus's UI (screen.ui, formula)
        self.hide_overlay = bool(getattr(getattr(cfg, "ui", None), "hide_freefall_overlay", True))
        self.supervisor.hide_overlay = self.hide_overlay
        opt = getattr(cfg, "optimization", None)
        self.supervisor.optimization = opt.brain_env() if opt is not None else ""  # BRIEF-D
        self._ui_tex: str | None = None  # the last text whose formulas opened the drawer (no rebuild on a repeat)
        if hasattr(self.supervisor, "live_speak") and live_cfg is not None:
            self.supervisor.live_speak = bool(live_cfg.speak)
        self._feed: SpeculativeFeed | None = None

    def _today(self) -> str:
        try:
            return self.clock.now().date().isoformat()
        except Exception:  # noqa: BLE001
            return time.strftime("%Y-%m-%d")

    # --- wiring -----------------------------------------------------------------------------------------

    def start_hook_server(self) -> ScreenController:
        if self._hook is None:
            srv = _HookServer(("127.0.0.1", self.cfg.ports.hook), _HookHandler)
            srv.controller = self
            threading.Thread(target=srv.serve_forever, name="amadeus-screen-hook", daemon=True).start()
            self._hook = srv
        return self

    def shutdown(self) -> None:
        if self._feed is not None:
            self._feed.cancel()
        self.live.set(False)  # NATIVE2: the sidecar kill below ends the live client too
        self.stop(reason="shutdown", quiet=True)
        if self._hook is not None:
            self._hook.shutdown()
            self._hook.server_close()
            self._hook = None

    def register(self, hub: Any) -> ScreenController:
        hub.on("settings/screen", self.set_settings)
        hub.on_get("settings/screen", self.get_settings)
        hub.on("screen/stop", lambda _b: self.stop(reason="route"))
        hub.on_get("screen/status", self.status)
        hub.on("screen/engine", self.set_engine)  # NATIVE1: planner / decider models, queue, redaction, fps
        hub.on_get("screen/engine", self.get_engine)
        hub.on("screen/route", self.route_probe)  # NATIVE1: the Decider's route for some words (no action)
        hub.on_get("screen/live", self.live_status)  # NATIVE2: live mode status / start / stop
        hub.on("screen/live", self.live_post)
        hub.on("screen/live/start", lambda b: self.live_start(b))
        hub.on("screen/live/stop", lambda _b: self.live_stop())
        hub.on("screen/draw", self.draw)  # NATIVE2: point / circle / arrow / highlight / clear on the overlay
        hub.on("screen/guide", self.draw)
        hub.on_get("screen/mcp", self.mcp_status)  # NATIVE2: the Freefall MCP server (start, stop, call)
        hub.on("screen/mcp", self.mcp_post)
        hub.on("screen/precheck", self.precheck_probe)  # NATIVE2: a partial transcript, as the voice relay sends
        if self.publish is None:
            self.publish = hub.publish
        return self

    def get_settings(self) -> dict[str, Any]:
        return {"ok": True, **self.prefs.get(), "used_today": self.meter.used_today()}

    def set_settings(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        fields = {k: v for k, v in (body or {}).items() if k in ("confirm", "strong_model", "daily_cap", "mode")}
        if not fields:
            return 400, {"ok": False, "error": "nothing to set (confirm, strong_model, daily_cap, mode)"}
        try:
            changed = self.prefs.update(fields)
        except ValueError as exc:
            return 400, {"ok": False, "error": str(exc)}
        if changed:
            self._audit("screen_settings", self.prefs.get(), "ok")
        return 200, {"ok": True, "changed": changed, **self.prefs.get(), "used_today": self.meter.used_today()}

    def get_engine(self) -> dict[str, Any]:
        fd = getattr(self.cfg, "fast_decider", None)
        return {"ok": True, **self.engine.get(), "mode": self.prefs.mode, "modes": list(MODES),
                "acting": self.prefs.mode in ACTING_MODES, "live": self.live.on,
                "grounder": grounder_status(getattr(self.supervisor, "grounder", getattr(self.cfg, "grounder", ""))),
                "fast_decider": {"backend": getattr(fd, "backend", "off"), "model": getattr(fd, "model", ""),
                                 "active": self.decider is not None and self.decider.client is not None},
                "queued": len(self._queue), "history": len(self.history.live())}  # fmt: skip

    def set_engine(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        fields = {k: v for k, v in (body or {}).items() if k in EngineSettings.KEYS}
        mode = (body or {}).get("mode")
        if not fields and mode is None:
            return 400, {"ok": False, "error": "nothing to set (" + ", ".join(EngineSettings.KEYS) + ", mode)"}
        try:
            changed = self.engine.update(fields)
            if mode is not None:
                changed = self.prefs.update({"mode": mode}) or changed
        except ValueError as exc:
            return 400, {"ok": False, "error": str(exc)}
        self.supervisor.fps = self.engine.values["fps"]
        if mode is not None and getattr(self.supervisor, "mode", None) != self.prefs.mode and not self.busy():
            # NATIVE2: a running client switches now (dry-run / guide take effect before the next task)
            if hasattr(self.supervisor, "running") and self.supervisor.running() and hasattr(self.supervisor, "retarget"):
                threading.Thread(target=self.supervisor.retarget, args=(self.supervisor.target,),
                                 kwargs={"mode": self.prefs.mode}, name="amadeus-screen-mode", daemon=True).start()  # fmt: skip
            else:
                self.supervisor.mode = self.prefs.mode
        if changed:
            self._audit("screen_engine", {**self.engine.get(), "mode": self.prefs.mode}, "ok")
        return 200, {"ok": True, "changed": changed, **self.get_engine()}

    def route(self, text: str) -> Decision:
        """NATIVE1: the stateless Decider's route for the user's current words only (no history, no persona).
        Without a Decider: the keyword route."""
        if self.decider is not None:
            return self.decider.decide(text, recent=self.recent())
        t0 = time.monotonic()
        hit = keyword_route(text, recent=self.recent())
        return Decision(SCREEN if hit else CHAT, "fallback", (time.monotonic() - t0) * 1000)

    def route_probe(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        text = str((body or {}).get("text") or "")[:400]
        if not text.strip():
            return 400, {"ok": False, "error": "text required"}
        return 200, {"ok": True, **self.route(text).as_dict()}

    def precheck(self, partial: str) -> None:
        """NATIVE1: speculative Decider pre-check on a partial transcript (voice pipeline hook)."""
        if self.speculative_enabled():
            self.decider.precheck(partial)  # type: ignore[union-attr]

    def speculative_enabled(self) -> bool:
        """NATIVE2: pre-checks run only with screen control on, a Decider model and speculative on."""
        return (bool(getattr(self.cfg, "enabled", False)) and self.decider is not None
                and self.decider.client is not None
                and bool(getattr(getattr(self.cfg, "fast_decider", None), "speculative", True)))  # fmt: skip

    def speculative_feed(self) -> SpeculativeFeed:
        """NATIVE2: the debounced partial-transcript feed the voice relay calls (feed(text, final))."""
        if self._feed is None:
            fd = getattr(self.cfg, "fast_decider", None)
            self._feed = SpeculativeFeed(self.precheck, enabled=self.speculative_enabled,
                                         debounce_ms=int(getattr(fd, "debounce_ms", 200)),
                                         min_chars=int(getattr(fd, "min_chars", 3)), log=self.log)  # fmt: skip
        return self._feed

    def precheck_probe(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        text = (body or {}).get("text")
        final = (body or {}).get("final", False)
        if not isinstance(text, str) or not text.strip() or not isinstance(final, bool):
            return 400, {"ok": False, "error": "text (string) and final (bool) required"}
        self.speculative_feed().feed(text, final)
        return 200, {"ok": True, "speculative": self.speculative_enabled()}

    def mark_routed(self, text: str) -> None:
        self._routed = ((text or "").strip(), time.monotonic())

    def routed_recently(self, text: str | None = None, within_s: float = 30.0) -> bool:
        r = self._routed
        if r is None or time.monotonic() - r[1] > within_s:
            return False
        return text is None or r[0] == (text or "").strip()

    def _red(self, text: Any) -> Any:
        return redact_text(text) if isinstance(text, str) and self.engine.values.get("redact") else text

    def status(self) -> dict[str, Any]:
        t = self._task
        return {"enabled": bool(self.cfg.enabled), "running": self.supervisor.running(),
                "installed": self.supervisor.installed(), **self.prefs.get(),
                "used_today": self.meter.used_today(), "replay_entries": 0,
                "task": None if t is None else {"id": t.id, "state": t.state, "text": self._red(t.text[:120]),
                                                "via": t.via, "steps": t.steps},
                "queue": [self._red(q[0][:120]) for q in self._queue],
                "lock_mode": self.gate.mode()}  # fmt: skip

    # --- events, audit ------------------------------------------------------------------------------------

    def _state(self, state: str, task: _Task | None, **extra: Any) -> None:
        if task is not None:
            task.state = state
        payload = {"state": state, "task_id": task.id if task else None,
                   **{k: (self._red(v) if k == "summary" else v) for k, v in extra.items() if v is not None}}  # fmt: skip
        if self.publish is not None:
            try:
                self.publish("screen.state", payload)
            except Exception:  # noqa: BLE001 - no client
                pass

    def _ui(self, kind: str, text: str, task: _Task | None = None, *, final: bool = False,
            spoken: bool = False) -> None:  # fmt: skip
        """BRIEF-C: one screen-task text for Amadeus's own UI (orb subtitle, card); LaTeX opens the Formula Drawer."""
        text = str(self._red(text) or "").strip()
        if self.publish is None or not text:
            return
        tid = task.id if task is not None else None
        try:
            self.publish("screen.ui", screen_ui.event(kind, text, task_id=tid, final=final,
                                                      spoken=spoken and self.speak is not None))  # fmt: skip
            if kind == "confirm" or text == self._ui_tex:
                return
            tex = screen_ui.formula(text, topic=str(self._red(task.text) if task is not None else ""), task_id=tid)
            if tex is not None:
                self._ui_tex = text
                self.publish("formula", tex)
        except Exception:  # noqa: BLE001 - the UI is a hint, never a reason to fail a task
            pass

    def _ui_progress(self, task: _Task | None, line: str = "", verb: str = "") -> None:
        self._ui("progress", screen_ui.progress_text(line, verb, screen_confirm.current_langs()[1]), task)

    def _ui_acting(self, task: _Task | None, verb: str, line: str) -> None:
        """BRIEF-C: a step the client is about to get. A text Freefall would draw is shown by Amadeus instead."""
        v = screen_ui.base_verb(verb)
        if v in MUTATING_VERBS:
            self._ui_progress(task, line, verb)
        elif self.hide_overlay and v in screen_ui.ANSWER_VERBS:
            self._ui("result", screen_ui.quoted(line), task, final=True)
        elif self.hide_overlay and v in screen_ui.SHOW_VERBS:
            self._ui("progress", screen_ui.quoted(line), task)

    def _ui_end(self, task: _Task, state: str) -> None:
        """BRIEF-C: the task's last words on screen: its question, the brain's own result, or the honest fixed line.
        Nothing after a stop, a declined card or a replacement (the card says Stopped); a pause asks by itself."""
        out = task.outcome or {}
        if state == "done" and out.get("status") == "asked":
            self._ui("question", str(task.asked or out.get("said") or ""), task, final=True, spoken=True)
            return
        if "token cap" in (task.summary or ""):
            self._ui("result", screen_ui.shown_part(LINE_TOKEN_CAP), task, final=True, spoken=True)
            return
        if task.stop_reason or _quiet_end(task.summary):
            return
        if state != "done":
            self._ui("result", screen_ui.shown_part(LINE_SCREEN_FAILED), task, final=True, spoken=True)
            return
        words = "" if task.via == "free" else (
            screen_ui.informative(out.get("summary")) or screen_ui.informative(task.said_done))
        if task.verified:
            text = words or screen_ui.shown_part(LINE_SCREEN_DONE)
        else:  # never a bare success claim when the screen check did not confirm it
            text = " ".join(x for x in (screen_ui.shown_part(LINE_SCREEN_UNVERIFIED), words) if x)
        self._ui("result", text, task, final=True, spoken=not words)

    def _audit(self, kind: str, params: dict[str, Any], status: str, note: str | None = None) -> None:
        try:
            if self.engine.values.get("redact"):  # NATIVE1: privacy redaction of what is logged
                params = {k: self._red(v) for k, v in params.items()}
                note = self._red(note)
            self.audit.record(ts=self.clock.now(), source=AUDIT_SOURCE, type=kind, params=params, status=status,
                              note=note)  # fmt: skip
        except (OSError, AttributeError, TypeError):
            pass

    def _say(self, line: str) -> None:
        if self.speak is None:
            return
        speak = self.speak
        line = lines.current(line)

        def run() -> None:
            try:
                speak(line)
            except Exception:  # noqa: BLE001
                pass

        threading.Thread(target=run, daemon=True).start()

    SAY_REPEAT_WINDOW_S = 20.0

    def _say_repeat(self, text: str) -> bool:
        """AMA-55: True when a screen say line repeats (or nearly repeats) the previous one within
        SAY_REPEAT_WINDOW_S; the previous line and its time are updated only when the line is spoken."""
        import difflib

        key = re.sub(r"[\W_]+", " ", text.lower()).strip()
        now = time.monotonic()
        last = getattr(self, "_last_say", None)
        if last is not None and now - last[1] < self.SAY_REPEAT_WINDOW_S and key and (
                key == last[0] or difflib.SequenceMatcher(None, key, last[0]).ratio() >= 0.9):
            return True
        self._last_say = (key, now)
        return False

    # --- limits -----------------------------------------------------------------------------------------

    def cap_reached(self) -> bool:
        cap = self.prefs.daily_cap
        return cap > 0 and self.meter.used_today() >= cap

    # --- hook (called by the patched brain for every line) ---------------------------------------------

    def hook(self, body: dict[str, Any]) -> dict[str, Any]:
        kind = body.get("kind")
        verb = str(body.get("verb") or "")
        line = str(body.get("line") or "")[:300]
        task = self._task
        if kind == "check":
            if task is not None and task.stop_reason == "not confirmed":  # CONFIRM-FIX: no other route after a no
                self._audit("screen_line", {"line": line, "verb": verb}, "refused", "not confirmed")
                return {"allow": False, "reason": "the user did not confirm; the task is stopped"}
            why = self.gate.check_line(verb, body.get("args"))
            if why:
                self._audit("screen_line", {"line": line, "verb": verb}, "refused", f"lock: {why}")
                self._state("error", task, action=line, summary=why)
                if task is not None:
                    task.stop_reason = why
                self._say(LINE_LOCK_REFUSED)
                return {"allow": False, "reason": why}
            if task is not None and task.wait is not None and task.wait.asked_at is not None and task.wait.turn():
                # BRIEF-A 1.4: waiting for the user's answer: lines are at least wait_poll_s apart (the sleep is in
                # WaitThrottle.turn; this hook blocks the brain), and after wait_timeout_s the task gives up once
                if task.want is None:
                    task.want = "pause:wait timeout"
                return {"allow": False, "reason": "no answer from the user; the task stops"}
            mutating = bool(body.get("mutating")) or verb in MUTATING_VERBS
            if mutating and self.cap_reached():
                if task is not None and task.want is None:
                    task.want = "token cap"
                return {"allow": False, "reason": "daily token cap reached"}
            if mutating and task is not None and task.budget is not None:  # BRIEF-A 2.2: per-task budget
                over = task.budget.exceeded()
                if over:
                    if task.want is None:
                        task.want = "pause:" + over
                    return {"allow": False, "reason": f"paused: {over} reached; the user is asked whether to go on"}
                task.budget.add_step()
            if mutating and task is not None:
                task.steps += 1  # THIN-FREEFALL: counted for the audit only; no Amadeus step cap
            # LIVEFIX2: a send / delete shortcut (`press cmd+shift+d`) always gets the card unless the policy is off.
            # THIN-FREEFALL: with the offline decider (no screenshot) Amadeus's own send / delete / pay / password /
            # Trash check also asks here under "risky", so a risky step never depends on the decider's verdict.
            shortcut = self.prefs.policy in ("risky", "off") and screen_confirm.shortcut_kind(
                line, verb=verb, lookup=getattr(self, "menu_lookup", None)) is not None  # NATIVE1; AMA-62 follow-up
            task_text = task.text if task is not None else ""
            risky = mutating and self.prefs.policy == "risky" and self.risky_step(line, line, verb, task_text)
            every = mutating and (self.prefs.policy == "every" or shortcut or risky)
            return {"allow": True, "confirm": every}
        if kind == "confirm":
            # LIVE-ROUTE (AMA-53): the brain asks here when its gate flagged a step or our "check" answered
            # confirm:true. The card shows only for Amadeus's own hard risky checks (_confirm); every other flagged
            # step ("the focused element is unknown") is auto-approved. A denial or a timeout ends the whole task.
            if task is not None:
                task.carded = False
            ok = self._confirm(line, str(body.get("summary") or line), str(body.get("reason") or ""), verb=verb)
            if not ok and task is not None and not task.done.is_set():
                task.stop_reason = task.stop_reason or "not confirmed"
                task.want = "not confirmed"
            return {"approved": ok is True}
        if kind == "acting":  # the client is about to get the step: UI state only (the outcome is audited below)
            x, y = body.get("x"), body.get("y")
            if verb == "done" and task is not None:  # LIVEFIX3: the brain says it finished
                task.said_done = split_line(line)[1] or "done"
            if verb in MUTATING_VERBS or x is not None:  # not the brain's bookkeeping lines (done, task done, ...)
                self._state("acting", task, action=line, x=x, y=y)
            self._ui_acting(task, verb, str(body.get("line") or ""))
            return {"ok": True}
        if kind == "result":
            # THIN-FREEFALL: audited after the client's answer, so a refused click (stale_target, blocked window)
            # is logged as failed, never as "posted"
            ok = bool(body.get("ok"))
            self._audit("screen_step", {"line": line, "verb": verb}, "ok" if ok else "failed",
                        None if ok else str(body.get("error") or "")[:200])  # fmt: skip
            if task is not None and task.loop is not None and verb in MUTATING_VERBS:
                task.loop.step(line)  # BRIEF-A 1.3: this planner turn's step sequence
            if task is not None and verb in MUTATING_VERBS:
                if ok:
                    task.lines.append(line)
                    if verb == "open":  # FIX: the brain's `open "Notes"` does not raise an app that already runs
                        name = split_line(line)[1]
                        task.opened = name or task.opened
                        if name and not re.match(r"^[a-z][a-z0-9+.-]*://", name, re.IGNORECASE) and "." not in name:
                            threading.Thread(target=self._activate, args=(name,), daemon=True).start()
                else:
                    task.fails += 1
            return {"ok": True}
        if kind == "live":  # BRIEF-C: the live model's own words (Freefall showed them in its bubble)
            if self.hide_overlay and self.live.on and not self.busy():  # a task reports its own, checked result
                self._ui("result", str(body.get("text") or ""), None, final=True)
            return {"ok": True}
        if kind == "say":  # THIN-FREEFALL (A17): the brain's say line (often a question) reaches the user's voice
            text = " ".join(str(body.get("text") or "").split())[:400]
            if text and task is not None and not task.done.is_set():
                task.asked = text
                if task.wait is not None and text.rstrip().endswith(("?", "\uff1f")):
                    task.wait.asked()  # BRIEF-A 1.4: it waits for the user's answer from now on
                full = str(body.get("text") or "")  # BRIEF-C: uncut, so a formula stays whole
                self._ui("question" if text.rstrip().endswith(("?", "\uff1f")) else "progress", full, task,
                         spoken=True)  # fmt: skip
                if self._say_repeat(text):  # AMA-55: no queued TTS for the same line said again moments ago
                    self._audit("screen_say", {"text": text}, "skipped", "repeat")
                    return {"ok": True}
                self._audit("screen_say", {"text": text}, "ok")
                self._say(f"[neutral] {text}")
            return {"ok": True}
        if kind == "outcome":  # THIN-FREEFALL (A16): the brain's real final status, sent before the task ends
            if task is not None and (task.id is None or body.get("task_id") in (None, task.id)):
                task.outcome = {k: body.get(k) for k in ("status", "summary", "verified_p", "said")}
            return {"ok": True}
        if kind == "usage":
            total = self.meter.add(body.get("input"), body.get("output"), body.get("images"))
            cache = {k: body[k] for k in ("cached", "cache_write") if body.get(k) is not None}  # BRIEF-D
            self._audit("screen_usage", {"model": str(body.get("model") or "")[:80], "input": body.get("input"),
                                         "output": body.get("output"), "images": body.get("images"),
                                         "today": total, **cache}, "ok")  # fmt: skip
            if task is not None and task.want is None and self.cap_reached():
                task.want = "token cap"
            if task is not None and task.want is None:
                self._guard_turn(task, body)
            return {"ok": True}
        if kind == "turn":  # BRIEF-D: what one planner turn saw (full | crop | low) and how many steps it ran
            keys = ("view", "why", "area", "steps", "stopped")
            self._audit("screen_turn", {**{k: body.get(k) for k in keys}, "task_id": getattr(task, "id", None)}, "ok")
            return {"ok": True}
        if kind == "paused":  # CONTINUOUS-TASK: the user took the mouse / keyboard; the task resumes when idle
            self._audit("screen_paused", {"reason": str(body.get("reason") or "")[:80],
                                          "task_id": getattr(task, "id", None)}, "ok")  # fmt: skip
            return {"ok": True}
        if kind in ("verify", "progress"):  # an older vendor patch: nothing to do (the brain judges by itself)
            return {"ok": True} if kind == "progress" else {"done": None}
        return {"error": "unknown kind"}

    def hook_reply(self, body: dict[str, Any]) -> dict[str, Any]:
        """BRIEF-D: what the brain gets over HTTP: hook()'s answer, plus whether a "confirm" really showed the card."""
        task = self._task
        out = self.hook(body)
        if body.get("kind") == "confirm":
            out = {**out, "card": bool(task is not None and task.carded)}
        return out

    def _guard_turn(self, task: _Task, body: dict[str, Any]) -> None:
        """BRIEF-A: one planner model call ended (its usage arrived): budget tokens, loop check, wait throttle."""
        from core.task_guard import PAUSE_LOOP, screen_signature

        if task.budget is not None:
            task.budget.add_tokens(body.get("input"), body.get("output"))
            task.budget.add_cached(body.get("cached"))
            over = task.budget.exceeded()
            if over and over != "step budget":  # steps pause at the next mutating check (that step never runs)
                task.want = "pause:" + over
                return
        if task.loop is not None and task.loop.end_turn(screen_signature(self._front)):
            task.want = "pause:" + PAUSE_LOOP

    def _pause(self, task: _Task, reason: str) -> None:
        """BRIEF-A: stop the brain, keep the task's progress for a resume, ask once (one short line)."""
        from core.task_guard import PAUSE_LOOP, PAUSE_WAIT, PausedTask

        task.stop_reason = "paused"
        try:
            if self.supervisor.running():
                self.supervisor.mcp().call("freefall_stop", {}, timeout_s=3)
        except MCPError:
            pass
        b = task.budget
        self._paused = PausedTask(task.text, reason, list(task.lines[-12:]), task.steps, b.tokens if b else 0)
        self._audit("screen_paused", {"reason": reason, "task_id": task.id, "steps": task.steps,
                                      "tokens": b.tokens if b else None, "cached": b.cached if b else None},
                    "asked")  # fmt: skip
        line = (LINE_WAIT_TIMEOUT if reason == PAUSE_WAIT else LINE_PAUSED_LOOP if reason == PAUSE_LOOP
                else LINE_PAUSED_BUDGET)  # fmt: skip
        self._say(line)
        self._finish(task, "error", f"paused: {reason}")
        self._ui("result" if reason == PAUSE_WAIT else "question", screen_ui.shown_part(line), task, final=True,
                 spoken=True)  # fmt: skip

    def paused_task(self) -> Any:
        """BRIEF-A: the last paused task while it can still be resumed, else None."""
        p = self._paused
        if p is None or not p.alive(float(self.guards.pause_ttl_s)):
            return None
        return p

    def _arm_guards(self, task: _Task) -> None:
        from core.task_guard import LoopGuard, TaskBudget, WaitThrottle

        g = self.guards
        task.budget = TaskBudget(g.budget_steps, g.budget_tokens) if g.budget else None
        task.loop = LoopGuard(g.loop_repeat) if g.loop_guard else None
        task.wait = WaitThrottle(g.wait_poll_s, g.wait_timeout_s) if g.wait_throttle else None

    def needs_card(self, line: str, summary: str, verb: str = "", task_text: str = "", reason: str = "") -> bool:
        """FIX: under "risky only" just send / delete / pay / purchase / submit ask. Opening an app or typing
        text never asks; a Return (a typed newline, `press return`) asks only when the task itself is risky.
        LIVEFIX2: a send / delete shortcut (Cmd+Shift+D, Cmd+Return, Cmd+Delete, or the brain's `sends:` /
        `deletes:` verdict) always asks."""
        v = (verb or line.split(" ", 1)[0]).lower()
        if screen_confirm.shortcut_kind(line, summary, reason, v, lookup=getattr(self, "menu_lookup", None)):
            return True
        if v == "open":
            return False
        if v in ("type", "el_type") and (PASSWORD_RX.search(line) or PASSWORD_RX.search(summary)
                                         or PASSWORD_RX.search(reason or "")):  # fmt: skip
            return True
        if ENTER_RX.search(line):
            return is_risky_text(task_text) or (v != "type" and is_risky_text(summary))
        if v == "type":
            return False
        return is_risky_text(line) or is_risky_text(summary)

    def risky_step(self, line: str, summary: str, verb: str = "", task_text: str = "", reason: str = "") -> bool:
        """LIVE-ROUTE (AMA-53): Amadeus's own hard risky checks under "risky", the same at kind "check" and kind
        "confirm": send / delete / pay / purchase / submit, password typing, Trash, send / delete shortcuts, a Return
        in a risky task (needs_card), and a pixel press in a send / delete / pay / Trash task (it may be that very
        button)."""
        v = (verb or (line or "").strip().split(" ", 1)[0]).lower()
        return self.needs_card(line, summary, v, task_text, reason) or (
            v in ("click", "double", "drag") and is_risky_text(task_text))

    def _close_check(self, line: str, summary: str, verb: str) -> tuple[bool, str]:
        """AMA-64: (False, why) for a close / quit step (screen_confirm.close_needs_card). Close / quit never asks
        (The user's call); the result only names the reason for an honest audit note. "every" still asks for every step."""
        kind = screen_confirm.close_kind(line, summary, verb)
        if not kind:
            return False, ""
        try:
            front = self._front_bundle()
        except Exception:  # noqa: BLE001 - only used for the audit note
            front = None
        return screen_confirm.close_needs_card(kind, front)

    def _no_card_note(self, line: str, summary: str, verb: str, reason: str) -> str:
        """AMA-63: the real reason a step got no card under "risky", for an honest audit."""
        why = self._close_check(line, summary, (verb or line.split(" ", 1)[0]).lower())[1]
        if why:
            return why  # "own app" / "close: no card by design"
        m = re.match(r"\s*risk\s+([\d.]+)\s*>=\s*([\d.]+)", reason or "")
        if m and float(m.group(1)) >= float(m.group(2)):
            return "vendor flag only: no amadeus risky kind"
        return "not risky"

    def _confirm(self, line: str, summary: str, reason: str, *, verb: str = "", force: bool = False) -> bool:
        """The confirm card. force: always ask (NATIVE2 MCP). "every" always asks. LIVE-ROUTE (AMA-53): under
        "risky" / "off" the card shows ONLY when Amadeus's own hard checks say so (risky_step / needs_card) or our
        own "check" already asked for it (reason "amadeus: ..."); the brain gate's other flags (e.g. "the focused
        element is unknown") are auto-approved and audited, never a card."""
        policy = self.prefs.policy
        task = self._task
        task_text = task.text if task is not None else ""
        if force:  # NATIVE2: a risky MCP call always gets the card, whatever the policy
            pass
        elif policy == "every":
            pass
        elif reason.startswith("amadeus: confirm"):  # our own "check" hook answered confirm:true (risky step)
            pass
        elif policy == "off" and not self.needs_card(line, summary, verb, task_text, reason):
            # NATIVE1: "off" never skips send / delete / pay / password
            self._audit("screen_confirm", {"line": line, "reason": reason[:200]}, "approved", "policy off")
            return True
        elif policy == "risky" and not self.risky_step(line, summary, verb, task_text, reason):
            self._audit("screen_confirm", {"line": line, "reason": reason[:200]}, "approved",
                        self._no_card_note(line, summary, verb, reason))  # fmt: skip  AMA-63: honest note
            return True
        if task is not None:
            task.confirmed.add(line)
        if self.confirm_fn is None:
            self._audit("screen_confirm", {"line": line, "reason": reason[:200]}, "denied", "no confirm card")
            return False
        # CONFIRM: the card and the spoken question in plain words (never the raw step), in the user's languages
        hint = screen_confirm.shortcut_kind(line, summary, reason, verb, lookup=getattr(self, "menu_lookup", None))
        plain = screen_confirm.describe(line, summary, task.text if task is not None else "", hint)
        g = self.guards
        key = (plain.kind, plain.target or "")
        if g.delete_once and task is not None and plain.target and key in task.approved_targets:
            # BRIEF-A 1.4: one card covers the same NAMED target for the rest of this task (an unnamed one asks again)
            self._audit("screen_confirm", {"line": line, "reason": reason[:200], "policy": policy}, "approved",
                        f"already confirmed for this task: {plain.kind} {plain.target}")  # fmt: skip
            return True
        voice, subtitle = screen_confirm.current_langs()
        if g.utterance_language and task is not None:  # BRIEF-A 1.4: the language the user spoke, not Settings
            said = (getattr(self, "_utterance", None) or ("",))[0] or ""
            # card + subtitle of the spoken question follow the user's words; the voice stays the Settings voice
            subtitle = screen_confirm.utterance_lang(said, task.text, default=subtitle)
        text = screen_confirm.card_text(plain, subtitle)
        self._state("awaiting_confirm", task, action=text, kind=plain.kind)
        self._ui("confirm", text, task, spoken=True)  # BRIEF-C
        self._say(screen_confirm.spoken_line(plain, voice, subtitle))
        if task is not None:
            task.carded = True
        try:
            outcome = self.confirm_fn({"action": summary[:200], "reason": reason[:200], "policy": policy,
                                       "text": text, "lang": subtitle, "kind": plain.kind})  # fmt: skip
        except Exception:  # noqa: BLE001
            outcome = "error"
        ok = outcome == "confirm"
        if ok and task is not None and plain.target:
            task.approved_targets.add(key)
        self._audit("screen_confirm", {"line": line, "reason": reason[:200], "policy": policy},
                    "approved" if ok else "denied", outcome)  # fmt: skip
        self._state("acting" if ok else "error", task, action=summary[:200],
                    summary=None if ok else f"not confirmed ({outcome})")  # fmt: skip
        if ok:
            self._ui_progress(task, line, verb)
        return ok

    # --- tasks --------------------------------------------------------------------------------------------

    def busy(self) -> bool:
        t = self._task
        return t is not None and not t.done.is_set()

    def reply_guard(self, user_text: str, reply: str, calling: bool = False) -> str | None:
        """SKYDIVE-FIX: the chat reply of a turn whose action was handed to the screen pipeline must not say it
        already happened. Still running (or queued): the honest "working on it" line instead; ended without
        success: nothing (the failed line is said by the app). None = keep the reply."""
        try:
            pending = calling or self.busy() or bool(self._queue) or self.routed_recently(user_text)
        except Exception:  # noqa: BLE001
            return None
        if not pending or not claims_done(reply):
            return None
        if calling:  # the screen_task call in this same round has not run yet
            self._audit("screen_ack", {"reply": str(reply)[:160]}, "replaced", "claimed done before the call ran")
            return lines.current(LINE_SCREEN_WORKING)
        t = self._task
        if t is not None and t.done.is_set() and not self._queue:
            if t.state == "done":
                return None  # it really finished: the claim is true
            self._audit("screen_ack", {"reply": str(reply)[:160]}, "dropped", "claimed done; the task failed")
            return ""
        self._audit("screen_ack", {"reply": str(reply)[:160]}, "replaced", "claimed done before the result")
        return lines.current(LINE_SCREEN_WORKING)

    def _focus_bundle(self, task: _Task) -> str | None:
        if task.target:
            return task.target
        if task.opened and self.index is not None:
            try:
                info = self.index.resolve(task.opened)
            except Exception:  # noqa: BLE001
                info = None
            return info.bundle if info is not None else None
        return None

    def route_context(self) -> str | None:
        """NATIVE-SKYDIVE: the words of the running or just-ended screen task, for the router (so a correction or
        "make the next move" goes to that task, not to chat). None when no task is running or recent."""
        paused = self.paused_task() if not self.busy() else None
        if paused is not None:  # BRIEF-A: a paused task waits for the user's go-ahead (or a new request)
            return "(paused; it asked the user whether to go on) " + self._red(paused.text[:140])
        t = self._task
        if t is None or not self.recent():
            return None
        return self._red(t.text[:160])

    def recent(self, within_s: float = 120.0) -> bool:
        """LIVEFIX3: a task is running or ended a short while ago, so "then select New Email" is a next step."""
        return self.busy() or (self._last_end > 0 and time.monotonic() - self._last_end <= within_s)

    def _brain_text(self, task: _Task) -> str:
        """LIVEFIX3: the task text plus the exact names of the apps it names ("outlook" -> "Microsoft Outlook"),
        so the brain's `open` line finds them."""
        text = task.text
        if self.index is not None:
            low = normalize(text)
            exact: list[str] = []
            try:
                for app in self.index.apps():
                    said = [n for n in app.names if (len(n) >= 3 and n.isascii() and re.search(
                        r"(?<![a-z0-9])" + re.escape(n) + r"(?![a-z0-9])", low)) or (not n.isascii() and len(n) >= 2
                                                                               and n in low)]  # fmt: skip
                    if said and all(self.index.generic(n) is not None for n in said):
                        # REAL-BUGS: only generic words ("mail", "email") named it: they mean the default /
                        # preferred app for that kind (screen.email_app), not this one
                        app = self.index.generic(said[0]) or app
                    if said and any(n != app.name.lower() for n in said) and app.name not in exact:
                        exact.append(app.name)
            except Exception:  # noqa: BLE001 - a hint only
                exact = []
            if exact and len(exact) <= 3:
                text += "\n(Exact app names for open lines: " + ", ".join(f'"{n}"' for n in exact) + ".)"
        text += "\n\n" + CONTINUOUS_NOTE  # CONTINUOUS-TASK: an ongoing request is not done after one step
        text += "\n" + DELETE_SELECTION_NOTE  # BRIEF-A 1.4: no delete key press without a verified selection
        hint = self.history.hint(redact=bool(self.engine.values.get("redact"))) if self.history.ttl_s > 0 else ""
        if hint:  # NATIVE1: earlier screen tasks (30 min) for "that" / "again"; never the dialogue's chat
            text += "\n\n" + hint
        return text

    def note_utterance(self, text: str) -> None:
        """SPEEDFIX: the user's words of this turn (the replay key for the screen_task the model may call)."""
        self._utterance = ((text or "").strip()[:500], time.monotonic())

    def _take_utterance(self) -> str | None:
        u, self._utterance = self._utterance, None
        return u[0] if u is not None and u[0] and time.monotonic() - u[1] <= 30.0 else None

    def direct_ok(self, text: str) -> bool:
        """FIX: a plain screen request the free path can do (open an app / site, web search, keys) skips the chat
        model, so no reply can claim it is done first; the result line is said when it has finished.
        SPEEDFIX: tried on the raw words (chatter before the ask is fine); a running task is replaced, not a refusal."""
        if not self.cfg.enabled or not getattr(self.cfg, "free_path", False) or self.index is None:
            return False
        if self.runner is None or not match_screen_request(text) or is_nudge(text):
            return False
        try:
            return bool(plan_free(text, self.index, search_url=getattr(self.cfg, "search_url", DEFAULT_SEARCH_URL)))
        except Exception:  # noqa: BLE001
            return False

    def run_and_report(self, text: str) -> dict[str, Any]:
        """run_task, waited for to the end; then the fixed done / failed line. Refusals, cards, limits and a
        spoken stop already said their own line (or the user stopped it): nothing more is said."""
        out = self.run_task(text, wait_s=float(self.cfg.task_timeout_s) + 15)
        if out.get("state") in ("running", "queued") or out.get("refused"):  # SKYDIVE-FIX: queued is not a failure
            return out
        task = self._task
        line = self._result_line(task) if task is not None and task.done.is_set() else (
            None if _quiet_end(out.get("summary")) else LINE_SCREEN_FAILED)  # fmt: skip
        if line:
            self._say(line)
        return out

    @staticmethod
    def _result_line(task: _Task) -> str | None:
        """THIN-FREEFALL (A16): the honest end line. "Done." only for a done the screen check confirmed; a question
        the brain asked was already spoken (nothing more); done by the brain's word alone = "couldn't confirm";
        anything else = failed. A refusal, card, limit, stop or replacement said its own line (None)."""
        if task.stop_reason or _quiet_end(task.summary):
            return None
        if task.state == "done":
            if task.asked is not None and (task.outcome or {}).get("status") == "asked":
                return None
            return LINE_SCREEN_DONE if task.verified else LINE_SCREEN_UNVERIFIED
        return LINE_SCREEN_FAILED

    def run_tool(self, instruction: str) -> dict[str, Any]:
        """NATIVE1: the chat model's screen_task call. When the Decider already sent this turn's words to the
        screen pipeline, the ack turn's (paraphrased) call never starts or queues a duplicate."""
        # CONTINUOUS-TASK: only a call for the words the Decider routed THIS turn is a duplicate. Any route in the
        # last 30 s used to swallow the next turn's call ("keep going" after a stopped task got a fake "running")
        u = self._utterance
        if self.routed_recently(u[0] if u is not None and u[0] else None):
            t = self._task
            return {"ok": True, "state": "running" if self.busy() else (t.state if t else "running"),
                    "finished": not self.busy(), "via": "decider", "note": RUNNING_NOTE}  # fmt: skip
        return self.run_task(instruction)

    def run_task(self, instruction: str, *, wait_s: float | None = None) -> dict[str, Any]:
        text = (instruction or "").strip()[:500]
        if not self.cfg.enabled:
            self._audit("screen_task", {"text": text}, "refused", "screen.enabled false")
            return {"ok": False, "error": "screen control is turned off"}
        if not text:
            return {"ok": False, "error": "empty instruction"}
        why = self.gate.check_task(text)
        if why:
            self._audit("screen_task", {"text": text}, "refused", f"lock: {why}")
            self._state("error", None, summary=why)
            self._ui("result", screen_ui.shown_part(LINE_LOCK_REFUSED), None, final=True, spoken=True)
            self._say(LINE_LOCK_REFUSED)
            return {"ok": False, "refused": why, "note": "A study or sleep lock is on; this cannot be opened."}
        raw = self._take_utterance()
        with self._tlock:
            old = self._task if self.busy() else None
            how = self._overlap(old, text, raw) if old is not None else "start"
            if old is not None and how == "continue":
                # THIN-FREEFALL (A9): it goes on (no restart); new words reach its next turn
                if intent_key(said_words := (raw or text)) != intent_key(old.text):
                    self.forward_utterance(said_words)
                return {"ok": True, "state": "running", "finished": False, "task_id": old.id, "via": old.via,
                        "note": RUNNING_NOTE}  # fmt: skip
            if old is not None and how == "queue":
                # NATIVE1: Freefall TaskStore semantics: active / queued / done. A new request waits its turn;
                # only an explicit stop / cancel / "instead" interrupts the running task.
                if any(intent_key(q[0]) == intent_key(text) for q in self._queue):
                    pos = 1 + [intent_key(q[0]) for q in self._queue].index(intent_key(text))
                elif len(self._queue) >= int(getattr(self.cfg, "queue_max", 5)):
                    return {"ok": False, "state": "rejected", "error": "the screen task queue is full",
                            "note": "Say that a few tasks are already waiting."}  # fmt: skip
                else:
                    self._queue.append((text, raw))
                    pos = len(self._queue)
                    self._audit("screen_task", {"text": text, "position": pos}, "queued")
                    self._state("queued", None, summary=text[:120], position=pos)
                return {"ok": True, "state": "queued", "finished": False, "position": pos, "via": "queue",
                        "note": QUEUED_NOTE}  # fmt: skip
            if old is not None:  # SPEEDFIX: replace on a new task (was: "already running; say stop first")
                self._queue.clear()  # NATIVE1: "instead / cancel": the waiting ones go too
                self._replace(old)
            paused = self.paused_task() if old is None else None
            if paused is not None:  # BRIEF-A: the next screen request after a pause resumes it with its progress
                self._paused = None
                self._audit("screen_task", {"text": paused.text[:200], "said": (raw or text)[:200]}, "resumed")
                text = paused.resume_text(raw or text)[:1500]
            task = _Task(None, text, time.monotonic())
            if paused is not None:
                task.lines = list(paused.lines)  # BRIEF-D: a second pause still knows the steps before the first
            self._arm_guards(task)  # a fresh step and token budget, also for a resumed task
            self._task = task
        acting = self.prefs.mode in ACTING_MODES  # NATIVE2: dry-run / guide never inject, so no system commands
        # 1) free path: system commands, no model
        if acting and self.index is not None and self.runner is not None and getattr(self.cfg, "free_path", False):
            try:
                steps = plan_free(text, self.index, search_url=getattr(self.cfg, "search_url", DEFAULT_SEARCH_URL))
            except Exception:  # noqa: BLE001 - a planner bug only costs tokens
                steps = None
            if steps:
                return self._run_free(task, steps)
        # 2) the vision model (Freefall brain), as upstream runs it: no replay cache, no client restarts
        if self.cap_reached():
            self._audit("screen_task", {"text": text}, "refused", "daily token cap")
            self._say(LINE_TOKEN_CAP)
            self._finish(task, "error", "daily token cap reached")
            return {"ok": False, "refused": "daily token cap reached",
                    "note": "Today's screen control token limit is used up (Settings)."}  # fmt: skip
        task.via = "model"
        target = self._target_for(text)
        task.target = target
        self._audit("screen_task", {"text": text, "via": "model", "target": target}, "requested")
        if target and acting:  # FIX: the named app comes to the front even when it was already running (drive needs it there)
            self._activate(target)
        # THIN-FREEFALL (A10): the client keeps capturing the whole display; no Private-mode restart per named app
        err = self.supervisor.start()
        if err:
            self._finish(task, "error", f"screen control not available: {err}")
            return {"ok": False, "error": f"screen control not available: {err}"}
        self._state("looking", task)
        self._ui_progress(task)
        if self.gate.mode() is not None:  # the watchdog leaves alone what was already in front before the task
            try:
                task.baseline = self._front()
            except Exception:  # noqa: BLE001
                task.baseline = None
        err = self._start_brain_task(task, None)
        if err:
            self._finish(task, "error", f"could not start: {err}")
            return {"ok": False, "error": f"could not start: {err}"}
        self._audit("screen_task", {"text": text, "task_id": task.id, "planner": task.planner}, "started")
        self.log(f"screen: task #{task.id} planner {task.planner or '?'}")  # LIVE-ROUTE: which model path ran
        threading.Thread(target=self._monitor, args=(task,), name="amadeus-screen-task", daemon=True).start()
        return self._reply(task, wait_s)

    def _overlap(self, old: _Task, text: str, raw: str | None) -> str:
        """A new screen request while `old` runs -> "continue" | "queue" | "replace".
        THIN-FREEFALL (A9): only an explicit "instead / cancel / stop that" replaces the running task; a chained or
        clearly separate job (another app) queues when the queue is on. Anything else (a correction, a nudge, "drag
        it", the same goal in other words) goes on in the running task: its words are passed to the brain's next
        turn (forward_utterance), so the planner keeps its context instead of starting cold."""
        said = raw or text
        if wants_replace(said):
            return "replace"
        if self.engine.values.get("queue") and (wants_queue(said) or self._independent(old, text)):
            return "queue"
        return "continue" if old.via == "model" else "replace"

    def forward_utterance(self, text: str) -> bool:
        """THIN-FREEFALL (A9): the user's words while a model task runs reach that task's next planner turn
        (Freefall `add_utterance`). False when nothing runs or the brain did not take them."""
        t = self._task
        words = " ".join((text or "").split())[:500]
        if t is None or t.done.is_set() or t.via != "model" or not words:
            return False
        if t.wait is not None:
            t.wait.answered()  # BRIEF-A: the user spoke; no more slow waiting
        try:
            out = self.supervisor.mcp().call("freefall_add_utterance", {"text": words}, timeout_s=3)
        except (MCPError, AttributeError):
            out = None
        ok = isinstance(out, dict) and out.get("added") is True
        self._audit("screen_utterance", {"text": words[:200], "task_id": t.id}, "ok" if ok else "failed")
        return ok

    def _reply(self, task: _Task, wait_s: float | None) -> dict[str, Any]:
        """SPEEDFIX: the chat tool waits only `reply_wait_s` (about 2 s). Still running: an honest "started, not
        finished" result, and the done / failed line is said by the app when the task ends."""
        wait = self.cfg.reply_wait_s if wait_s is None else wait_s
        if task.done.wait(max(0.0, wait)):
            ok = task.state == "done"
            out = {"ok": ok, "state": task.state, "summary": task.summary, "task_id": task.id, "via": task.via}
            if not task.verified:
                out["verified"] = False
            if task.asked is not None and (task.outcome or {}).get("status") == "asked":
                out["asked"] = task.asked
                out["note"] = "The app asked the user this question aloud; wait for their answer."
            return out
        if wait_s is None:
            self._announce_when_done(task)
        return {"ok": True, "state": "running", "finished": False, "task_id": task.id, "via": task.via,
                "note": RUNNING_NOTE}  # fmt: skip

    def _announce_when_done(self, task: _Task) -> None:
        """SPEEDFIX: say the done / failed line once the task the chat reply called "started" has ended. A refusal,
        card, limit, stop or replacement already said its own line (or needs none)."""
        task.announce = True

        def run() -> None:
            if not task.done.wait(float(self.cfg.task_timeout_s) + 30):
                return
            line = self._result_line(task)
            if line:
                self._say(line)

        threading.Thread(target=run, name="amadeus-screen-announce", daemon=True).start()

    def _replace(self, old: _Task) -> None:
        """SPEEDFIX: a new request while a task runs: end the old one (freefall_stop, no kill: the warm sidecar
        stays up) and start the new one. Its done / failed line is never said."""
        old.stop_reason = "replaced"
        if old.via == "model":
            try:
                if self.supervisor.running():
                    self.supervisor.mcp().call("freefall_stop", {}, timeout_s=3)
            except MCPError:
                pass
        self._audit("screen_stop", {"reason": "replaced", "killed": False, "text": old.text[:120]}, "ok")
        self._finish(old, "error", "stopped (replaced by a new request)")

    def _start_brain_task(self, task: _Task, provider: str | None) -> str | None:
        """freefall_run_task (retries while the brain still finishes the last task). None = started."""
        args: dict[str, Any] = {"text": self._brain_text(task), "mode": getattr(self.supervisor, "mode", "background")}
        planner = str(self.engine.values.get("planner") or "")
        decider = str(self.engine.values.get("decider") or "")
        if provider:
            args["provider"] = provider
        elif planner and planner != getattr(self.supervisor, "provider", planner):
            args["provider"] = planner  # NATIVE1: switched in Settings without a sidecar restart
        if decider and decider != getattr(self.supervisor, "decider", decider):
            args["decider"] = decider  # NATIVE1: the planner / decider split, per task
        t0 = time.monotonic()
        end = t0 + 15  # the brain can still be finishing the last task's trailing lines
        stopped = False
        while True:
            try:
                started = self.supervisor.mcp().call("freefall_run_task", args)
                break
            except MCPError as exc:
                if "busy" in str(exc) and time.monotonic() < end and not task.stop_reason:
                    if not stopped and time.monotonic() - t0 > 4:  # the last task is over for us: end its leftovers
                        stopped = True
                        try:
                            self.supervisor.mcp().call("freefall_stop", {}, timeout_s=3)
                        except MCPError:
                            pass
                    time.sleep(1.0)
                    continue
                return str(exc)
        task.id = started.get("task_id") if isinstance(started, dict) else None
        task.planner = str(args.get("provider") or getattr(self.supervisor, "provider", "") or "")
        return None

    def _target_for(self, text: str) -> str | None:
        """The bundle id of the ONE running app the instruction names (brought to the front before the brain
        starts), else None. THIN-FREEFALL: it no longer restarts the client to capture only that app."""
        if self.index is None:
            return None
        low = normalize(text)
        hits = self._app_hits(text)
        if len(hits) > 1:
            return None
        if not hits:  # SPEEDFIX: "the browser" / "my email" -> the default app; a web task -> the browser in front
            try:
                return self._generic_target(low)
            except Exception:  # noqa: BLE001 - a target is only an optimisation (whole display otherwise)
                return None
        bundle = next(iter(hits))
        try:
            return bundle if self._app_running(bundle) else None
        except Exception:  # noqa: BLE001
            return None

    def _app_hits(self, text: str) -> set[str]:
        """The bundle ids of the apps the words name (the app index's names; none without an index)."""
        if self.index is None:
            return set()
        low = normalize(text)
        hits: set[str] = set()
        for app in self.index.apps():
            for n in app.names:
                if n.isascii():
                    if len(n) >= 3 and re.search(r"(?<![a-z0-9])" + re.escape(n) + r"(?![a-z0-9])", low):
                        hits.add(app.bundle)
                elif len(n) >= 2 and n in low:
                    hits.add(app.bundle)
        return hits

    def _independent(self, old: _Task, text: str) -> bool:
        """SKYDIVE-FIX: the new request names one app and the running task works in another: a separate job."""
        try:
            new = self._app_hits(text)
            if len(new) != 1:
                return False
            was = self._focus_bundle(old) or next(iter(self._app_hits(old.text)), None)
        except Exception:  # noqa: BLE001
            return False
        return bool(was) and was not in new

    def _generic_target(self, low: str) -> str | None:
        """SPEEDFIX: AX-first needs a target app. A generic name targets the system default handler (launched by
        _activate if closed); a browser-ish task that names no app targets the frontmost app when it is a browser."""
        assert self.index is not None
        for scheme, words in GENERIC_TARGETS.items():
            for w in words:
                if (w.isascii() and re.search(r"(?<![a-z0-9-])" + re.escape(w) + r"(?![a-z0-9-])", low)) or \
                        (not w.isascii() and w in low):
                    try:
                        bid = self.index.handler_bundle(scheme)
                        info = self.index.by_bundle(bid) if bid else None
                    except Exception:  # noqa: BLE001
                        info = None
                    return info.bundle if info is not None else None
        if WEBBY_TASK.search(low):
            try:
                front = self._front_bundle()
            except Exception:  # noqa: BLE001
                front = None
            info = self.index.by_bundle(front) if front else None
            if info is not None and _is_browser(info, self.index):
                return info.bundle
        return None

    def _activate(self, app: str) -> None:
        if self.runner is None or not hasattr(self.runner, "activate"):
            return
        try:
            err = self.runner.activate(app)
        except Exception as exc:  # noqa: BLE001
            err = type(exc).__name__
        if err:
            self.log(f"screen: bring {app} to the front: {err}")

    # --- free path and replay (no model) ----------------------------------------------------------------

    def _gate_step(self, task: _Task, verb: str, target: str, bundle: str | None = None) -> str | None:
        why = self.gate.check_line(verb, {"text": target}) if verb in ("open", "type") else None
        if why is None and bundle:
            why = self.gate.check_front(bundle, None)
        if why:
            self._audit("screen_line", {"line": f'{verb} "{target}"'[:300], "verb": verb, "via": task.via},
                        "refused", f"lock: {why}")  # fmt: skip
            self._say(LINE_LOCK_REFUSED)
            task.stop_reason = why
            self._finish(task, "error", why)
        return why

    def _card(self, task: _Task, line: str, risky: bool) -> bool:
        """The confirm policy for steps that bypass the brain: every = a card per step, risky = flagged steps."""
        policy = self.prefs.policy
        risky = risky or screen_confirm.shortcut_kind(
            line, lookup=getattr(self, "menu_lookup", None)) is not None  # LIVEFIX2: send / delete shortcuts
        if policy == "every" or (policy == "risky" and risky):
            if not self._confirm(line, line, "every step" if policy == "every" else "risky step"):
                task.stop_reason = "not confirmed"
                self._finish(task, "error", "not confirmed")
                return False
        return True

    def _run_free(self, task: _Task, steps: list[FreeStep]) -> dict[str, Any]:
        assert self.runner is not None and self.index is not None
        task.via = "free"
        self._audit("screen_task", {"text": task.text, "via": "free", "steps": [s.line for s in steps]}, "requested")
        self._state("looking", task)
        for step in steps:
            if task.done.is_set():  # SPEEDFIX: replaced by a newer request
                return {"ok": False, "state": task.state, "summary": task.summary, "via": "free"}
            if step.kind == "app":
                info = self.index.resolve(Path(step.target).stem)
                if self._gate_step(task, "open", Path(step.target).stem, info.bundle if info else None):
                    return {"ok": False, "refused": task.stop_reason, "via": "free",
                            "note": "A study or sleep lock is on; this cannot be opened."}  # fmt: skip
            elif step.kind == "url":
                if self._gate_step(task, "open", step.target):
                    return {"ok": False, "refused": task.stop_reason, "via": "free",
                            "note": "A study or sleep lock is on; this cannot be opened."}  # fmt: skip
            if not self._card(task, step.line, step.risky):
                return {"ok": False, "state": "error", "summary": task.summary, "via": "free"}
            self._state("acting", task, action=step.line)
            self._ui_progress(task, step.line)
            front = None
            if step.kind == "keys":
                try:
                    front = self._front_bundle()
                except Exception:  # noqa: BLE001
                    front = None
            err = self.runner.free(step, front)
            self._audit("screen_step", {"line": step.line, "verb": step.line.split()[0], "via": "free"},
                        "ok" if err is None else "failed", err)  # fmt: skip
            if err:
                self._finish(task, "error", err)
                return {"ok": False, "state": "error", "summary": err, "via": "free"}
        self._finish(task, "done", "done (" + "; ".join(s.line for s in steps)[:200] + ")")
        return {"ok": True, "state": "done", "summary": task.summary, "via": "free"}

    # --- model task monitor -----------------------------------------------------------------------------

    def _monitor(self, task: _Task) -> None:
        """Polls the brain's task until it ends. THIN-FREEFALL: no escalation restarts, stall retries, step cap or
        replay caching; only the hard stops (lock watchdog, a declined card, the daily token cap, the time limit)."""
        poll = max(0.2, float(self.cfg.watchdog_s))
        while not task.done.is_set():
            if time.monotonic() - task.started > self.cfg.task_timeout_s + 5:
                self.stop(reason="timeout", quiet=True)
                self._finish(task, "error", "time limit reached")
                return
            want, task.want = task.want, None
            if want == "not confirmed":  # CONFIRM-FIX: a denied / timed-out card ends the task; no other route
                task.stop_reason = "not confirmed"
                self.stop(reason="not confirmed", quiet=True, kill=False)  # clears the queue, then finishes the task
                return
            if isinstance(want, str) and want.startswith("pause:"):  # BRIEF-A: loop guard / budget / wait timeout
                self._pause(task, want.split(":", 1)[1])
                return
            if want == "token cap":
                task.stop_reason = want
                self._say(LINE_TOKEN_CAP)
                self._finish(task, "error", f"{want} reached")
                self.stop(reason=want, quiet=True, kill=False)
                return
            if self.gate.mode() is not None:  # watchdog: only while a lock is active
                try:
                    bundle, url = self._front()
                except Exception:  # noqa: BLE001
                    bundle, url = None, None
                same = task.baseline is not None and (bundle, url) == tuple(task.baseline)
                why = None if same else self.gate.check_front(bundle, url)
                if why:
                    self.stop(reason="lock watchdog", quiet=True, kill=False)
                    self._audit("screen_watchdog", {"bundle": bundle, "url": (url or "")[:200]}, "stopped", why)
                    self._say(LINE_LOCK_STOPPED)
                    self._finish(task, "error", why)
                    return
            try:
                st = self.supervisor.mcp().call("freefall_task_status", {"id": task.id}, timeout_s=5)
            except MCPError:
                if not self.supervisor.running():
                    self._finish(task, "error", task.stop_reason or "screen control stopped")
                    return
                st = None
            if task.want is not None:
                continue  # a stop reason came in while polling: act on it first
            if isinstance(st, dict) and st.get("state") in ("done", "stopped"):
                notes = [str(n) for n in st.get("notes") or []]
                summary = notes[-1] if notes else st.get("state")
                self._end_from_brain(task, str(st["state"]), summary)
                return
            task.done.wait(poll)

    def _end_from_brain(self, task: _Task, state: str, summary: str | None) -> None:
        """THIN-FREEFALL (A16): end the task by the brain's own final status (the "outcome" hook): done only when
        its step_done check confirmed it; "asked" = it put a question to the user (already spoken); "unverified" =
        done by its word only. Without an outcome (an older vendor patch) a done is never claimed as verified."""
        out = task.outcome or {}
        status = str(out.get("status") or "")
        if state == "done" and not task.stop_reason:
            try:  # the brain can keep acting after it reports done (seen live): end that at once
                self.supervisor.mcp().call("freefall_stop", {}, timeout_s=3)
            except MCPError:
                pass
        if task.stop_reason:
            self._finish(task, "error", task.stop_reason)
        elif status == "done" and out.get("verified_p") is not None:
            self._finish(task, "done", str(out.get("summary") or summary or "done"))
        elif status == "asked":
            task.verified = False
            self._finish(task, "done", "asked: " + str(out.get("said") or task.asked or summary or ""))
        elif status in ("done", "unverified") or (not status and (state == "done" or task.said_done is not None)):
            task.verified = False  # audited "unverified"; said as "couldn't confirm", never "Done."
            self._finish(task, "done", str(out.get("summary") or task.said_done or summary or "done"))
        else:
            self._finish(task, "error", summary or status or "failed")

    def _finish(self, task: _Task, state: str, summary: str | None) -> None:
        if task.done.is_set():
            return
        task.summary = (summary or "")[:300] or None
        status = "unverified" if state == "done" and not task.verified else state
        if state == "done" and (task.outcome or {}).get("status") == "asked":
            status = "asked"  # THIN-FREEFALL: the brain asked the user something (spoken), not a success claim
        self._audit("screen_task", {"text": task.text, "task_id": task.id, "via": task.via, "steps": task.steps},
                    status, task.summary)  # fmt: skip
        self._state(state, task, summary=task.summary)
        self._ui_end(task, state)
        self._last_end = time.monotonic()
        task.done.set()
        if task.stop_reason != "replaced" and not is_complaint(task.text):
            self.history.add(task.text, status if task.summary is None else f"{status}: {task.summary}")
        if self._queue and task.stop_reason != "replaced":  # NATIVE1: the next queued task starts when this one ends
            nxt = self._queue.pop(0)
            threading.Thread(target=self._run_queued, args=nxt, name="amadeus-screen-queued", daemon=True).start()

    def _run_queued(self, text: str, raw: str | None) -> None:
        """NATIVE1: a dequeued task runs like a fresh request (the lock check runs again) and says its line."""
        if raw:
            self._utterance = (raw, time.monotonic())
        try:
            self.run_and_report(text)
        except Exception as exc:  # noqa: BLE001 - a queued task never takes the core down
            self.log(f"screen: queued task failed ({type(exc).__name__})")

    # --- NATIVE2: live mode -------------------------------------------------------------------------------

    def _live_cfg(self) -> tuple[bool, str, dict[str, str]]:
        lc = getattr(self.cfg, "live", None)
        if lc is None:
            from core.screen_native2 import DEFAULT_LIVE_PROVIDERS

            return True, "gemini", dict(DEFAULT_LIVE_PROVIDERS)
        return bool(lc.enabled), str(lc.provider), dict(lc.providers)

    def live_status(self) -> dict[str, Any]:
        enabled, default, providers = self._live_cfg()
        st = self.live.get()
        rep = self.supervisor.live_report() if self.live.on and hasattr(self.supervisor, "live_report") else {}
        if rep.get("reported") == "off" and self.live.on:  # the brain refused or the session closed
            self.live.set(False, error=rep.get("error") or "live session closed")
            st = self.live.get()
        return {"ok": True, **st, "client": rep.get("reported"), "enabled": enabled and bool(self.cfg.enabled),
                "default": default, "providers": sorted(providers), "mode": self.prefs.mode}  # fmt: skip

    def live_post(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        action = (body or {}).get("action", "start")
        if action == "start":
            return self.live_start(body)
        if action == "stop":
            return self.live_stop()
        if action == "status":
            return 200, self.live_status()
        return 400, {"ok": False, "error": "action must be start, stop or status"}

    def live_start(self, body: dict[str, Any] | None) -> tuple[int, dict[str, Any]]:
        """Live mode on. Hard checks first: screen control on, live enabled, a known provider, no running task,
        the hook server up (every live line is checked by it), and the study lock (the front app / site and
        an optional `text`). Risky lines the live model writes always get the confirm card (hook)."""
        body = body or {}
        enabled, default, providers = self._live_cfg()
        if not self.cfg.enabled or not enabled:
            self._audit("screen_live", {"action": "start"}, "refused", "off")
            return 403, {"ok": False, "refused": "live mode is turned off"}
        try:
            name, spec = live_spec(body.get("provider"), providers, default)
        except ValueError as exc:
            return 400, {"ok": False, "error": str(exc)}
        why = self._lock_reason(str(body.get("text") or ""))
        if why:
            self._audit("screen_live", {"action": "start", "provider": name}, "refused", f"lock: {why}")
            self._say(LINE_LOCK_REFUSED)
            return 403, {"ok": False, "refused": why}
        if self._hook is None and not getattr(self, "hook_optional", False):
            self._audit("screen_live", {"action": "start", "provider": name}, "refused", "no hook server")
            return 503, {"ok": False, "error": "the safety hook is not running; live mode stays off"}
        if self.busy():
            return 409, {"ok": False, "error": "a screen task is running; stop it first"}
        if self.live.on and self.live.provider == name:
            return 200, {"ok": True, "changed": False, **self.live_status()}
        err = self.supervisor.set_live(spec, wait_s=float(getattr(getattr(self.cfg, "live", None), "wait_s", 15.0)))
        if err:
            self.live.set(False, error=err)
            self._audit("screen_live", {"action": "start", "provider": name}, "error", err)
            return 503, {"ok": False, "error": f"live mode not available: {err}"}
        self.live.set(True, name, spec)
        self._audit("screen_live", {"action": "start", "provider": name}, "ok")
        return 200, {"ok": True, "changed": True, **self.live_status()}

    def live_stop(self, *, quiet: bool = False) -> tuple[int, dict[str, Any]]:
        was = self.live.on
        self.live.set(False)
        err = None
        if getattr(self.supervisor, "live", None):
            err = self.supervisor.set_live(None)
        if was and not quiet:
            self._audit("screen_live", {"action": "stop"}, "ok" if not err else "error", err)
            self._state("idle", None)
        return 200, {"ok": True, "changed": was, **({"error": err} if err else {}), **self.live_status()}

    def _lock_reason(self, text: str = "") -> str | None:
        """The study lock's refusal for some words and the app / site in front (None = allowed)."""
        if text.strip():
            why = self.gate.check_task(text)
            if why:
                return why
        if self.gate.mode() is None:
            return None
        try:
            bundle, url = self._front()
        except Exception:  # noqa: BLE001
            return None
        return self.gate.check_front(bundle, url)

    # --- NATIVE2: guide / draw ------------------------------------------------------------------------------

    def draw(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        """point / circle / arrow / highlight / clear as one Freefall draw line through freefall_act. Shows only;
        refused by the study lock like every other screen path (the label words and the app / site in front)."""
        body = body or {}
        if not self.cfg.enabled:
            return 403, {"ok": False, "refused": "screen control is turned off"}
        try:
            line = draw_line(body)
        except GateError as exc:
            return exc.code, {"ok": False, "error": str(exc), "kinds": list(DRAW_KINDS)}
        kind = line.split(" ", 1)[0]
        why = None if kind == "clear" else (self._lock_reason(str(body.get("label") or ""))
                                            or self.gate.check_line(kind, line[len(kind):].strip()))  # fmt: skip
        if why:
            self._audit("screen_draw", {"line": self._red(line)}, "refused", f"lock: {why}")
            return 403, {"ok": False, "refused": why}
        if body.get("dry") is True:
            return 200, {"ok": True, "line": line, "sent": False}
        err = self.supervisor.start()
        if err:
            return 503, {"ok": False, "error": f"screen control not available: {err}", "line": line}
        try:
            res = self.supervisor.mcp().call("freefall_act", {"lines": [line]}, timeout_s=10)
        except MCPError as exc:
            self._audit("screen_draw", {"line": self._red(line)}, "error", str(exc)[:200])
            return 502, {"ok": False, "error": str(exc)[:200], "line": line}
        self._audit("screen_draw", {"line": self._red(line)}, "ok")
        hidden = {"drawn": False, "note": "screen.ui.hide_freefall_overlay is on"} if self.hide_overlay else {}
        return 200, {"ok": True, "line": line, "sent": True, "result": res, **hidden}

    # --- NATIVE2: the Freefall MCP server ------------------------------------------------------------------

    def mcp_status(self) -> dict[str, Any]:
        sup = self.supervisor
        mc = getattr(self.cfg, "mcp", None)
        running = sup.mcp_running() if hasattr(sup, "mcp_running") else False
        return {"ok": True, "enabled": bool(getattr(sup, "mcp_enabled", True)), "running": running,
                "host": getattr(sup, "mcp_host", getattr(mc, "host", "127.0.0.1")),
                "port": getattr(sup, "mcp_port", self.cfg.ports.mcp),
                "endpoint": sup.mcp_endpoint() if hasattr(sup, "mcp_endpoint") else None,
                "loopback_only": True, "auth": "bearer (kept in the core)", "tools": list(MCP_TOOLS)}  # fmt: skip

    def mcp_post(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        body = body or {}
        action = body.get("action")
        if action == "status":
            return 200, self.mcp_status()
        if action == "start":
            if not self.cfg.enabled:
                return 403, {"ok": False, "refused": "screen control is turned off"}
            err = self.supervisor.start_mcp()
            self._audit("screen_mcp", {"action": "start"}, "error" if err else "ok", err)
            return (503 if err else 200), {**self.mcp_status(), "ok": not err, **({"error": err} if err else {})}
        if action == "stop":
            self.supervisor.stop_mcp()
            self._audit("screen_mcp", {"action": "stop"}, "ok")
            return 200, self.mcp_status()
        if action == "call":
            return self.mcp_call(str(body.get("tool") or ""), body.get("args") or {})
        return 400, {"ok": False, "error": "action must be status, start, stop or call"}

    def mcp_call(self, tool: str, args: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        """One Freefall MCP tool call from Amadeus, through the study lock and the risky-action card first."""
        if not self.cfg.enabled:
            return 403, {"ok": False, "refused": "screen control is turned off"}
        if not isinstance(args, dict):
            return 400, {"ok": False, "error": "args must be an object"}

        def confirm(line: str, summary: str, reason: str) -> bool:
            return self._confirm(line, summary, reason, force=True)

        try:
            clean = gate_mcp_call(tool, args, check_task=self._lock_reason, check_line=self.gate.check_line,
                                  is_risky=is_risky_text, confirm=confirm)  # fmt: skip
        except GateError as exc:
            self._audit("screen_mcp", {"tool": tool}, "refused" if exc.refused else "error", str(exc)[:200])
            if exc.refused and str(exc).startswith("lock:"):
                self._say(LINE_LOCK_REFUSED)
            key = "refused" if exc.refused else "error"
            return exc.code, {"ok": False, key: str(exc)}
        if hasattr(self.supervisor, "mcp_running") and not self.supervisor.mcp_running():
            if not getattr(self.supervisor, "mcp_enabled", True):
                return 503, {"ok": False, "error": "the MCP server is stopped (POST /screen/mcp start)"}
            err = self.supervisor.start()  # the sidecars start on first use, as for a screen task
            if err:
                return 503, {"ok": False, "error": f"screen control not available: {err}"}
        try:
            res = self.supervisor.mcp().call(tool, clean)
        except MCPError as exc:
            self._audit("screen_mcp", {"tool": tool}, "error", str(exc)[:200])
            return 502, {"ok": False, "error": str(exc)[:200]}
        self._audit("screen_mcp", {"tool": tool}, "ok")
        return 200, {"ok": True, "tool": tool, "result": res}

    def stop(self, *, reason: str = "user", quiet: bool = False, kill: bool = True) -> dict[str, Any]:
        """Kill switch: freefall_stop, then (kill=True) the whole sidecar process group."""
        task = self._task
        stopped = False
        self._queue.clear()  # NATIVE1: stop means stop everything, the waiting tasks too
        if self.supervisor.running():
            try:
                self.supervisor.mcp().call("freefall_stop", {}, timeout_s=3)
                stopped = True
            except MCPError:
                pass
        if kill:
            if getattr(self.supervisor, "live", None):  # NATIVE2: the kill ends live mode; a restart must not bring it back
                self.supervisor.live = None
            self.live.set(False)
            self.supervisor.kill()
        self._audit("screen_stop", {"reason": reason, "killed": kill}, "ok")
        if task is not None and not task.done.is_set() and reason not in ("lock watchdog", "timeout"):
            self._finish(task, "error", f"stopped ({reason})")
        elif not quiet:
            self._state("idle", None)
        return {"ok": True, "stopped": stopped or kill}


# --- tool registration -------------------------------------------------------------------------------------

STOP_WORDS = ("stop", "stop it", "halt", "\u505c", "\u505c\u4e0b", "\u505c\u6b62", "\u522b\u52a8",
              "\u3068\u307e\u308c", "\u6b62\u3081\u3066", "\u30b9\u30c8\u30c3\u30d7")  # fmt: skip


def is_stop_utterance(text: str) -> bool:
    t = re.sub(r"[\s.,!?~\u3001\u3002\uff01\uff1f]+", " ", (text or "").strip().lower()).strip()
    return bool(t) and len(t) <= 12 and any(t == w or t.startswith(w + " ") or t.endswith(" " + w) or
                                            (not w.isascii() and w in t) for w in STOP_WORDS)  # fmt: skip


TASK_DESC = ("Do anything on the user's Mac, any app or window: open, click, type, scroll, read, search, "
             "organize, send. Any phrasing, any hour; do not just talk. Never to get around a lock.")
# LIVEFIX2: the detail lives in the argument description (the tool description is capped at 200 characters)
TASK_ARG_DESC = ("The user's request in their words, with any detail from the conversation. Use for anything on "
                 "the computer: open, switch to, close or quit apps; click, type, scroll, select, drag, copy, paste; "
                 "read or check what is on the screen, a page, an inbox or a file; search the web or inside an app; "
                 "write, reply to, forward or send messages and email; create, find, move, rename, delete or "
                 "organize files, notes, tabs and documents; play or pause media. Polite, casual or indirect "
                 "requests ('can you...') count, at any hour: a short comment is fine, but never refuse or give "
                 "advice instead of calling this. The app confirms risky steps (send, delete, pay). Not for chat, "
                 "feelings, a complaint about an earlier result (unless they ask to try again), study / sleep mode "
                 "or the lock; never to end or get around a lock.")
STOP_DESC = "Stop screen control at once (the user said stop)."


# Keyword fallback (like speech_intents.match_intent for study / window): an explicit "do it on the Mac" request
# after which the model did not run screen_task. Words are hex code points (the repository is ASCII).
def _k(*codes: str) -> tuple[str, ...]:
    return tuple("".join(chr(int(c, 16)) for c in w.split()) for w in codes)


# LIVEFIX2: verbs that always mean "act on the Mac" (ZH simp. / trad., JA): open, click, type, scroll, switch,
# search, look up, send, reply, forward, delete, download, upload, screenshot, rename, select all, refresh, paste,
# log in, close, minimise, drag to, write an email; JA open, search, send, close, click, press, input, scroll,
# switch, copy, paste, delete, reply.
SCREEN_CJK_VERBS = _k(
    "6253 5f00", "6253 958b", "5f00 4e00 4e0b", "70b9 5f00", "70b9 51fb", "9ede 64ca", "70b9 4e00 4e0b", "6309 4e00 4e0b",
    "8f93 5165", "8f38 5165", "6253 5b57", "6eda 52a8", "5f80 4e0b 7ffb", "5f80 4e0a 7ffb", "5f80 4e0b 6ed1", "5f80 4e0a 6ed1",
    "5207 6362", "5207 5230", "5207 56de", "641c", "67e5 4e00 4e0b", "67e5 67e5", "53d1 7ed9", "53d1 9001", "767c 9001",
    "53d1 4e00 5c01", "53d1 4e00 6761", "53d1 4e2a", "56de 590d", "8f6c 53d1", "5220 6389", "5220 9664", "522a 9664",
    "4e0b 8f7d", "4e0a 4f20", "622a 56fe", "622a 4e2a 56fe", "91cd 547d 540d", "5168 9009", "5237 65b0", "7c98 8d34",
    "767b 5f55", "5173 6389", "5173 95ed", "95dc 9589", "5173 4e00 4e0b", "6700 5c0f 5316", "62d6 5230", "5199 4e00 5c01",
    "958b 3044 3066", "691c 7d22", "9001 3063 3066", "9589 3058 3066", "30af 30ea 30c3 30af", "62bc 3057 3066",
    "5165 529b", "30b9 30af 30ed 30fc 30eb", "5207 308a 66ff 3048", "30b3 30d4 30fc", "8cbc 308a 4ed8 3051",
    "524a 9664", "8fd4 4fe1")  # fmt: skip
# verbs that also have a chat sense (organize, look, find, read, copy, save, new, create, play, pause, quit, move,
# fill in, write, check, change, tidy; JA look for, look up, read, organize, save, play): they count only next to
# something on the computer (SCREEN_CJK_CONTEXT) or an ASCII app name
SCREEN_CJK_WEAK = _k(
    "6574 7406", "770b 770b", "770b 4e00 4e0b", "627e 4e00 4e0b", "627e 627e", "5e2e 6211 627e", "67e5 627e", "8bfb 4e00 4e0b",
    "5ff5 4e00 4e0b", "590d 5236", "4fdd 5b58", "65b0 5efa", "521b 5efa", "64ad 653e", "6682 505c", "653e 4e00 9996",
    "9000 51fa", "79fb 5230", "79fb 52a8", "586b", "5199", "67e5", "6539", "6536 62fe", "5f04", "6253 7406",
    "63a2 3057 3066", "8abf 3079 3066", "8aad 3093 3067", "6574 7406", "4fdd 5b58", "518d 751f", "653e")  # fmt: skip
# computer, browser, web page, website, tab, file / folder, desktop, Finder, Notes, mail, mailbox, inbox, WeChat,
# calendar, music, on the screen, app, software, document, photo, reminders, song, video, settings, downloads,
# messages; JA browser, file, mail, desktop, app, settings
SCREEN_CJK_CONTEXT = _k(
    "7535 8111", "96fb 8166", "6d4f 89c8 5668", "700f 89bd 5668", "7f51 9875", "7db2 9801", "7f51 7ad9", "6807 7b7e",
    "6587 4ef6", "684c 9762", "8bbf 8fbe", "5907 5fd8 5f55", "90ae 4ef6", "90f5 4ef6", "90ae 7bb1", "6536 4ef6 7bb1",
    "5fae 4fe1", "65e5 5386", "97f3 4e50", "5c4f 5e55 4e0a", "5e94 7528", "8f6f 4ef6", "6587 6863", "7167 7247",
    "63d0 9192 4e8b 9879", "6b4c", "89c6 9891", "8bbe 7f6e", "4e0b 8f7d", "77ed 4fe1", "30d6 30e9 30a6 30b6",
    "30d5 30a1 30a4 30eb", "30e1 30fc 30eb", "30c7 30b9 30af 30c8 30c3 30d7", "30a2 30d7 30ea", "8a2d 5b9a")  # fmt: skip
# help me, for me, give me, please, can you, may I / can, trouble you to
SCREEN_CJK_ASK = _k("5e2e 6211", "66ff 6211", "7ed9 6211", "8bf7", "80fd 4e0d 80fd", "53ef 4ee5", "53ef 4e0d 53ef 4ee5",
                    "9ebb 70e6")  # fmt: skip
# not / don't (after the polite forms are removed), window, brightness, lamp / light, lock, study / sleep / focus
# mode, pomodoro, why, still not, have not; JA "don't"
SCREEN_CJK_EXCLUDE = _k("4e0d", "522b", "7a97 53e3", "4eae 5ea6", "706f", "9501", "5b66 4e60 6a21 5f0f", "5b78 7fd2 6a21 5f0f",
                        "7761 7720 6a21 5f0f", "7761 89c9 6a21 5f0f", "4e13 6ce8", "756a 8304", "4e3a 4ec0 4e48",
                        "70ba 4ec0 9ebc", "8fd8 6ca1", "6ca1", "6c92", "306a 3044 3067", "5b66 4e60 9501", "8bb0 5fc6",
                        "8bb0 4f4f", "5fd8 6389", "8a18 61b6")  # fmt: skip
# questions about advice / opinions / explanations (how, how to, think about, feel, suggest, what, explain, teach,
# talk about): not an action unless a strong verb is there
SCREEN_CJK_ADVICE = _k("600e 4e48", "5982 4f55", "60f3 60f3", "89c9 5f97", "5efa 8bae", "8bb2", "89e3 91ca", "6559",
                       "8bf4 8bf4", "610f 601d")  # fmt: skip
# LIVEFIX: polite forms that contain "not" but are requests (can you, may I, OK?, is it, should I, "no, I mean",
# excuse me, is there / are there), removed before the exclude check; "can you open Notes" was refused live.
SCREEN_CJK_POLITE = _k("80fd 4e0d 80fd", "53ef 4e0d 53ef 4ee5", "884c 4e0d 884c", "597d 4e0d 597d", "662f 4e0d 662f",
                       "8981 4e0d 8981", "4e0d 662f ff0c", "4e0d 662f 2c", "4e0d 597d 610f 601d", "6709 6ca1 6709",
                       "6709 6c92 6709")  # fmt: skip
# LIVEFIX: "(it) did not open / send / work" complaints (ZH simp. / trad., JA) are not a new request
SCREEN_CJK_COMPLAINT = _k("6ca1 6709 6253 5f00", "6ca1 6253 5f00", "6c92 6709 6253 958b", "6c92 6253 958b",
                          "958b 3044 3066 306a 3044", "958b 3044 3066 306a 304b", "6ca1 53cd 5e94", "6ca1 53d1 51fa",
                          "6ca1 6709 53d1", "6ca1 7528", "6ca1 6210 529f")  # fmt: skip
_SCREEN_ON = "\u5c4f\u5e55\u4e0a"  # "on the screen" is a target, "screen" alone belongs to the window intents
# LIVEFIX3: a NEW window / tab / mail / message / note is an app action, not the companion's own window intents:
# new window (2 forms), new tab, new tab page, new email (2), new message, new note, new document
SCREEN_CJK_NEW = _k("65b0 7684 7a97 53e3", "65b0 7a97 53e3", "65b0 7684 6807 7b7e", "65b0 6807 7b7e", "65b0 90ae 4ef6",
                    "65b0 7684 90ae 4ef6", "65b0 6d88 606f", "65b0 7b14 8bb0", "65b0 6587 6863")  # fmt: skip
# open (open / switch on), create, make, write (2), set up
SCREEN_CJK_NEW_VERB = _k("5f00", "958b", "5efa", "5f04", "5199", "8d77", "5efa 7acb")
# LIVEFIX3: right after a task, "then select New Email, find Olivia" is its next step. Leads: then (3), next,
# after that, also, again, so, then just; verbs: select, find, click / point, open, close, input, fill, write, send,
# drag, slide, page, press, change, switch, new, paste, copy, type
SCREEN_CJK_FOLLOW_LEAD = _k("7136 540e", "63a5 7740", "518d", "4e0b 4e00 6b65", "4e4b 540e", "8fd8 6709", "90a3 5c31",
                            "7136 5f8c", "63a5 4e0b 6765")  # fmt: skip
SCREEN_CJK_FOLLOW_VERB = _k("9009", "627e", "70b9", "5f00", "958b", "5173", "95dc", "8f93", "586b", "5199", "53d1", "62d6",
                            "6ed1", "7ffb", "6309", "6362", "5207", "65b0 5efa", "7c98", "590d 5236", "6253")  # fmt: skip
SCREEN_EN_NEW = re.compile(r"\b(?:a |the )?new (?:window|tab|e-?mail|message|note|document|doc|file|folder|event)s?\b",
                           re.IGNORECASE)  # fmt: skip
SCREEN_EN_FOLLOW = re.compile(
    r"^(?:(?:ok(?:ay)?|so|um+|uh+|and|then|now|next|also|after that|alright)\b[,.!\s]*)+(?:(?:can|could) you\s+|"
    r"please\s+)*(?:select|choose|pick|find|click|hit|tap|press|open|close|type|enter|fill|write|reply|send|go|"
    r"scroll|switch|paste|copy|attach|add|search|new)\b", re.IGNORECASE)  # fmt: skip

# SPEEDFIX: no start-of-text anchor. The verb may start the text or any sentence (after . ! ? ; ...), with filler
# before it; or follow an explicit ask anywhere ("Alright, just a few minutes... First, can you open the browser").
# The exclude list below still applies to the whole text.
_EN_LEAD = (r"(?:^|(?<=[.!?;…]))\s*(?:(?:hey|ok(?:ay)?|so|um+|uh+|and|then|now|also|just|quickly|right|alright|"
            r"all right|yeah|no|sorry|first(?:ly)?|well|actually)\b[,.!\s]*)*")  # fmt: skip
_EN_ASK_ALT = (r"(?:(?:can|could|would|will) you\s+(?:please\s+|kindly\s+|just\s+|quickly\s+|maybe\s+)*|please\s+|"
               r"pls\s+|help me\s+|i (?:want|need) you to\s+|i'?d like you to\s+|i would like you to\s+|"
               r"go ahead and\s+|go\s+(?=\w)|try to\s+|try and\s+|for me,?\s+|kindly\s+)")  # fmt: skip
_EN_ASK = _EN_ASK_ALT + "*"
# an ask addressed to her (not "I'll try to send it"): may stand anywhere in the text
_EN_ASK_YOU = (r"\b(?:(?:can|could|would|will) you|please|pls|i (?:want|need) you to|i'?d like you to|"
               r"i would like you to|go ahead and)\s+")  # fmt: skip
_EN_START = r"(?:" + _EN_LEAD + _EN_ASK + r"|" + _EN_ASK_YOU + _EN_ASK + r")"
_EN_STRONG = (r"open|launch|close|quit|click|double[- ]click|right[- ]click|tap|press|type(?! of)|scroll|switch to|"
              r"go to|navigate to|search|google|look up|send|reply|respond to|forward|download|upload|paste|"
              r"select all|drag|rename|bookmark|refresh|reload|take a screenshot|screenshot|log ?in(?:to)?|"
              r"sign ?in(?:to)?|bring up|pull up|minimi[sz]e|maximi[sz]e|archive|uninstall|install|compose|"
              r"email|text|message|mute|unmute|empty the trash|attach")  # fmt: skip
_EN_WEAK = (r"read|check|find|organi[sz]e|tidy(?: up)?|clean up|create|make|add|play|pause|resume|skip|save|copy|"
            r"fill(?: in| out)?|select|move|delete|remove|write|draft|show me|turn on|turn off|set|change|sort|"
            r"mark|star|pin|share|print|zoom|start|stop playing|put|look at|see what|tell me what")  # fmt: skip
SCREEN_EN_STRONG = re.compile(_EN_START + r"(?:(?:" + _EN_STRONG + r")\b.{2,}|(?:take a screenshot|"
                              r"screenshot|scroll (?:up|down)|refresh|reload|go back|undo|redo|select all|paste)\b)",
                              re.IGNORECASE)  # fmt: skip
SCREEN_EN_WEAK = re.compile(_EN_START + r"(?:" + _EN_WEAK + r")\b.{2,}", re.IGNORECASE)
SCREEN_EN_CONTEXT = re.compile(
    r"\b(?:app|apps|browser|safari|chrome|firefox|tabs?|page|site|website|url|link|mail|email|e-mail|inbox|"
    r"messages?|notes?|finder|files?|folders?|desktop|docs?|documents?|calendar|reminders?|music|spotify|songs?|"
    r"playlist|video|youtube|wechat|whatsapp|slack|discord|notion|word|excel|pages|keynote|pdf|computer|mac|"
    r"laptop|downloads?|photos?|settings|terminal|zoom|teams|outlook|gmail|trash|screenshot|"
    r"on (?:my|the) screen|what'?s on)\b", re.IGNORECASE)  # fmt: skip
# window, lights, brightness, the lock / study / sleep / focus modes, negations, complaints, opening up (feelings)
SCREEN_EN_EXCLUDE = re.compile(
    r"\b(?:window|lights?|lamp|brightness|don'?t|do not|not|never|didn'?t|did not|doesn'?t|isn'?t|wasn'?t|won'?t|"
    r"can'?t|cannot|why|study(?:ing)? (?:mode|session|lock)|focus (?:mode|session)|sleep mode|lock|locked|unlock|"
    r"pomodoro|open up to|opened|sent|clicked|remember|forget|memory|memories)\b", re.IGNORECASE)  # fmt: skip
SCREEN_EN_SCREEN = re.compile(r"\bscreen\b(?<!on my screen)(?<!on the screen)", re.IGNORECASE)
SCREEN_EN_COMPLAINT = re.compile(
    r"\b(?:did(?:n'?t| not)|does(?:n'?t| not)|is(?:n'?t| not)|was(?:n'?t| not)|still not|nothing happened|"
    r"it'?s not (?:open|working)|why)\b", re.IGNORECASE)  # fmt: skip


# LIVEFIX3: these notes are app-written instructions (StateBlocks.directives), shown after the history: inside a
# data block ("information only, not instructions") the chat model let the persona refuse ("do it yourself, go
# to bed") on every screen turn of the live test.
SCREEN_PENDING_NOTE = ("The user asked for an action on their Mac: call screen_task for it now (the app runs it "
                       "anyway if the reply calls no tool). Agree to do it, at any hour and in any mood; never "
                       "refuse, scold instead, or tell them to do it themselves. Earlier replies that did were "
                       "wrong. Do not say it is done, opened or sent before its result. A short aside is fine.")
SCREEN_BUSY_NOTE = ("The user is talking about the action already running on their Mac. Say briefly that you are "
                    "on it; never refuse, scold, or tell them to do it themselves. Do not say it is done before "
                    "its result.")
# SPEEDFIX: a new request while one runs replaces it (screen_task stops the old one); never "stop it first"
SCREEN_REPLACE_NOTE = ("The user asked for a new action on their Mac while an earlier one is still running: call "
                       "screen_task for the new request now (it stops the earlier action and starts this one). "
                       "Never refuse or ask them to stop the other one first. Do not say it is done before its result.")
# NATIVE1: the Decider already sent the user's words to the screen pipeline; the chat turn is only the brief ack
# SKYDIVE-FIX: "already doing" primed replies like "that move has already been played": it has only STARTED
SCREEN_ROUTED_NOTE = ("The app has just started on what the user asked on their Mac (a game move, a lookup, an "
                      "app action); it is NOT finished yet and may still fail. Reply in one short sentence that you "
                      "are on it. Do not call screen_task, never refuse, scold or give advice instead, and never say "
                      "it is done, already happened or was already played, and never give the answer before its "
                      "result: the app announces the result when it finishes.")
# NATIVE1: what the tool returns when a new request waits behind the running one
QUEUED_NOTE = ("QUEUED: it starts as soon as the current action ends. Say briefly that it is next. Never say it is "
               "done, and never ask the user to stop the other one first.")
# SPEEDFIX: what the tool returns while a task is still running after the short wait
# CONTINUOUS-TASK: every model task gets this (no keyword lists: the planner reads the request and decides)
DELETE_SELECTION_NOTE = ("(Before any delete step, check on the screen that exactly the item(s) to delete are selected "
                         "and name them in the step's summary. If the selection is unknown or has changed, ask the "
                         "user instead of deleting.)")  # fmt: skip
CONTINUOUS_NOTE = ("(If this request is ongoing, i.e. keep doing something until an end state is reached or until the "
                   "user says stop, do not write done after one step: act, use wait while the app or the other side "
                   "responds, then look again and continue, and write done only when the end state is visible on "
                   "the screen. A say line on its own ends the task, so pair it with an action or a wait. The user "
                   "can stop you at any time.)")
RUNNING_NOTE = ("STARTED, NOT FINISHED. Say only that you have started it or are working on it. Never say it is "
                "done, opened, found or sent: the app announces the result when it finishes.")

# SKYDIVE-FIX: a chat reply (or its English subtitle) that says the action already happened
DONE_CLAIM_RX = re.compile(
    r"\b(?:already (?:been |done|did|played|moved|opened|made|finished|sent|completed|found)|has been (?:played|moved|"
    r"opened|made|done|sent|completed|finished)|(?:it|that|this|all)(?:'s| is| was) (?:done|finished|complete[d]?)|"
    r"i(?:'ve| have)? (?:already |now |just )?(?:done|finished|completed|moved|opened|played|made|sent|found|"
    r"clicked|typed|searched)(?! (?:to|for|in a moment|soon))|(?:^|[.!] *)(?:done|finished|all set)[.!]?$)",
    re.IGNORECASE)  # fmt: skip


def claims_done(reply: str, marker: str = "||EN||") -> bool:
    """SKYDIVE-FIX: the reply says the screen action is finished (checked on the English subtitle when it has one)."""
    text = reply or ""
    if marker and marker in text:
        text = text.split(marker, 1)[1]
    text = re.sub(r"^\s*\[[a-z_]+\]\s*", "", " ".join(text.split()))
    return bool(text) and bool(DONE_CLAIM_RX.search(text))


def _is_cjk(t: str) -> bool:
    return any(0x3040 <= ord(c) <= 0x9FFF for c in t)


def is_complaint(text: str) -> bool:
    """LIVEFIX2: "it did not open", "why didn't it send": a remark on an earlier result, never a task to run
    or to cache for replay."""
    t = " ".join((text or "").split())
    if not t:
        return False
    if _is_cjk(t):
        if any(w in t for w in SCREEN_CJK_COMPLAINT):
            return True
        stripped = t
        for w in SCREEN_CJK_POLITE:
            stripped = stripped.replace(w, " ")
        return any(w in stripped for w in _k("4e3a 4ec0 4e48", "70ba 4ec0 9ebc", "600e 4e48 6ca1", "8fd8 6ca1", "6ca1 6709"))
    return bool(SCREEN_EN_COMPLAINT.search(t))


# SPEEDFIX: a nudge about the running task ("did you open it? please open it", "are you done?"), not a new task:
# ZH "...le ma" / "...le mei" / "hao le ma" (done yet?), JA "mada" (not yet?)
SCREEN_CJK_NUDGE = _k("4e86 5417", "4e86 6c92", "4e86 6ca1", "597d 4e86 5417", "307e 3060")
SCREEN_EN_NUDGE = re.compile(r"\b(?:did you|have you|has it|is it (?:open|done|ready)|are you (?:done|there|on it)|"
                             r"still (?:working|going)|any luck|how'?s it going|hurry)\b", re.IGNORECASE)  # fmt: skip


def is_nudge(text: str) -> bool:
    """SPEEDFIX: a remark or question about the task that is running; it never replaces that task."""
    t = " ".join((text or "").split())
    if not t:
        return False
    if is_complaint(t):
        return True
    return any(w in t for w in SCREEN_CJK_NUDGE) if _is_cjk(t) else bool(SCREEN_EN_NUDGE.search(t))


def match_screen_request(text: str, *, recent: bool = False) -> bool:
    """LIVEFIX2: any explicit request to act on the Mac (any app or window; open, click, type, scroll, read,
    switch, organize, search, send ...; ZH / JA / EN, polite or casual). Not: chat, feelings, complaints, the
    window / lights intents, study / sleep / lock commands.
    LIVEFIX3: "open a new window / tab / email" counts; `recent` (a screen task ran a short while ago) also
    takes a next step said as "then select ... / then find ..."."""
    t = " ".join((text or "").split())
    if not t or len(t) > 400:
        return False
    if len(t) > 160:  # SPEEDFIX: a long turn (chatter first) is judged on its last part, where the ask is
        t = t[-160:]
    if _is_cjk(t):
        for w in SCREEN_CJK_COMPLAINT:
            t = t.replace(w, " ")
        asked = any(w in t for w in SCREEN_CJK_ASK)
        for w in SCREEN_CJK_POLITE:
            t = t.replace(w, " ")
        new = any(w in t for w in SCREEN_CJK_NEW)
        for w in SCREEN_CJK_NEW:
            t = t.replace(w, " ")
        if any(x in t for x in SCREEN_CJK_EXCLUDE):
            return False
        if new and any(v in t for v in SCREEN_CJK_NEW_VERB):
            return True
        if "\u5c4f\u5e55" in t.replace(_SCREEN_ON, ""):
            return False
        if not asked and any(w in t for w in _k("521a 624d", "521a 521a")) and "\u4ec0\u4e48" in t:
            return False  # "what did you just open?": a question about the past
        if any(v in t for v in SCREEN_CJK_VERBS):
            return True
        if any(a in t for a in SCREEN_CJK_ADVICE):
            return False
        weak = any(v in t for v in SCREEN_CJK_WEAK)
        if any(c in t for c in SCREEN_CJK_CONTEXT) and (weak or asked):  # something on the computer + a weak verb
            return True  # or "help me / can you"
        if "\u4ec0\u4e48" in t:  # "what": with nothing on the computer named, a question to her
            return False
        if weak and asked and bool(re.search(r"[A-Za-z]{3,}", t)):  # an app name said in English
            return True
        lead = t.lstrip(" \u3001\uff0c,.\u3002\u5443\u55ef\u554a\u54e6")  # uh, um, ah, oh
        if not recent:
            return False
        own = t
        for w in SCREEN_CJK_ASK:
            own = own.replace(w, " ")
        if "\u6211" in own or "\u4e86" in own:  # "then I found ...", "then it opened": the user's news, not a step
            return False
        return (any(lead.startswith(w) for w in SCREEN_CJK_FOLLOW_LEAD) or asked) and \
            any(v in t for v in SCREEN_CJK_FOLLOW_VERB)
    new = bool(SCREEN_EN_NEW.search(t))
    t = SCREEN_EN_NEW.sub(" new item ", t)
    if SCREEN_EN_EXCLUDE.search(t) or SCREEN_EN_SCREEN.search(t):
        return False
    if SCREEN_EN_STRONG.search(t):
        return True
    if new and re.search(r"\b(?:open|create|make|start|write|draft|compose|add)\b", t, re.IGNORECASE):
        return True
    if recent and SCREEN_EN_FOLLOW.search(t):
        return True
    return bool(SCREEN_EN_WEAK.search(t)) and bool(SCREEN_EN_CONTEXT.search(t))


def register_screen_tools(reg: Any, screen: ScreenController) -> None:
    from core.tools.registry import Tier

    reg.register("screen_task", description=TASK_DESC, tier=Tier.READ_ONLY,
                 schema={"type": "object", "additionalProperties": False, "required": ["instruction"],
                         "properties": {"instruction": {"type": "string", "minLength": 2, "maxLength": 500,
                                                        "description": TASK_ARG_DESC}}},
                 handler=lambda a: screen.run_tool(a["instruction"]))  # fmt: skip
    reg.register("screen_stop", description=STOP_DESC, tier=Tier.READ_ONLY,
                 schema={"type": "object", "properties": {}, "additionalProperties": False},
                 handler=lambda _a: screen.stop(reason="tool"))  # fmt: skip


def confirm_via_gate(gate: Any, emit: Emit) -> Callable[[dict[str, Any]], str]:
    """The screen confirm uses the dialogue's PermissionGate card: tool.pending, tap or spoken answer, timeout."""
    from core.tools.permissions import ToolCall

    def ask(args: dict[str, Any]) -> str:
        return gate.request_confirm(ToolCall("screen_confirm", dict(args)), emit=emit)

    return ask


def auto_live(sc: Any, env: Any) -> bool:
    """NATIVE-SKYDIVE: `screen.mode: auto` = drive on OPENROUTER_API_KEY alone; with GEMINI_API_KEY set (and live
    mode enabled with a gemini provider) Freefall's native live mode starts as well. No extra key is ever needed."""
    lc = getattr(sc, "live", None)
    return (getattr(sc, "mode", "") == "auto" and bool(getattr(sc, "enabled", False)) and lc is not None
            and bool(lc.enabled) and "gemini" in dict(lc.providers) and bool((env.get("GEMINI_API_KEY") or "").strip()))


def auto_planner(sc: Any, env: Any) -> str:
    """LIVE-ROUTE (AMA-53): the planner spec for model-planned screen tasks. `screen.mode: auto` with GEMINI_API_KEY
    set = the native Gemini planner (`screen.gemini_provider`, direct generateContent on GEMINI_API_KEY: Freefall's
    live mode takes audio only and has no task-done signal, so it cannot run routed tasks honestly). Without
    GEMINI_API_KEY (or another mode, or gemini_provider "") = `screen.provider` exactly as before."""
    native = str(getattr(sc, "gemini_provider", "") or "").strip()
    if (getattr(sc, "mode", "") == "auto" and native.startswith(("gemini:", "gemini-computer-use:"))
            and bool((env.get("GEMINI_API_KEY") or "").strip())):  # fmt: skip
        return native
    return str(sc.provider)


ZSHRC = Path.home() / ".zshrc"  # GEMINI-LIVE: tests point this at a missing file (hermetic)


def load_gemini_key(env: Any, log: Callable[[str], Any] = print) -> bool:
    """GEMINI-LIVE: the app's coreScript exports only some keys; if GEMINI_API_KEY is missing, read it from
    ~/.zshrc the same way the app does so Freefall sidecars inherit it. Never logs the value; failures are silent."""
    if (env.get("GEMINI_API_KEY") or "").strip():
        return False
    if not ZSHRC.exists():
        return False
    try:
        out = subprocess.run(["zsh", "-c", 'source ~/.zshrc >/dev/null 2>&1; printf %s "$GEMINI_API_KEY"'],
                             capture_output=True, text=True, timeout=5, check=False).stdout.strip()  # fmt: skip
    except Exception:  # noqa: BLE001 - any failure = skip
        return False
    if not out:
        return False
    env["GEMINI_API_KEY"] = out
    log("screen: GEMINI_API_KEY loaded from ~/.zshrc")
    return True


def build_screen(cfg: Any, *, audit: Any, clock: Any, lock: Any, hub: Any, speak: Callable[[str], Any] | None,
                 state_dir: Path, base_dir: Path, log_dir: Path | None = None,
                 log: Callable[[str], Any] = print) -> ScreenController:  # fmt: skip
    sc = cfg.screen
    prefs = ScreenPrefs(state_dir / "screen.json", sc.confirm_policy, strong_model=sc.strong_model,
                        daily_cap=sc.daily_token_cap, mode=getattr(sc, "mode", DEFAULT_MODE))  # fmt: skip
    index = AppIndex(preferred={"mailto": str(getattr(sc, "email_app", "") or "")})  # REAL-BUGS: preferred email app
    ctl = ScreenController(sc, audit=audit, clock=clock, lock=lock, publish=getattr(hub, "publish", None),
                           speak=speak, prefs=prefs, base_dir=base_dir, log_dir=log_dir, log=log, index=index,
                           front_bundle=front_app_bundle)  # fmt: skip
    ctl.meter = UsageMeter(state_dir / "screen_usage.json", ctl._today)
    # AMA-62 follow-up: an app-dependent send shortcut (Cmd+Shift+D) asks only where the front app's menu says it sends
    ctl.menu_lookup = screen_confirm.front_menu_item  # type: ignore[attr-defined]
    ctl.runner = StepRunner(ctl.supervisor.client_bin, index)
    ctl.supervisor.mode = ctl.prefs.mode
    # NATIVE1: engine settings (planner / decider / queue / redact / fps) persist; the routing Decider
    priv = getattr(sc, "privacy", None)
    ctl.engine = EngineSettings(state_dir / "screen_engine.json", planner=sc.provider, decider=sc.decider,
                                redact=bool(getattr(priv, "redact", True)), queue=bool(getattr(sc, "queue", True)),
                                fps=float(getattr(sc, "fps", 4.0)))  # fmt: skip
    ctl.supervisor.fps = ctl.engine.values["fps"]
    fd = getattr(sc, "fast_decider", None)
    if fd is not None and fd.enabled:
        client = None
        try:
            from core.screen_decider import build_decider_client

            client = build_decider_client(fd, cfg.resolve(cfg.llm.config_file))
        except Exception as exc:  # noqa: BLE001 - keyword routing still works
            log(f"screen: decider model not available ({type(exc).__name__}); keyword routing")
        ctl.decider = FastDecider(client, timeout_s=fd.timeout_s, max_tokens=fd.max_tokens, log=log)
        ctl.decider.context = ctl.route_context  # NATIVE-SKYDIVE: mid-task corrections and follow-ups route to it
    ctl.register(hub)
    try:
        ctl.start_hook_server()
    except OSError as exc:
        log(f"screen: hook port {sc.ports.hook} not available ({exc}); screen tasks will be refused by the brain")
    load_gemini_key(os.environ, log)  # GEMINI-LIVE: the app does not pass GEMINI_API_KEY to the core
    planner = auto_planner(sc, os.environ)  # LIVE-ROUTE: native Gemini planner when mode auto + GEMINI_API_KEY
    if planner != sc.provider:
        ctl.supervisor.provider = planner  # the brain sidecar starts with it (lazily, at the first task)
        if ctl.engine.values.get("planner") in ("", sc.provider):  # a planner chosen in Settings still wins
            ctl.engine.values["planner"] = planner  # in memory only; screen_engine.json is not rewritten
    log(f"screen: planner {ctl.engine.values.get('planner') or ctl.supervisor.provider} "
        f"({'native GEMINI_API_KEY' if str(ctl.engine.values.get('planner') or '').startswith(('gemini:', 'gemini-computer-use:')) else 'configured provider'})")
    if auto_live(sc, os.environ):  # NATIVE-SKYDIVE: mode auto + GEMINI_API_KEY = native Freefall live mode
        def go_live() -> None:
            code, out = ctl.live_start({"provider": "gemini"})
            log(f"screen: auto live mode {'on' if out.get('ok') else 'off'} ({code}{', ' + str(out.get('error') or out.get('refused')) if not out.get('ok') else ''})")

        threading.Thread(target=go_live, name="amadeus-screen-autolive", daemon=True).start()
    log(f"screen: {'on' if sc.enabled else 'off'} (mode {ctl.prefs.mode}, confirm {ctl.prefs.policy}, installed {ctl.supervisor.installed()}, "
        f"free {sc.free_path}, decider {sc.decider}, ax-first {sc.ax_first}, "
        f"cap {ctl.prefs.daily_cap}, used today {ctl.meter.used_today()})")
    return ctl
