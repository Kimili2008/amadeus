"""COREHEALTH: core output to a rotating log file, and thread stacks on SIGUSR1.

`core_log(log_dir)` is a context manager used by `amadeus run`:

* stdout and stderr keep going to the terminal (or the supervisor's pipe) and are also copied to
  `<log_dir>/core.log`, rotated at MAX_BYTES (core.log -> core.log.1 ... core.log.BACKUPS). The file
  is written first, so a stalled terminal does not lose the line in the log. The core never prints
  key values (only provider and model names), so nothing secret lands in the file.
* `kill -USR1 <pid>` writes every thread's Python stack to core.log (faulthandler; works even when
  the interpreter is stuck). No periodic dumps.

On exit everything is restored (the tests call `cmd_run` in-process).
"""

from __future__ import annotations

import contextlib
import faulthandler
import io
import os
import signal
import sys
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any, TextIO

MAX_BYTES = 5 * 1024 * 1024
BACKUPS = 3
FILE_NAME = "core.log"


class RotatingTextFile:
    """Append-only UTF-8 text file with size-based rotation. Thread-safe."""

    def __init__(self, path: Path, *, max_bytes: int = MAX_BYTES, backups: int = BACKUPS) -> None:
        self.path = Path(path)
        self.max_bytes = max_bytes
        self.backups = backups
        self._lock = threading.Lock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._fh: TextIO = open(self.path, "a", encoding="utf-8")  # noqa: SIM115 - kept open
        self._on_rotate: list[Any] = []

    @property
    def stream(self) -> TextIO:
        return self._fh

    def on_rotate(self, fn: Any) -> None:
        self._on_rotate.append(fn)

    def write(self, text: str) -> None:
        if not text:
            return
        with self._lock:
            try:
                self._fh.write(text)
                self._fh.flush()
                if self._fh.tell() >= self.max_bytes:
                    self._rotate()
            except (OSError, ValueError):
                pass  # the log must never break the core

    def _rotate(self) -> None:
        self._fh.close()
        for i in range(self.backups, 0, -1):
            src = self.path if i == 1 else self.path.with_name(f"{self.path.name}.{i - 1}")
            dst = self.path.with_name(f"{self.path.name}.{i}")
            if src.exists():
                os.replace(src, dst)
        self._fh = open(self.path, "a", encoding="utf-8")  # noqa: SIM115
        for fn in self._on_rotate:
            fn(self._fh)

    def close(self) -> None:
        with self._lock:
            with contextlib.suppress(OSError, ValueError):
                self._fh.close()


class _Tee(io.TextIOBase):
    """Writes to the log file first, then to the original stream."""

    def __init__(self, original: TextIO, log: RotatingTextFile) -> None:
        self._orig = original
        self._log = log

    def write(self, s: str) -> int:  # type: ignore[override]
        self._log.write(s)
        try:
            return self._orig.write(s)
        except (OSError, ValueError):
            return len(s)

    def flush(self) -> None:
        with contextlib.suppress(OSError, ValueError):
            self._orig.flush()

    def isatty(self) -> bool:
        try:
            return self._orig.isatty()
        except (OSError, ValueError):
            return False

    @property
    def encoding(self) -> str:  # type: ignore[override]
        return getattr(self._orig, "encoding", "utf-8") or "utf-8"


def _register_stacks(stream: TextIO) -> bool:
    if not hasattr(signal, "SIGUSR1"):
        return False
    try:
        faulthandler.register(signal.SIGUSR1, file=stream, all_threads=True)
        return True
    except (RuntimeError, ValueError, OSError):
        return False


@contextlib.contextmanager
def core_log(log_dir: Path) -> Iterator[RotatingTextFile]:
    log = RotatingTextFile(Path(log_dir) / FILE_NAME)
    old_out, old_err = sys.stdout, sys.stderr
    registered = _register_stacks(log.stream)
    if registered:
        log.on_rotate(_register_stacks)  # faulthandler keeps the fd: point it at the new file
    sys.stdout = _Tee(old_out, log)  # type: ignore[assignment]
    sys.stderr = _Tee(old_err, log)  # type: ignore[assignment]
    log.write(f"---- core pid {os.getpid()} started; `kill -USR1 {os.getpid()}` writes all thread stacks here ----\n")
    try:
        yield log
    finally:
        sys.stdout, sys.stderr = old_out, old_err
        if registered:
            with contextlib.suppress(RuntimeError, ValueError):
                faulthandler.unregister(signal.SIGUSR1)
        log.close()
