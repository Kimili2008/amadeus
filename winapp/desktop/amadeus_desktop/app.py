"""Windows 11 desktop shell for Amadeus (WebView2 + tray + SSE + Win32 overlay + WinLock bridge)."""

from __future__ import annotations

import ctypes
import functools
import http.server
import json
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import yaml

from amadeus_desktop.calendar_sync import sync_calendar_snapshot
from amadeus_desktop.config import (
    SettingsStore,
    read_core_timezone,
    read_version,
    resolve_blocklist_path,
    resolve_calendar_snapshot_path,
    resolve_desktop_data_dir,
    resolve_logs_dir,
    resolve_root,
    resolve_ui_dir,
    write_core_timezone,
)
from amadeus_desktop.diagnostics import export_diagnostics
from amadeus_desktop.float_window import FloatWindow
from amadeus_desktop.hub_client import HubClient
from amadeus_desktop.lock_client import LockDaemonClient
from amadeus_desktop.overlay import DimOverlay, bring_hwnd_to_front, set_hwnd_click_through, set_hwnd_on_top
from amadeus_desktop.supervisor import ServiceSupervisor


class StaticUIServer:
    """Serves the local UI directory on loopback so WebView2 loads HTML/CSS/fonts without file:// CORS errors."""

    def __init__(self, ui_dir: Path) -> None:
        self.ui_dir = ui_dir
        handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(ui_dir))

        class QuietHandler(http.server.SimpleHTTPRequestHandler):
            def __init__(self, *args: Any, **kwargs: Any) -> None:
                super().__init__(*args, directory=str(ui_dir), **kwargs)

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                pass

        self._handler = QuietHandler
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.port: int = 0

    def start(self) -> int:
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler)
        self.port = int(self._server.server_address[1])
        self._thread = threading.Thread(target=self._server.serve_forever, name="amadeus-ui-http", daemon=True)
        self._thread.start()
        return self.port

    def url(self, page: str) -> str:
        return f"http://127.0.0.1:{self.port}/{page}?host=win11"

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None


def _olv_url() -> str:
    """OLV sends no Cache-Control; a new query makes WebView2 fetch the current index.html."""
    return f"http://127.0.0.1:12393/?v={int(time.time())}"


def _system_tz_name() -> str:
    try:
        from tzlocal import get_localzone_name

        return get_localzone_name() or "UTC"
    except Exception:  # noqa: BLE001
        return "UTC"


def _load_study_categories(root: Path) -> list[str]:
    p = resolve_blocklist_path(root)
    try:
        data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
        cats = (data.get("modes") or {}).get("study") or []
        if isinstance(cats, list):
            return [str(c) for c in cats]
    except (OSError, yaml.YAMLError):
        pass
    return ["social", "video", "games", "shopping", "news"]


