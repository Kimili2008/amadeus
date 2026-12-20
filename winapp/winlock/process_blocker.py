"""Optional Windows process blocker for distraction apps during an active lock."""

from __future__ import annotations

import os
import subprocess
import threading


def kill_process_image(exe_name: str) -> bool:
    if os.name != "nt" or not exe_name:
        return False
    try:
        res = subprocess.run(
            ["taskkill", "/IM", exe_name, "/F"],
            capture_output=True,
            timeout=5.0,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return res.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


class ProcessBlocker:
    """Periodically terminates configured distraction executables while active."""

    def __init__(self, interval_s: float = 5.0) -> None:
        self.interval_s = interval_s
        self._lock = threading.Lock()
        self._targets: list[str] = []
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def set_targets(self, exes: list[str]) -> None:
        with self._lock:
            self._targets = list(exes)
        if exes and self._thread is None:
            self._stop.clear()
            self._thread = threading.Thread(target=self._loop, name="amadeus-proc-blocker", daemon=True)
            self._thread.start()

    def clear(self) -> None:
        with self._lock:
            self._targets = []

    def stop(self) -> None:
        self.clear()
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.wait(self.interval_s):
            with self._lock:
                targets = list(self._targets)
            for exe in targets:
                kill_process_image(exe)
