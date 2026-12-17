"""Managed process supervisor for OLV and Core (attach-first + auto-restart)."""

from __future__ import annotations

import os
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from amadeus_desktop.config import load_keys_env, resolve_core_dir, resolve_logs_dir, resolve_olv_dir


def _kill_tree(pid: int) -> None:
    if pid <= 0:
        return
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(pid)],
                capture_output=True,
                timeout=5.0,
                check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except (OSError, subprocess.SubprocessError):
            pass
    else:
        try:
            os.kill(pid, 15)
        except OSError:
            pass


@dataclass
class ManagedUnit:
    id: str
    name: str
    port: int
    health_url: str
    cmd: list[str]
    cwd: Path
    log_path: Path
    supervise: bool = True
    state: str = "stopped"
    owned: bool = False
    pid: int | None = None
    started_at: float | None = None
    restarts: int = 0
    restart_times: list[float] = field(default_factory=list)
    detail: str = ""
    err_text: str = ""
    proc: subprocess.Popen[bytes] | None = None
    log_fh: Any = None

    def to_status(self) -> dict[str, Any]:
        uptime = int(time.monotonic() - self.started_at) if (self.started_at and self.state in ("running", "attached")) else None
        return {
            "id": self.id,
            "name": self.name,
            "port": self.port,
            "state": self.state,
            "owned": self.owned,
            "pid": self.pid,
            "uptime": uptime,
            "restarts": self.restarts,
            "supervise": self.supervise,
            "detail": self.detail,
            "errText": self.err_text,
        }


class ServiceSupervisor:
    """Starts, monitors, and restarts OLV (:12393) and Core (:12394)."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.logs_dir = resolve_logs_dir(root)
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

        core_dir = resolve_core_dir(root)
        olv_dir = resolve_olv_dir(root)
        run_server = core_dir / "integrations" / "olv" / "run_server_amadeus.py"
        self.units: dict[str, ManagedUnit] = {
            "olv": ManagedUnit(
                id="olv",
                name="OLV",
                port=12393,
                health_url="http://127.0.0.1:12393/amadeus/status",
                cmd=["uv", "run", "python", str(run_server)],
                cwd=olv_dir,
                log_path=self.logs_dir / "olv.log",
            ),
            "core": ManagedUnit(
                id="core",
                name="CORE",
                port=12394,
                health_url="http://127.0.0.1:12394/health",
                cmd=["uv", "run", "amadeus", "run"],
                cwd=core_dir,
                log_path=self.logs_dir / "core.log",
            ),
        }

    def _build_env(self) -> dict[str, str]:
        env = dict(os.environ)
        env.update(load_keys_env(self.root))
        env["AMADEUS_FILLER_DIR"] = str(self.root / "fillers")
        env["PYTHONUTF8"] = "1"
        env["PYTHONUNBUFFERED"] = "1"
        return env

    @staticmethod
    def _probe(url: str) -> bool:
        try:
            r = httpx.get(url, timeout=1.5)
            return r.status_code == 200
        except Exception:  # noqa: BLE001
            return False

    def start_all(self) -> None:
        for uid in ("olv", "core"):
            self.start_unit(uid)
        if self._thread is None:
            self._thread = threading.Thread(target=self._monitor_loop, name="amadeus-supervisor", daemon=True)
            self._thread.start()

    def start_unit(self, uid: str) -> None:
        u = self.units[uid]
        with self._lock:
            if u.proc is not None and u.proc.poll() is None:
                return
            if self._probe(u.health_url):
                u.state = "attached"
                u.owned = False
                u.pid = None
                u.started_at = time.monotonic()
                u.detail = "already listening"
                u.err_text = ""
                return
            u.log_path.parent.mkdir(parents=True, exist_ok=True)
            u.log_fh = open(u.log_path, "ab")  # noqa: SIM115
            kwargs: dict[str, Any] = {
                "cwd": str(u.cwd),
                "env": self._build_env(),
                "stdin": subprocess.DEVNULL,
                "stdout": u.log_fh,
                "stderr": subprocess.STDOUT,
            }
            if os.name == "nt":
                kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(
                    subprocess, "CREATE_NEW_PROCESS_GROUP", 0
                )
            try:
                u.proc = subprocess.Popen(u.cmd, **kwargs)
                u.owned = True
                u.pid = u.proc.pid
                u.state = "starting"
                u.started_at = time.monotonic()
                u.detail = ""
                u.err_text = ""
            except OSError as exc:
                u.state = "error"
                u.err_text = f"Failed to start {u.name}: {exc}"

    def restart_unit(self, uid: str) -> None:
        u = self.units.get(uid)
        if u is None:
            return
        with self._lock:
            u.state = "restarting"
            if u.owned and u.proc is not None and u.proc.poll() is None:
                _kill_tree(u.proc.pid)
                u.proc = None
            if u.log_fh is not None:
                try:
                    u.log_fh.close()
                except OSError:
                    pass
                u.log_fh = None
        self.start_unit(uid)

    def set_supervise(self, uid: str, enabled: bool) -> None:
        if uid in self.units:
            self.units[uid].supervise = enabled

    def statuses(self) -> list[dict[str, Any]]:
        with self._lock:
            return [u.to_status() for u in self.units.values()]

    def stop_all(self) -> None:
        self._stop.set()
        with self._lock:
            for u in self.units.values():
                if u.owned and u.proc is not None and u.proc.poll() is None:
                    _kill_tree(u.proc.pid)
                u.proc = None
                if u.log_fh is not None:
                    try:
                        u.log_fh.close()
                    except OSError:
                        pass
                    u.log_fh = None
                u.state = "stopped"

    def _monitor_loop(self) -> None:
        while not self._stop.wait(2.5):
            now = time.monotonic()
            for uid, u in self.units.items():
                healthy = self._probe(u.health_url)
                with self._lock:
                    if not u.owned:
                        if u.state == "attached" and not healthy:
                            u.state = "stopped"
                            u.started_at = None
                        elif u.state in ("stopped", "starting") and healthy:
                            u.state = "attached"
                            u.started_at = u.started_at or now
                        continue
                    code = u.proc.poll() if u.proc is not None else -1
                    if code is not None:
                        u.pid = None
                        if not u.supervise:
                            u.state = "stopped"
                            continue
                        u.restart_times = [t for t in u.restart_times if now - t < 600.0]
                        if len(u.restart_times) >= 3:
                            u.state = "error"
                            u.err_text = f"{u.name} exited ({code}); restarted 3x in 10 min."
                            continue
                        u.restarts += 1
                        u.restart_times.append(now)
                        u.state = "restarting"
                        need_restart = True
                    else:
                        need_restart = False
                        if healthy:
                            u.state = "running"
                            u.err_text = ""
                        elif u.started_at and (now - u.started_at) > 45.0:
                            u.state = "hung"
                            u.detail = f"listening check timed out on :{u.port}"
                if need_restart and not self._stop.is_set():
                    self.start_unit(uid)