class DesktopController:
    """State machine and command router for the Win11 desktop shell (GUI-independent)."""

    def __init__(
        self,
        root: Path,
        *,
        settings: SettingsStore | None = None,
        supervisor: ServiceSupervisor | None = None,
        hub: HubClient | None = None,
        overlay: DimOverlay | None = None,
        lock_client: LockDaemonClient | None = None,
        on_ui_event: Callable[[str, dict[str, Any]], Any] | None = None,
    ) -> None:
        self.root = root
        self.settings = settings or SettingsStore.load(resolve_desktop_data_dir(root) / "settings.json")
        self.supervisor = supervisor or ServiceSupervisor(root)
        self.overlay = overlay or DimOverlay()
        self.lock_client = lock_client or LockDaemonClient(root)
        self.hub = hub or HubClient(
            on_state=self._on_hub_state,
            on_action=self.handle_hub_action,
        )
        self.on_ui_event = on_ui_event
        self._lock = threading.Lock()
        self._countdown_token = 0
        self.floating = False  # the phone is out on the desktop (set by DesktopApp)

        self.call_state: dict[str, Any] = {
            "phase": "idle",
            "caller": "Kurisu",
            "callerFull": "Makise Kurisu",
            "startedAt": 0,
            "ringSeconds": int(self.settings.data["calls"].get("ringSeconds", 37)),
            "missedAt": "",
            "silenced": False,
            "cooldownMin": int(self.settings.data["calls"].get("cooldownMin", 10)),
            "reason": "hidden",
            "callId": None,
        }
        self.lock_card_state: dict[str, Any] = {
            "phase": "idle",
            "countdown": 0,
            "endsAt": "",
            "remaining": "",
            "error": "",
            "categories": _load_study_categories(root),
        }
        self._lock_status_cache: dict[str, Any] | None = None
        self._last_ring: str = ""
        self._calendar_today: list[dict[str, Any]] = []

    def _emit_ui(self, event: str, payload: dict[str, Any] | None = None) -> Any:
        if self.on_ui_event is not None:
            return self.on_ui_event(event, payload or {})
        return None

    def _on_hub_state(self, snapshot: dict[str, Any]) -> None:
        ov = snapshot.get("overlay") or {}
        if ov.get("crt"):
            self.overlay.crt_off()
        elif float(ov.get("level") or 0) > 0:
            self.overlay.dim(float(ov["level"]))
        else:
            self.overlay.clear()
        ringing = snapshot.get("ringing")
        if ringing:
            self.handle_hub_action({"type": "phone_ring", **ringing})

    def handle_hub_action(self, action: dict[str, Any]) -> None:
        kind = action.get("type")
        if kind == "dim":
            lvl = float(action.get("level", 0.0))
            self.settings.data["dim"] = {"on": lvl > 0, "level": int(round(lvl * 100))}
            self.overlay.dim(lvl)
            self._emit_ui("state_changed", {})
        elif kind == "crt_off":
            self.settings.data["dim"] = {"on": True, "level": 92}
            self.overlay.crt_off()
            self._emit_ui("state_changed", {})
        elif kind == "clear_overlay":
            self.settings.data["dim"] = {"on": False, "level": 0}
            self.overlay.clear()
            self._emit_ui("state_changed", {})
        elif kind == "window_self":
            op = action.get("op")
            if op == "shrink":
                self.settings.data["miniMode"] = True
                self._emit_ui("set_mini", {"mini": True})
            elif op == "reset":
                self.settings.data["miniMode"] = False
                self._emit_ui("set_mini", {"mini": False})
            elif op == "dismiss":
                self.settings.data["visible"] = False
                self._emit_ui("set_visible", {"visible": False})
            self._emit_ui("state_changed", {})
        elif kind == "phone_ring":
            now_hhmm = datetime.now().strftime("%H:%M")
            self._last_ring = now_hhmm
            with self._lock:
                self.call_state.update(
                    {
                        "phase": "ringing",
                        "startedAt": int(time.time() * 1000),
                        "ringSeconds": int(action.get("timeout_s") or self.settings.data["calls"].get("ringSeconds", 37)),
                        "silenced": False,
                        "reason": str(action.get("reason") or "hidden"),
                        "callId": action.get("call_id"),
                    }
                )
            self._emit_ui("show_call", {"call": dict(self.call_state)})
            self._emit_ui("state_changed", {})
        elif kind == "phone_missed":
            with self._lock:
                self.call_state["phase"] = "missed"
                self.call_state["missedAt"] = datetime.now().strftime("%H:%M")
            self._emit_ui("state_changed", {})
        elif kind == "phone_end":
            with self._lock:
                self.call_state["phase"] = "idle"
            self._emit_ui("hide_call", {})
            self._emit_ui("state_changed", {})
        elif kind == "lock_card":
            show_mode = action.get("show")
            with self._lock:
                if show_mode == "locked" and self._lock_status_cache and self._lock_status_cache.get("locked"):
                    lock = self._lock_status_cache.get("lock") or {}
                    self.lock_card_state["phase"] = "locked"
                    self.lock_card_state["endsAt"] = self._format_hhmm(lock.get("end"))
                else:
                    self.lock_card_state["phase"] = "card"
                    self.lock_card_state["error"] = ""
                    self.lock_card_state["endsAt"] = (datetime.now() + timedelta(hours=2)).strftime("%H:%M")
            self._emit_ui("show_lock_card", {})
            self._emit_ui("state_changed", {})
        elif kind == "lock_voice_confirm":
            self._start_lock_countdown(ends_at=str(action.get("ends_at") or ""), via="voice")
        elif kind == "lock_voice_cancel":
            with self._lock:
                self._countdown_token += 1
                self.lock_card_state["phase"] = "idle"
            self._emit_ui("hide_lock_card", {})
            self._emit_ui("state_changed", {})
        elif kind == "lock_ended":
            with self._lock:
                self.lock_card_state["phase"] = "idle"
            self.settings.data["miniMode"] = False
            self._emit_ui("set_mini", {"mini": False})
            self._emit_ui("hide_lock_card", {})
            self._emit_ui("state_changed", {})

    @staticmethod
    def _format_hhmm(iso_text: str | None) -> str:
        if not iso_text:
            return "--:--"
        try:
            dt = datetime.fromisoformat(iso_text.replace("Z", "+00:00"))
            return dt.astimezone().strftime("%H:%M")
        except ValueError:
            return "--:--"

    def _start_lock_countdown(self, *, ends_at: str = "", via: str = "card") -> None:
        with self._lock:
            self._countdown_token += 1
            tok = self._countdown_token
            self.lock_card_state["phase"] = "countdown"
            self.lock_card_state["countdown"] = 5
            self.lock_card_state["error"] = ""
            if ends_at:
                self.lock_card_state["endsAt"] = ends_at
            else:
                self.lock_card_state["endsAt"] = (datetime.now() + timedelta(hours=2, seconds=5)).strftime("%H:%M")
        self._emit_ui("state_changed", {})

        def worker() -> None:
            for left in (4, 3, 2, 1, 0):
                time.sleep(1.0)
                with self._lock:
                    if tok != self._countdown_token:
                        return
                    self.lock_card_state["countdown"] = left
                self._emit_ui("state_changed", {})
            with self._lock:
                if tok != self._countdown_token:
                    return
                self.lock_card_state["phase"] = "starting"
            ok, res = self.lock_client.start_lock(kind="study", duration_min=120)
            if ok:
                lock = res.get("lock") or {}
                with self._lock:
                    self.lock_card_state["phase"] = "locked"
                    self.lock_card_state["endsAt"] = self._format_hhmm(lock.get("end"))
                self.hub.post(
                    "lock/started",
                    {
                        "kind": "study",
                        "start": lock.get("start"),
                        "end": lock.get("end"),
                        "via": via,
                        "sites": res.get("sites", 0),
                        "apps": res.get("apps", 0),
                    },
                )
                self.settings.data["miniMode"] = True
                self._emit_ui("set_mini", {"mini": True})
                self._emit_ui("hide_lock_card", {})
            else:
                err = str(res.get("error") or "failed")
                with self._lock:
                    self.lock_card_state["phase"] = "error"
                    self.lock_card_state["error"] = str(res.get("detail") or err)
                self.hub.post("lock/failed", {"error": err, "detail": str(res.get("detail") or "")})
            self._emit_ui("state_changed", {})

        threading.Thread(target=worker, name="amadeus-lock-countdown", daemon=True).start()

    def poll_lock_presence(self) -> None:
        st = self.lock_client.status()
        prev_locked = bool((self._lock_status_cache or {}).get("locked"))
        prev_lock = (self._lock_status_cache or {}).get("lock")
        self._lock_status_cache = st

        helper_ok = st is not None and bool(st.get("admin", True))
        cur_locked = bool(st and st.get("locked"))
        cur_lock = st.get("lock") if st else None

        if prev_locked and not cur_locked and prev_lock:
            self.hub.post(
                "lock/ended",
                {"kind": prev_lock.get("kind", "study"), "end": prev_lock.get("end")},
            )
            with self._lock:
                self.lock_card_state["phase"] = "idle"
            self._emit_ui("state_changed", {})

        phase = self.lock_card_state["phase"]
        if cur_locked:
            phase = "locked"
        elif phase == "locked":
            phase = "idle"

        self.hub.post(
            "lock/presence",
            {
                "helper": helper_ok,
                "propose": bool(self.settings.data["locks"].get("propose", True)),
                "phase": phase,
                "lock": cur_lock,
            },
        )

    def refresh_calendar(self) -> dict[str, Any]:
        tz_setting = read_core_timezone(self.root)
        tz_name = _system_tz_name() if tz_setting == "system" else tz_setting
        snap_path = resolve_calendar_snapshot_path(self.root)
        sources = list(self.settings.data.get("calendar", {}).get("icsSources", []))
        res = sync_calendar_snapshot(sources, snap_path, tz_name=tz_name)
        events = res["snapshot"].get("events", [])
        today_str = datetime.now(ZoneInfo(tz_name)).date().isoformat() if events else ""
        today_items: list[dict[str, Any]] = []
        for ev in events:
            if ev["start"][:10] == today_str:
                start_hhmm = ev["start"][11:16] if len(ev["start"]) >= 16 else ""
                end_hhmm = ev["end"][11:16] if ev.get("end") and len(ev["end"]) >= 16 else ""
                today_items.append(
                    {
                        "time": start_hhmm,
                        "end": end_hhmm,
                        "title": ev["title"],
                        "cal": ev.get("calendar") or "Calendar",
                        "allDay": bool(ev.get("all_day")),
                    }
                )
        self._calendar_today = today_items
        return res

    def build_ui_state(self) -> dict[str, Any]:
        s = self.settings.data
        services = self.supervisor.statuses()
        lock_st = self._lock_status_cache
        services.append(
            {
                "id": "winlock",
                "name": "LOCK",
                "port": 12397,
                "state": "running" if lock_st is not None else "stopped",
                "owned": False,
                "pid": lock_st.get("pid") if lock_st else None,
                "uptime": None,
                "restarts": 0,
                "supervise": False,
                "detail": "admin" if (lock_st and lock_st.get("admin")) else ("no-admin" if lock_st else "not running"),
                "errText": "",
            }
        )
        tz_setting = read_core_timezone(self.root)
        sys_tz = _system_tz_name()
        tz_opts = ["system", "Europe/London", "Europe/Berlin", "Asia/Shanghai", "Asia/Tokyo", "America/New_York"]
        if sys_tz not in tz_opts:
            tz_opts.append(sys_tz)
        if tz_setting not in tz_opts:
            tz_opts.append(tz_setting)

        sleep_rule = (lock_st or {}).get("sleep_rule") or {"enabled": False, "start": "00:00", "end": "06:00"}
        locked_now = bool((lock_st or {}).get("locked"))

        return {
            "version": read_version(self.root),
            "build": "win11",
            "logDir": str(resolve_logs_dir(self.root)),
            "services": services,
            "launcher": {"script": "start-amadeus.ps1", "running": True, "pid": os.getpid()},
            "mic": {"live": True},
            "dim": dict(s["dim"]),
            "clickThrough": bool(s.get("clickThrough")),
            "startClickThrough": bool(s.get("startClickThrough")),
            "onTop": bool(s.get("onTop", False)),
            "visible": bool(s.get("visible", True)),
            "mini": bool(s.get("miniMode", False)),
            "devMode": bool(s.get("devMode", False)),
            "proactive": bool(s.get("proactive", True)),
            "idleSeconds": int(s.get("idleSeconds", 60)),
            "launchAtLogin": {"on": bool(s.get("launchAtLogin", False)), "status": "Task / Startup"},
            "timezone": {"setting": tz_setting, "system": sys_tz, "options": tz_opts, "writable": True},
            "hotkeys": {
                "showHide": {"keys": [{"glyph": "M", "label": "KEY"}], "short": "M"},
                "settings": {"keys": [{"glyph": "Ctrl", "label": "CTRL"}, {"glyph": ",", "label": "KEY"}], "short": "Ctrl+,"},
            },
            "recording": None,
            "calendar": {
                "status": "granted",
                "calendars": list(s["calendar"].get("icsSources", [])),
                "today": list(self._calendar_today),
            },
            "calls": {
                **s["calls"],
                "previewing": False,
                "phase": self.call_state["phase"],
                "deferred": False,
                "lastRing": self._last_ring,
                "dir": str(self.root / "fillers"),
                "dirOk": (self.root / "fillers").is_dir(),
                "ringtones": [],
            },
            "call": dict(self.call_state),
            "locks": {
                "propose": bool(s["locks"].get("propose", True)),
                "night": bool(s["locks"].get("night", True)),
                "sleep": {
                    "enabled": bool(sleep_rule.get("enabled", False)),
                    "readOnly": locked_now or lock_st is None,
                    "busy": False,
                    "error": "" if lock_st is not None else "locked",
                    "window": f"{sleep_rule.get('start', '00:00')} - {sleep_rule.get('end', '06:00')}",
                },
            },
            "lockCard": dict(self.lock_card_state),
            "perms": {"mic": "granted", "ax": "granted", "cal": "granted"},
        }

    def handle_command(self, msg: dict[str, Any]) -> Any:
        cmd = str(msg.get("cmd") or "")
        s = self.settings.data
        dirty = False

        if cmd in ("floatStart", "floatShape", "floatDrag", "floatHome", "floatEnd", "soloDrag", "soloReveal", "soloSize"):
            return self._emit_ui(cmd, msg)
        if cmd == "setStageSolo":  # the page waits for the answer: the window has changed by then
            solo = bool(msg.get("solo", False))
            done = self._emit_ui("set_stage_solo", {**msg, "solo": solo})
            s["stageSolo"] = solo
            if solo:
                s["miniMode"] = False
            self.settings.save()
            self._emit_ui("state_changed", {})
            return done
        if cmd == "toggleMini" and self.floating:
            self._emit_ui("restore_big", {})
            return
        if cmd == "ready":
            self._emit_ui("state_changed", {})
            return
        if cmd == "dim":
            if msg.get("level") is not None:
                lvl = max(0, min(85, int(msg["level"])))
                s["dim"] = {"on": lvl > 0, "level": lvl}
            else:
                s["dim"]["on"] = not s["dim"].get("on", False)
            if s["dim"]["on"]:
                self.overlay.dim((s["dim"].get("level") or 30) / 100.0)
            else:
                self.overlay.clear()
                self.hub.post("overlay/clear", {})
            dirty = True
        elif cmd == "clickThrough":
            s["clickThrough"] = not s.get("clickThrough", False)
            self._emit_ui("set_click_through", {"enabled": s["clickThrough"]})
            dirty = True
        elif cmd == "startClickThrough":
            s["startClickThrough"] = not s.get("startClickThrough", False)
            dirty = True
        elif cmd == "onTop":
            s["onTop"] = not s.get("onTop", False)
            self._emit_ui("set_on_top", {"onTop": s["onTop"]})
            dirty = True
        elif cmd == "showHide":
            if s.get("miniMode") and not self.floating:
                s["miniMode"] = False
                s["visible"] = True
                self._emit_ui("set_mini", {"mini": False})
                self._emit_ui("set_visible", {"visible": True})
            else:
                s["visible"] = not s.get("visible", True)
                self._emit_ui("set_visible", {"visible": s["visible"]})
            dirty = True
        elif cmd == "toggleMini":
            s["miniMode"] = not s.get("miniMode", False)
            if s["miniMode"]:
                s["stageSolo"] = False
            self._emit_ui("set_mini", {"mini": s["miniMode"]})
            dirty = True
        elif cmd == "devMode":
            s["devMode"] = not s.get("devMode", False)
            dirty = True
        elif cmd == "proactive":
            s["proactive"] = not s.get("proactive", True)
            dirty = True
        elif cmd == "idle":
            s["idleSeconds"] = max(5, int(msg.get("seconds") or 60))
            dirty = True
        elif cmd == "tzSet":
            write_core_timezone(self.root, str(msg.get("id") or "system"))
        elif cmd == "tzStep":
            opts = self.build_ui_state()["timezone"]["options"]
            cur = read_core_timezone(self.root)
            idx = opts.index(cur) if cur in opts else 0
            nxt = opts[(idx + int(msg.get("by") or 1)) % len(opts)]
            write_core_timezone(self.root, nxt)
        elif cmd == "supervise":
            uid = str(msg.get("unit") or "")
            u = self.supervisor.units.get(uid)
            if u:
                self.supervisor.set_supervise(uid, not u.supervise)
        elif cmd == "restart":
            self.supervisor.restart_unit(str(msg.get("unit") or ""))
        elif cmd in ("showLogs", "revealLogs"):
            self._emit_ui("open_folder", {"path": str(resolve_logs_dir(self.root))})
        elif cmd == "log":
            self._emit_ui("open_folder", {"path": str(resolve_logs_dir(self.root))})
        elif cmd == "exportDiagnostics":
            out = export_diagnostics(self.root)
            self._emit_ui("diagnostics_exported", {"path": str(out)})
        elif cmd == "settings":
            self._emit_ui("open_settings", {})
        elif cmd == "closeMenu":
            self._emit_ui("close_menu", {})
        elif cmd == "closeWindow":
            self._emit_ui("close_aux_window", {})
        elif cmd == "reload":
            self._emit_ui("reload_main", {})
        elif cmd == "quit":
            self._emit_ui("quit", {})
        elif cmd == "callsEnabled":
            s["calls"]["enabled"] = not s["calls"].get("enabled", True)
            dirty = True
        elif cmd == "callWhen":
            which = str(msg.get("which") or "")
            if which in s["calls"]["when"]:
                s["calls"]["when"][which] = not s["calls"]["when"][which]
                dirty = True
        elif cmd == "callCooldown":
            s["calls"]["cooldownMin"] = max(1, min(60, int(msg.get("minutes") or 10)))
            dirty = True
        elif cmd == "callTest":
            self.hub.post("debug/ring", {"title": "Test Call"})
        elif cmd in ("answer", "callback"):
            with self._lock:
                self.call_state["phase"] = "connected"
            self.hub.post("phone/answer", {"call_id": self.call_state.get("callId")})
            s["visible"] = True
            self._emit_ui("set_visible", {"visible": True})
            self._emit_ui("hide_call", {})
        elif cmd == "decline":
            with self._lock:
                self.call_state["phase"] = "idle"
            self.hub.post("phone/seen", {"call_id": self.call_state.get("callId")})
            self._emit_ui("hide_call", {})
        elif cmd == "dismiss":
            with self._lock:
                self.call_state["phase"] = "idle"
            self.hub.post("phone/seen", {"call_id": self.call_state.get("callId")})
            self._emit_ui("hide_call", {})
        elif cmd == "proposeLocks":
            s["locks"]["propose"] = not s["locks"].get("propose", True)
            dirty = True
        elif cmd == "lateNightCalls":
            s["locks"]["night"] = not s["locks"].get("night", True)
            dirty = True
        elif cmd == "sleepLock":
            cur_enabled = bool(((self._lock_status_cache or {}).get("sleep_rule") or {}).get("enabled", False))
            ok, res = self.lock_client.set_sleep_rule(not cur_enabled)
            self.hub.post("lock/sleep_rule", {"enabled": not cur_enabled, "ok": ok, **res})
            self.poll_lock_presence()
        elif cmd == "lockConfirm":
            self._start_lock_countdown(via="card")
        elif cmd == "lockCancel":
            with self._lock:
                self._countdown_token += 1
                self.lock_card_state["phase"] = "idle"
            self.hub.post("lock/declined", {"via": "cancel"})
            self._emit_ui("hide_lock_card", {})
        elif cmd == "lockClose":
            self._emit_ui("hide_lock_card", {})
        elif cmd == "calRefresh":
            self.refresh_calendar()
        elif cmd == "calToggle":
            cid = str(msg.get("id") or "")
            for c in s["calendar"].get("icsSources", []):
                if c.get("id") == cid:
                    c["on"] = not c.get("on", True)
                    dirty = True
            self.refresh_calendar()

        if dirty:
            self.settings.save()
        self._emit_ui("state_changed", {})


