"""Loopback HTTP daemon for Windows 11 study/sleep locking (`127.0.0.1:12397`)."""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import secrets
import sys
import tempfile
import threading
import time
from datetime import datetime, time as dt_time, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from winlock.blocklist import load_blocklist, resolve_targets
from winlock.hosts_blocker import DEFAULT_HOSTS_PATH, HostsBlocker
from winlock.process_blocker import ProcessBlocker

DEFAULT_PORT = 12397
SLEEP_START = dt_time(0, 0)
SLEEP_END = dt_time(6, 0)


def is_admin() -> bool:
    if sys.platform != "win32":
        return os.geteuid() == 0 if hasattr(os, "geteuid") else False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001
        return False


def in_sleep_window(local_dt: datetime) -> bool:
    t = local_dt.timetz().replace(tzinfo=None)
    return SLEEP_START <= t < SLEEP_END


def next_sleep_end(local_dt: datetime) -> datetime:
    end_today = local_dt.replace(hour=SLEEP_END.hour, minute=SLEEP_END.minute, second=0, microsecond=0)
    if local_dt >= end_today:
        return end_today + timedelta(days=1)
    return end_today


def _atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


class LockService:
    """Owns lock state, expiry, nightly sleep-lock hand-over, and hosts blocking."""

    def __init__(
        self,
        *,
        blocklist_path: Path,
        state_dir: Path,
        hosts_path: Path | None = None,
        backup_path: Path | None = None,
        flush_dns: bool = True,
        admin_override: bool | None = None,
        kill_processes: bool = False,
    ) -> None:
        self.blocklist_path = blocklist_path
        self.state_dir = state_dir
        self.state_path = state_dir / "state.json"
        self.token_path = state_dir / "token"
        self.blocker = HostsBlocker(hosts_path or DEFAULT_HOSTS_PATH, backup_path, do_flush_dns=flush_dns)
        self.proc_blocker = ProcessBlocker() if kill_processes else None
        self._admin_override = admin_override
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

        self.token = self._ensure_token()
        self.state: dict[str, Any] = self._load_state()
        self._reconcile_on_boot()

    def _ensure_token(self) -> str:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        if self.token_path.is_file():
            tok = self.token_path.read_text(encoding="utf-8").strip()
            if tok:
                return tok
        tok = secrets.token_hex(24)
        self.token_path.write_text(tok, encoding="utf-8")
        return tok

    def _load_state(self) -> dict[str, Any]:
        default = {
            "lock": None,
            "sleep_rule": {"enabled": False, "start": "00:00", "end": "06:00"},
        }
        if self.state_path.is_file():
            try:
                loaded = json.loads(self.state_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    default.update(loaded)
            except (OSError, ValueError):
                pass
        return default

    def _save_state(self) -> None:
        _atomic_write_json(self.state_path, self.state)

    def has_admin(self) -> bool:
        if self._admin_override is not None:
            return self._admin_override
        return is_admin()

    def _reconcile_on_boot(self) -> None:
        self.tick_once()

    def start_background(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._loop, name="amadeus-winlock-tick", daemon=True)
        self._thread.start()

    def stop_background(self) -> None:
        self._stop.set()
        if self.proc_blocker is not None:
            self.proc_blocker.stop()

    def _loop(self) -> None:
        while not self._stop.wait(2.0):
            try:
                self.tick_once()
            except Exception:  # noqa: BLE001
                pass

    def tick_once(self, *, now: datetime | None = None) -> None:
        cur = now or datetime.now().astimezone()
        with self._lock:
            lock = self.state.get("lock")
            sleep_enabled = bool((self.state.get("sleep_rule") or {}).get("enabled", False))
            if lock is not None:
                try:
                    end_dt = datetime.fromisoformat(lock["end"])
                except (KeyError, ValueError):
                    end_dt = cur
                if cur >= end_dt:
                    if sleep_enabled and in_sleep_window(cur) and lock.get("kind") != "sleep":
                        # Seamless hand-over from study lock to sleep lock at 00:00
                        new_end = next_sleep_end(cur)
                        self._apply_lock_locked("sleep", cur, new_end, extra_categories=[])
                    else:
                        self._clear_lock_locked()
            elif sleep_enabled and in_sleep_window(cur):
                new_end = next_sleep_end(cur)
                self._apply_lock_locked("sleep", cur, new_end, extra_categories=[])

    def _apply_lock_locked(
        self,
        kind: str,
        start_dt: datetime,
        end_dt: datetime,
        *,
        extra_categories: list[str] | None = None,
    ) -> dict[str, Any]:
        if not self.has_admin():
            raise PermissionError("Administrator privileges required to modify hosts")
        bl_data = load_blocklist(self.blocklist_path)
        domains, exes = resolve_targets(bl_data, kind, extra_categories=extra_categories)
        self.blocker.block(domains)
        if self.proc_blocker is not None:
            self.proc_blocker.set_targets(exes)
        lock_obj = {
            "kind": kind,
            "start": start_dt.isoformat(),
            "end": end_dt.isoformat(),
            "sites": len(domains),
            "apps": len(exes),
        }
        self.state["lock"] = lock_obj
        self._save_state()
        return lock_obj

    def _clear_lock_locked(self) -> None:
        if self.proc_blocker is not None:
            self.proc_blocker.clear()
        try:
            self.blocker.unblock()
        except OSError as exc:
            # Sites are still blocked: keep the expired lock so the next tick (2 s) tries again.
            if self.state["lock"].get("unlock_error") != str(exc):
                self.state["lock"]["unlock_error"] = str(exc)
                self._save_state()
            return
        self.state["lock"] = None
        self._save_state()

    def _unlock_pending(self) -> bool:
        """The lock has expired but hosts could not be cleaned yet."""
        return "unlock_error" in (self.state.get("lock") or {})

    def status(self, *, now: datetime | None = None) -> dict[str, Any]:
        self.tick_once(now=now)
        with self._lock:
            lock = dict(self.state["lock"]) if self.state.get("lock") else None
            return {
                "ok": True,
                "pid": os.getpid(),
                "admin": self.has_admin(),
                "locked": lock is not None,
                "lock": lock,
                "sleep_rule": dict(self.state.get("sleep_rule") or {"enabled": False, "start": "00:00", "end": "06:00"}),
            }

    def start_lock(
        self,
        *,
        kind: str = "study",
        duration_min: int = 120,
        extra_categories: list[str] | None = None,
        now: datetime | None = None,
    ) -> tuple[int, dict[str, Any]]:
        if kind not in ("study", "sleep"):
            return 400, {"ok": False, "error": "invalid_kind"}
        dur = max(1, min(720, int(duration_min)))
        cur = now or datetime.now().astimezone()
        end_dt = cur + timedelta(minutes=dur)
        with self._lock:
            if self.state.get("lock") is not None and not self._unlock_pending():
                return 200, {"ok": True, "already_locked": True, "lock": dict(self.state["lock"])}
            try:
                lock_obj = self._apply_lock_locked(kind, cur, end_dt, extra_categories=extra_categories)
            except PermissionError as exc:
                return 403, {"ok": False, "error": "admin_required", "detail": str(exc)}
            except OSError as exc:
                return 500, {"ok": False, "error": "hosts_write_failed", "detail": str(exc)}
            return 200, {"ok": True, "lock": lock_obj, "sites": lock_obj["sites"], "apps": lock_obj["apps"]}

    def set_sleep_rule(self, enabled: bool) -> tuple[int, dict[str, Any]]:
        with self._lock:
            if self.state.get("lock") is not None:
                return 409, {"ok": False, "error": "locked"}
            self.state["sleep_rule"] = {"enabled": bool(enabled), "start": "00:00", "end": "06:00"}
            self._save_state()
        self.tick_once()
        with self._lock:
            return 200, {"ok": True, "sleep_rule": dict(self.state["sleep_rule"])}


def build_http_server(service: LockService, port: int = DEFAULT_PORT) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            pass

        def _send_json(self, code: int, payload: dict[str, Any]) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _read_json(self) -> dict[str, Any] | None:
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                return None
            if length > 64 * 1024:
                return None
            raw = self.rfile.read(length) if length > 0 else b"{}"
            try:
                data = json.loads(raw.decode("utf-8"))
                return data if isinstance(data, dict) else {}
            except ValueError:
                return None

        def _check_token(self) -> bool:
            got = self.headers.get("X-Amadeus-Token", "")
            return bool(got) and secrets.compare_digest(got, service.token)

        def do_GET(self) -> None:  # noqa: N802
            if self.path.split("?", 1)[0] == "/status":
                self._send_json(200, service.status())
                return
            self._send_json(404, {"error": "not_found"})

        def do_POST(self) -> None:  # noqa: N802
            if not self._check_token():
                self._send_json(401, {"ok": False, "error": "unauthorized"})
                return
            body = self._read_json()
            if body is None:
                self._send_json(400, {"ok": False, "error": "bad_json"})
                return
            route = self.path.split("?", 1)[0]
            if route == "/lock/start":
                code, payload = service.start_lock(
                    kind=str(body.get("kind") or "study"),
                    duration_min=int(body.get("duration_min") or 120),
                    extra_categories=body.get("extra_categories") if isinstance(body.get("extra_categories"), list) else None,
                )
                self._send_json(code, payload)
                return
            if route == "/sleep_rule":
                code, payload = service.set_sleep_rule(bool(body.get("enabled")))
                self._send_json(code, payload)
                return
            self._send_json(404, {"ok": False, "error": "not_found"})

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def _resolve_repo_root(winlock_dir: Path) -> Path:
    parent = winlock_dir.parent
    if parent.name == "winapp":
        return parent.parent
    return parent


def _default_blocklist(repo_root: Path) -> Path:
    for candidate in (repo_root / "macapp" / "blocklist.yaml", repo_root / "config" / "blocklist.yaml"):
        if candidate.is_file():
            return candidate
    return repo_root / "macapp" / "blocklist.yaml"


def main(argv: list[str] | None = None) -> int:
    winlock_dir = Path(__file__).resolve().parent
    repo_root = _resolve_repo_root(winlock_dir)
    parser = argparse.ArgumentParser(description="Amadeus Win11 study/sleep lock daemon")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--hosts-path", type=Path, default=DEFAULT_HOSTS_PATH)
    parser.add_argument("--state-dir", type=Path, default=winlock_dir / "data")
    parser.add_argument("--blocklist", type=Path, default=_default_blocklist(repo_root))
    parser.add_argument("--backup-path", type=Path, default=winlock_dir / "backups" / "hosts.amadeus-orig.bak")
    parser.add_argument("--no-dns-flush", action="store_true")
    parser.add_argument("--simulate-admin", action="store_true")
    parser.add_argument("--kill-apps", action="store_true")
    args = parser.parse_args(argv)

    service = LockService(
        blocklist_path=args.blocklist,
        state_dir=args.state_dir,
        hosts_path=args.hosts_path,
        backup_path=args.backup_path,
        flush_dns=not args.no_dns_flush,
        admin_override=True if args.simulate_admin else None,
        kill_processes=args.kill_apps,
    )
    service.start_background()
    server = build_http_server(service, port=args.port)
    print(f"Amadeus WinLock listening on 127.0.0.1:{server.server_address[1]} (admin={service.has_admin()})")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        service.stop_background()
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