class _JsBridgeApi:
    """Exposed to WebView2 as `window.pywebview.api`."""

    def __init__(self, controller: DesktopController) -> None:
        self._controller = controller

    def send(self, msg: dict[str, Any]) -> Any:
        return self._controller.handle_command(msg) if isinstance(msg, dict) else None


def _find_window_hwnd(title_prefix: str) -> int:
    if sys.platform != "win32":
        return 0
    try:
        import ctypes

        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        found = 0
        enum_proc_type = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

        def callback(hwnd: int, _lparam: int) -> bool:
            nonlocal found
            if not user32.IsWindowVisible(hwnd):
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length > 0:
                buf = ctypes.create_unicode_buffer(length + 1)
                user32.GetWindowTextW(hwnd, buf, length + 1)
                if buf.value.startswith(title_prefix):
                    found = hwnd
                    return False
            return True

        user32.EnumWindows(enum_proc_type(callback), 0)
        return found
    except Exception:  # noqa: BLE001
        return 0


class DesktopApp:
    """Runs pywebview WebView2 windows + pystray tray icon on Windows 11."""

    def __init__(self, root: Path | None = None) -> None:
        self.root = resolve_root(root)
        self.ui_dir = resolve_ui_dir(self.root)
        self.ui_server = StaticUIServer(self.ui_dir)
        self.controller = DesktopController(self.root, on_ui_event=self._on_ui_event)
        self.api = _JsBridgeApi(self.controller)
        self.main_win: Any = None
        self.call_win: Any = None
        self.menu_win: Any = None
        self.settings_win: Any = None
        self.lock_win: Any = None
        self.tray: Any = None
        self._stop = threading.Event()
        self._main_ready = threading.Event()
        self._shutting_down = False
        self._olv_loaded = False
        self.float = FloatWindow(self._main_hwnd)

    def _main_hwnd(self) -> int:
        try:
            return int(self.main_win.native.Handle.ToInt64())
        except Exception:  # noqa: BLE001
            return 0

    def _start_float(self, msg: dict[str, Any]) -> bool:
        if not self.float.start(msg):
            return False
        self.controller.floating = True
        self.controller.settings.data["miniMode"] = True
        return True

    def _end_float(self, *, wipe: bool = False) -> None:
        s = self.controller.settings.data
        self.controller.floating = False
        if self.float.end(topmost=bool(s.get("onTop", False)), wipe=wipe):
            s["miniMode"] = False

    def _restore_big(self) -> None:
        self._page_mini(False)

    def _page_mini(self, mini: bool) -> bool:
        """The phone page switches itself (and floats the phone). False: no such page is loaded."""
        try:
            fn = "window.amadeus && window.amadeus.miniSet"
            return bool(self.main_win.evaluate_js(f"!!({fn}) && (window.amadeus.miniSet({json.dumps(mini)}), true)"))
        except Exception:  # noqa: BLE001
            return False

    def _push_state_to(self, win: Any) -> None:
        if win is None:
            return
        try:
            js = f"window.amadeusUpdate && window.amadeusUpdate({json.dumps(self.controller.build_ui_state())});"
            win.evaluate_js(js)
        except Exception:  # noqa: BLE001
            pass

    def _push_all_states(self) -> None:
        for w in (self.call_win, self.menu_win, self.settings_win, self.lock_win):
            self._push_state_to(w)

    def _on_ui_event(self, event: str, payload: dict[str, Any]) -> Any:
        if event == "state_changed":
            self._push_all_states()
        elif event == "floatStart":
            return self._start_float(payload)
        elif event == "floatShape":
            self.float.update(payload)
        elif event == "floatDrag":
            self.float.drag(payload)
        elif event == "floatHome":
            return self.float.home(payload)
        elif event == "floatEnd":
            self._end_float(wipe=bool(payload.get("wipe")))
        elif event == "soloDrag":
            self.float.drag_solo(payload)
        elif event == "soloReveal":
            self.float.reveal()
        elif event == "soloSize":
            return self.float.solo_size(payload)
        elif event == "restore_big":
            self._restore_big()
        elif event == "set_mini":
            mini = bool(payload.get("mini"))
            if not self._page_mini(mini):
                self._apply_mini_size(mini)
        elif event == "set_stage_solo":
            if payload["solo"]:
                return self.float.start_solo(payload)
            return self.float.end_solo(hide=bool(payload.get("hide")))
        elif event == "set_visible":
            if self.main_win is not None:
                if payload.get("visible"):
                    self.main_win.show()
                else:
                    self.main_win.hide()
        elif event == "set_on_top":
            on_top = bool(payload.get("onTop"))
            hwnd = _find_window_hwnd("Amadeus")
            set_hwnd_on_top(hwnd, on_top)
            if self.main_win is not None:
                try:
                    self.main_win.on_top = on_top
                except Exception:  # noqa: BLE001
                    pass
        elif event == "set_click_through":
            hwnd = _find_window_hwnd("Amadeus")
            set_hwnd_click_through(hwnd, bool(payload.get("enabled")))
        elif event == "show_call":
            self._show_aux_window("call")
        elif event == "hide_call":
            if self.call_win is not None:
                self.call_win.hide()
        elif event == "show_lock_card":
            self._show_aux_window("lock")
        elif event == "hide_lock_card":
            if self.lock_win is not None:
                self.lock_win.hide()
        elif event == "open_settings":
            self._show_aux_window("settings")
        elif event == "close_menu":
            if self.menu_win is not None:
                self.menu_win.hide()
        elif event == "close_aux_window":
            for w in (self.settings_win, self.menu_win, self.lock_win):
                if w is not None:
                    w.hide()
        elif event == "reload_main":
            if self.main_win is not None:
                self.main_win.load_url(_olv_url())
        elif event == "open_folder":
            path = str(payload.get("path") or resolve_logs_dir(self.root))
            if os.name == "nt":
                os.startfile(path)  # type: ignore[attr-defined]
        elif event == "quit":
            self.shutdown()

    def _apply_mini_size(self, mini: bool) -> None:
        if self.main_win is None:
            return
        try:
            if mini:
                self.main_win.resize(360, 640)
            else:
                self.main_win.resize(1080, 720)
        except Exception:  # noqa: BLE001
            pass

    def _show_aux_window(self, kind: str) -> None:
        import webview

        if kind == "call":
            if self.call_win is None:
                self.call_win = webview.create_window(
                    "Amadeus — Incoming Call",
                    self.ui_server.url("call.html"),
                    js_api=self.api,
                    width=360,
                    height=640,
                    frameless=True,
                    on_top=True,
                    resizable=False,
                )
                self.call_win.events.closed += lambda: setattr(self, "call_win", None)
            self.call_win.show()
            bring_hwnd_to_front(_find_window_hwnd("Amadeus — Incoming Call"))
            self._push_state_to(self.call_win)
        elif kind == "menu":
            if self.menu_win is None:
                self.menu_win = webview.create_window(
                    "Amadeus — Menu",
                    self.ui_server.url("menu.html"),
                    js_api=self.api,
                    width=340,
                    height=560,
                    frameless=True,
                    on_top=True,
                )
                self.menu_win.events.closed += lambda: setattr(self, "menu_win", None)
            self.menu_win.show()
            bring_hwnd_to_front(_find_window_hwnd("Amadeus — Menu"))
            self._push_state_to(self.menu_win)
        elif kind == "settings":
            if self.settings_win is None:
                main_on_top = bool(self.controller.settings.data.get("onTop", False))
                self.settings_win = webview.create_window(
                    "Amadeus — Settings",
                    self.ui_server.url("settings.html"),
                    js_api=self.api,
                    width=920,
                    height=660,
                    on_top=main_on_top,
                )
                self.settings_win.events.closed += lambda: setattr(self, "settings_win", None)
            self.settings_win.show()
            bring_hwnd_to_front(_find_window_hwnd("Amadeus — Settings"))
            self._push_state_to(self.settings_win)
        elif kind == "lock":
            if self.lock_win is None:
                self.lock_win = webview.create_window(
                    "Amadeus — Study Lock",
                    self.ui_server.url("lock_card.html"),
                    js_api=self.api,
                    width=436,
                    height=360,
                    frameless=True,
                    on_top=True,
                )
                self.lock_win.events.closed += lambda: setattr(self, "lock_win", None)
            self.lock_win.show()
            bring_hwnd_to_front(_find_window_hwnd("Amadeus — Study Lock"))
            self._push_state_to(self.lock_win)

    def _inject_companion_hotkeys(self) -> None:
        if self.main_win is None:
            return
        js = """
        (function(){
          if (window.__amadeusHotkeysInstalled) return;
          window.__amadeusHotkeysInstalled = true;
          const hasPhone = () => !!(window.amadeus && window.amadeus.miniSet); // the phone page has its own M key
          document.addEventListener('keydown', function(e){
            const tag = (document.activeElement && document.activeElement.tagName || '').toLowerCase();
            if (tag === 'input' || tag === 'textarea' || (document.activeElement && document.activeElement.isContentEditable)) return;
            if (!e.ctrlKey && !e.altKey && !e.metaKey && e.key.toLowerCase() === 'm' && !hasPhone()) {
              window.pywebview && window.pywebview.api && window.pywebview.api.send({cmd: 'toggleMini'});
            } else if (e.ctrlKey && e.key === ',') {
              window.pywebview && window.pywebview.api && window.pywebview.api.send({cmd: 'settings'});
            }
          });
          document.addEventListener('dblclick', function(){
            if (window.innerWidth <= 420 && !hasPhone()) {
              window.pywebview && window.pywebview.api && window.pywebview.api.send({cmd: 'toggleMini'});
            }
          });
        })();
        """
        try:
            self.main_win.evaluate_js(js)
        except Exception:  # noqa: BLE001
            pass

    def _background_loop(self) -> None:
        self._main_ready.wait(timeout=15.0)
        attempt = 0
        last_cal_sync = 0.0
        while not self._stop.is_set():
            if not self._olv_loaded:
                attempt += 1
                olv_unit = self.controller.supervisor.units["olv"]
                if olv_unit.state in ("running", "attached") or self.controller.supervisor._probe(olv_unit.health_url):
                    self._olv_loaded = True
                    if self.main_win is not None:
                        try:
                            self.main_win.load_url(_olv_url())
                            time.sleep(1.5)
                            self._inject_companion_hotkeys()
                        except Exception:  # noqa: BLE001
                            pass
                elif self.main_win is not None:
                    try:
                        self.main_win.evaluate_js(f"window.amadeusAttempt && window.amadeusAttempt({attempt});")
                    except Exception:  # noqa: BLE001
                        pass

            self.float.refresh()
            self.controller.poll_lock_presence()
            now_mono = time.monotonic()
            if now_mono - last_cal_sync >= 60.0:
                last_cal_sync = now_mono
                try:
                    self.controller.refresh_calendar()
                except Exception:  # noqa: BLE001
                    pass
            self._push_all_states()
            if self._stop.wait(5.0):
                break

    def _start_tray(self) -> None:
        try:
            import pystray
            from PIL import Image
        except Exception:  # noqa: BLE001
            return

        ico = self.ui_dir / "amadeus.ico"
        logo = self.ui_dir / "amadeus-logo.png"
        icon_file = ico if ico.is_file() else logo
        if icon_file.is_file():
            img = Image.open(icon_file)
        else:
            img = Image.new("RGB", (64, 64), color=(194, 85, 29))

        def async_ui(fn: Any) -> Any:
            return lambda *_args: threading.Thread(target=fn, daemon=True).start()

        menu = pystray.Menu(
            pystray.MenuItem("Show / Hide", async_ui(lambda: self.controller.handle_command({"cmd": "showHide"}))),
            pystray.MenuItem("Toggle Mini Mode (M)", async_ui(lambda: self.controller.handle_command({"cmd": "toggleMini"}))),
            pystray.MenuItem(
                "Always On Top",
                async_ui(lambda: self.controller.handle_command({"cmd": "onTop"})),
                checked=lambda _item: bool(self.controller.settings.data.get("onTop", False)),
            ),
            pystray.MenuItem("Clear Screen Dim", async_ui(lambda: self.controller.handle_command({"cmd": "dim", "level": 0}))),
            pystray.MenuItem("Study Lock...", async_ui(lambda: self.controller.hub.post("study/enter", {"source": "cli"}))),
            pystray.MenuItem("Quick Menu", async_ui(lambda: self._show_aux_window("menu"))),
            pystray.MenuItem("Settings...", async_ui(lambda: self._show_aux_window("settings"))),
            pystray.MenuItem("Open Logs", async_ui(lambda: self.controller.handle_command({"cmd": "showLogs"}))),
            pystray.MenuItem("Export Diagnostics", async_ui(lambda: self.controller.handle_command({"cmd": "exportDiagnostics"}))),
            pystray.MenuItem("Quit Amadeus", lambda: self.shutdown()),
        )
        self.tray = pystray.Icon("Amadeus", img, "Amadeus", menu)
        threading.Thread(target=self.tray.run, name="amadeus-tray", daemon=True).start()

    def shutdown(self) -> None:
        if self._shutting_down:
            return
        self._shutting_down = True
        self._stop.set()
        self.controller.hub.stop()
        self.controller.overlay.stop()
        self.controller.supervisor.stop_all()
        self.ui_server.stop()
        if self.tray is not None:
            try:
                self.tray.stop()
            except Exception:  # noqa: BLE001
                pass
        try:
            import webview

            for w in list(webview.windows):
                try:
                    w.destroy()
                except Exception:  # noqa: BLE001
                    pass
        except Exception:  # noqa: BLE001
            pass

    @staticmethod
    def _configure_win32_process() -> None:
        if sys.platform != "win32":
            return
        try:
            ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # PerMonitorV2 for WebView2
        except Exception:  # noqa: BLE001
            try:
                ctypes.windll.shcore.SetProcessDpiAwareness(2)
            except Exception:  # noqa: BLE001
                pass
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("com.kimi.amadeus.win11")
        except Exception:  # noqa: BLE001
            pass

    def run(self) -> None:
        self._configure_win32_process()
        import webview

        webview_dir = resolve_desktop_data_dir(self.root) / "webview2"
        webview_dir.mkdir(parents=True, exist_ok=True)
        ico = self.ui_dir / "amadeus.ico"
        logo = self.ui_dir / "amadeus-logo.png"
        icon_path = ico if ico.is_file() else logo

        self.ui_server.start()
        self.controller.refresh_calendar()
        self.controller.supervisor.start_all()
        self.controller.hub.start()
        self._start_tray()

        self.controller.settings.data.update(visible=True, miniMode=False, stageSolo=False)
        self.main_win = webview.create_window(
            "Amadeus",
            self.ui_server.url("connecting.html"),
            js_api=self.api,
            width=1080,
            height=720,
            on_top=bool(self.controller.settings.data.get("onTop", False)),
            background_color="#0C0C0E",  # shown for a moment where a growing window is not drawn yet
        )

        def on_main_loaded() -> None:
            self.float.end_solo(animate=False)  # a fresh page starts docked, in the normal window
            self._end_float()
            self._main_ready.set()
            self._inject_companion_hotkeys()

        self.main_win.events.loaded += on_main_loaded
        self.main_win.events.closed += lambda: self.shutdown()

        def on_started() -> None:
            threading.Thread(target=self._background_loop, name="amadeus-bg", daemon=True).start()

        try:
            webview.start(
                on_started,
                gui="edgechromium",
                private_mode=False,
                storage_path=str(webview_dir),
                icon=str(icon_path) if icon_path.is_file() else None,
            )
        finally:
            self.shutdown()


def main() -> int:
    app = DesktopApp()
    app.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
